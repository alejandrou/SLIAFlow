"""Receive the HS cube IUMA's acquisition app sends, band by band (SLIA-036).

What the app sends on its HS Cube port was measured on 2026-09-27
(docs/hardware/acquisition_app_and_hardware.md section 4.1): header version 1,
no metadata, timestamp 0, and one IMAGE per band. Every IMAGE declares the
whole cube, (samples, lines, bands), and carries one band as the sub-volume
(samples, lines, 1) at offset (0, 0, band - 1). Nothing marks the end of a cube.

OpenIGTLinkIF assembles such sub-volumes into one volume that it never clears,
does not say which band arrived, and keeps only 3 messages per device, emptied
on the main thread. So SLIAFlow reads this port itself:

- `HsCubeReader` is a socket thread, the port's one client. It reads every
  message whole, checks its CRC, and hands it to a `CubeAssembler`. It never
  touches MRML; the main thread polls it.
- `CubeAssembler` puts each band at its offset in a buffer allocated at the
  cube's first band, and hands over a cube only once it holds bands 1 to N,
  received in that order on one connection (the processing contract's
  section 5, SLIA-047). The buffer is allocated by a function the caller
  gives, so that in Slicer it is the `vtkImageData` the volume node will use,
  and a cube is never copied.

The same reader is the distributor's (tools/processing, SLIA-047), which loads
this file without Slicer. Nothing here imports `slicer`, so parsing and
assembly are tested on their own.
"""

import re
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

try:
    from slicer.i18n import tr as _
except ImportError:  # Outside Slicer, messages stay in English.
    def _(text):
        return text

# vtkMRMLIGTLConnectorNode's states, as SLIAFlowConnections mirrors them, so
# that the HS Cube row reads the reader as it reads a connector.
STATE_OFF = 0
STATE_WAITING = 1
STATE_CONNECTED = 2

HEADER_SIZE = 58
_HEADER = struct.Struct("> H 12s 20s I I Q Q")
_EXTENDED_HEADER = struct.Struct("> H H I I")
_METADATA_ENTRY = struct.Struct("> H H I")
# Version, components, scalar type, endianness, coordinate system, size[3], the
# matrix columns t, s, n and the centre c, then the sub-volume offset[3] and size[3].
_IMAGE_HEADER = struct.Struct("> H B B B B 3H 12f 3H 3H")
_SCALAR_TYPES = {5: np.dtype("uint16"), 10: np.dtype("float32")}
# OpenIGTLink's byte orders of an IMAGE's pixels; any other code is undefined.
_BYTE_ORDERS = {1: ">", 2: "<"}
# The header versions OpenIGTLink defines, and the one IMAGE header version.
_HEADER_VERSIONS = (1, 2)
_IMAGE_HEADER_VERSION = 1
# OpenIGTLink's IMAGE coordinate systems; the app sends LPS (measured, 4.1).
_COORDINATE_SYSTEMS = {1: "RAS", 2: "LPS"}
# A direction and spacing matrix whose determinant is this small against the
# product of its column lengths has columns that do not span a volume.
_SINGULAR_RATIO = 1e-6
# The device name of every band, from the app and from the distributor
# (acquisition_app_and_hardware.md 4.1, contract section 3).
HS_CUBE_DEVICE_NAME = "HsCube"

# The stand-in's metadata (tools/simulators contract.py), sent at header
# version 2 only. The app sends none.
BAND_NUMBER_KEY = "SLIAFlow.BandNumber"
WAVELENGTH_KEY = "SLIAFlow.WavelengthNm"
DATA_ORIGIN_KEY = "SLIAFlow.DataOrigin"
SIMULATION_DETAIL_KEY = "SLIAFlow.SimulationDetail"
SIMULATED_ORIGIN = "simulated"
# The processing contract's keys (docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md
# section 2). The distributor sends them; the app and the stand-in do not,
# except the stand-in's own capture ID.
CONTRACT_VERSION_KEY = "SLIAFlow.ContractVersion"
CAPTURE_ID_KEY = "SLIAFlow.CaptureId"
SENDER_CAPTURE_ID_KEY = "SLIAFlow.SenderCaptureId"
WORK_ID_KEY = "SLIAFlow.WorkId"
# Contract 1.1 (SLIA-051): the recorded capture the stand-in says a cube is, and
# what the distributor says of its own calibration of the cube, or of why it did
# not calibrate it.
RECORDED_CAPTURE_KEY = "SLIAFlow.RecordedCapture"
CALIBRATION_DETAIL_KEY = "SLIAFlow.CalibrationDetail"
# The major version of the contract this reader follows.
CONTRACT_MAJOR_VERSION = 1
# A capture, request, work or run ID: `uuid4().hex`.
_CONTRACT_ID = re.compile(r"[0-9a-f]{32}")
# Metadata that must be the same on every band of one capture (contract 5 and 14).
CUBE_METADATA_KEYS = (DATA_ORIGIN_KEY, SIMULATION_DETAIL_KEY, SENDER_CAPTURE_ID_KEY,
                      CAPTURE_ID_KEY, WORK_ID_KEY, CONTRACT_VERSION_KEY, RECORDED_CAPTURE_KEY,
                      CALIBRATION_DETAIL_KEY)

# Silence this long ends a cube: longer than the app's pause of up to 5 s at
# the VIS/NIR crossover (acquisition_app_and_hardware.md 2.2).
CUBE_IDLE_SEC = 10.0
RETRY_SEC = 1.0
CONNECT_TIMEOUT_SEC = 2.0
READ_POLL_SEC = 0.25
# No IMAGE of the app comes near this: a raw band is 17.7 MB. A header that
# declares more is not a message this reader can trust, and it cannot skip it.
MAX_BODY_BYTES = 1 << 30

# ----------------------------------------------------------------------
# CRC-64/ECMA-182, as OpenIGTLink computes it: polynomial 0x42F0E1EBA9EA3693,
# initial value 0, not reflected, no final XOR. Slicer's Python has no CRC-64
# and the pinned OpenIGTLink.dll does not export igtl_crc64, so it is computed
# with numpy: the data is split into rows that are all run eight bytes at a
# time side by side, and the rows' CRCs are then joined. Joining works because
# with initial value 0 and no final XOR the CRC is linear: the CRC of A then B
# is the CRC of A followed by len(B) zero bytes, XOR the CRC of B.
# ----------------------------------------------------------------------

_POLYNOMIAL = 0x42F0E1EBA9EA3693
_MASK = (1 << 64) - 1
# Below this many bytes the plain byte loop is fast enough.
_VECTOR_MIN_BYTES = 1 << 16
_VECTOR_ROWS = 8192


def _byteTable() -> list:
    table = []
    for byte in range(256):
        crc = byte << 56
        for _bit in range(8):
            crc = ((crc << 1) ^ _POLYNOMIAL) & _MASK if crc & (1 << 63) else (crc << 1) & _MASK
        table.append(crc)
    return table


_TABLE = _byteTable()
# _SLICES[k][b]: the CRC of byte b followed by k zero bytes, for eight bytes a step.
_SLICES = [np.array(_TABLE, dtype=np.uint64)]
for _k in range(1, 8):
    _previous = _SLICES[-1]
    _SLICES.append((_previous << np.uint64(8))
                   ^ _SLICES[0][(_previous >> np.uint64(56)).astype(np.intp)])
_ZERO_SHIFT_TABLES: dict = {}


def _crcBytes(data, crc: int = 0) -> int:
    for byte in bytes(data):
        crc = ((crc << 8) & _MASK) ^ _TABLE[((crc >> 56) ^ byte) & 0xFF]
    return crc


def _shiftTables(zeroBytes: int) -> list:
    """Per byte of a CRC, what it becomes after `zeroBytes` zero bytes: 8 tables of 256."""
    tables = _ZERO_SHIFT_TABLES.get(zeroBytes)
    if tables is not None:
        return tables
    # The map is linear: build it on the 64 single bits, square it to the length.
    oneZero = [_crcBytes(b"\0", 1 << bit) for bit in range(64)]

    def apply(matrix, value):
        result, bit = 0, 0
        while value:
            if value & 1:
                result ^= matrix[bit]
            value >>= 1
            bit += 1
        return result

    matrix = [1 << bit for bit in range(64)]
    power, remaining = oneZero, zeroBytes
    while remaining:
        if remaining & 1:
            matrix = [apply(power, column) for column in matrix]
        remaining >>= 1
        if remaining:
            power = [apply(power, column) for column in power]
    tables = [[apply(matrix, value << (8 * position)) for value in range(256)]
              for position in range(8)]
    _ZERO_SHIFT_TABLES[zeroBytes] = tables
    return tables


def crc64(data) -> int:
    """The OpenIGTLink CRC-64 of a bytes-like object."""
    buffer = np.frombuffer(memoryview(data).cast("B"), dtype=np.uint8)
    if buffer.size < _VECTOR_MIN_BYTES:
        return _crcBytes(buffer.tobytes())
    rowBytes = (buffer.size // _VECTOR_ROWS) // 8 * 8
    rows = buffer[:rowBytes * _VECTOR_ROWS].reshape(_VECTOR_ROWS, rowBytes)
    words = rows.view(">u8")
    crcs = np.zeros(_VECTOR_ROWS, dtype=np.uint64)
    byteMask = np.uint64(0xFF)
    shifts = [np.uint64(56 - 8 * position) for position in range(8)]
    for column in range(rowBytes // 8):
        mixed = crcs ^ words[:, column].astype(np.uint64)
        crcs = _SLICES[7][(mixed >> shifts[0]).astype(np.intp)]
        for position in range(1, 8):
            crcs ^= _SLICES[7 - position][((mixed >> shifts[position]) & byteMask).astype(np.intp)]
    tables = _shiftTables(rowBytes)
    crc = 0
    for rowCrc in crcs.tolist():
        shifted = 0
        for position in range(8):
            shifted ^= tables[position][(crc >> (8 * position)) & 0xFF]
        crc = shifted ^ rowCrc
    return _crcBytes(buffer[rowBytes * _VECTOR_ROWS:].tobytes(), crc)


# ----------------------------------------------------------------------
# Messages
# ----------------------------------------------------------------------


class RefusedMessage(ValueError):
    """A message the HS Cube port must not put into a cube. The text says what it was."""


@dataclass(frozen=True)
class MessageHeader:
    headerVersion: int
    messageType: str
    deviceName: str
    timestamp: float
    bodySize: int
    crc: int


def parseHeader(data) -> MessageHeader:
    version, messageType, deviceName, seconds, fraction, bodySize, crc = _HEADER.unpack(data)
    return MessageHeader(
        version,
        messageType.rstrip(b"\0").decode("ascii", "replace"),
        deviceName.rstrip(b"\0").decode("utf-8", "replace"),
        seconds + fraction / 2**32,
        bodySize,
        crc,
    )


@dataclass(frozen=True)
class BandMessage:
    """One band of a cube, as it arrived."""

    deviceName: str
    headerVersion: int
    metadata: dict
    # The pixel type as received; `pixels` may be in either byte order.
    dtype: np.dtype
    samples: int
    lines: int
    bands: int
    # The sub-volume's offset along the band axis: band `offset + 1`.
    offset: int
    pixels: np.ndarray = field(repr=False)
    # The IMAGE's coordinate system code and its 12 matrix values (t, s, n, c),
    # as sent, or None for a band built without them.
    geometry: tuple | None = None

    @property
    def bandNumber(self) -> int:
        return self.offset + 1

    @property
    def simulated(self) -> bool:
        return self.metadata.get(DATA_ORIGIN_KEY) == SIMULATED_ORIGIN

    @property
    def wavelengthText(self) -> str | None:
        """The wavelength as the sender wrote it, or None for a band that declared none."""
        return self.metadata.get(WAVELENGTH_KEY)

    @property
    def wavelengthNm(self) -> float | None:
        try:
            return float(self.metadata[WAVELENGTH_KEY])
        except (KeyError, ValueError):
            return None


def _decodeText(value: bytes, encoding: int) -> str:
    if encoding == 3:  # IANA US-ASCII
        return value.decode("ascii", "replace")
    if encoding == 106:  # IANA UTF-8
        return value.decode("utf-8", "replace")
    return value.decode("latin-1")


def _splitVersion2(body: memoryview):
    """The content of a header version 2 body, and its metadata."""
    extendedSize, metadataHeaderSize, metadataSize, _messageId = _EXTENDED_HEADER.unpack_from(body)
    trailer = metadataHeaderSize + metadataSize
    metadata = {}
    if trailer:
        region = body[len(body) - trailer:]
        count = struct.unpack_from("> H", region)[0]
        position = metadataHeaderSize
        for index in range(count):
            keySize, encoding, valueSize = _METADATA_ENTRY.unpack_from(region, 2 + index * 8)
            key = bytes(region[position:position + keySize]).decode("utf-8", "replace")
            position += keySize
            metadata[key] = _decodeText(bytes(region[position:position + valueSize]), encoding)
            position += valueSize
    return body[extendedSize:len(body) - trailer], metadata


def captureNamedByRefused(header: MessageHeader, body) -> str | None:
    """The recorded capture a refused message names, or None for one that names none.

    Raises RefusedMessage when that cannot be told: the content is damaged, or its
    metadata is not laid out as its sizes say.
    """
    body = _checkedBody(header, body)
    if header.headerVersion == 1:
        return None
    unreadable = RefusedMessage(_("a {type} message whose metadata could not be read").format(
        type=header.messageType or "?"))
    if header.headerVersion not in _HEADER_VERSIONS:
        raise unreadable
    try:
        extendedSize, indexSize, metadataSize, _messageId = _EXTENDED_HEADER.unpack_from(body)
        trailer = indexSize + metadataSize
        if extendedSize + trailer > len(body):
            raise unreadable
        if not trailer:
            return None
        region = body[len(body) - trailer:]
        count = struct.unpack_from("> H", region)[0]
        entries = [_METADATA_ENTRY.unpack_from(region, 2 + index * 8) for index in range(count)]
        if (indexSize != 2 + count * 8
                or sum(entry[0] + entry[2] for entry in entries) != metadataSize):
            raise unreadable
        return _splitVersion2(body)[1].get(RECORDED_CAPTURE_KEY)
    except struct.error:
        raise unreadable from None


def _checkedBody(header: MessageHeader, body) -> memoryview:
    body = memoryview(body).cast("B")
    if crc64(body) != header.crc:
        raise RefusedMessage(_("a {type} message whose CRC does not match its content").format(
            type=header.messageType or "?"))
    return body


@dataclass(frozen=True)
class StringMessage:
    """A STRING as it arrived: the distributor's status, or a request to it (SLIA-047)."""

    deviceName: str
    headerVersion: int
    metadata: dict
    text: str


def parseStringMessage(header: MessageHeader, body) -> StringMessage:
    """Read one STRING, or raise RefusedMessage saying what was wrong with it."""
    body = _checkedBody(header, body)
    if header.messageType != "STRING":
        raise RefusedMessage(_("a {type} message, not a STRING").format(
            type=header.messageType or "?"))
    if header.headerVersion not in _HEADER_VERSIONS:
        raise RefusedMessage(_("a STRING with header version {version}, not 1 or 2").format(
            version=header.headerVersion))
    try:
        content, metadata = _splitVersion2(body) if header.headerVersion >= 2 else (body, {})
        encoding, length = struct.unpack_from("> H H", content)
    except (struct.error, ValueError) as error:
        raise RefusedMessage(_("a STRING that could not be read ({error})").format(
            error=error)) from error
    if len(content) != 4 + length:
        raise RefusedMessage(_("a STRING of {actual} bytes declaring {declared}").format(
            actual=len(content) - 4, declared=length))
    return StringMessage(header.deviceName, header.headerVersion, metadata,
                         _decodeText(bytes(content[4:]), encoding))


def contractVersionRefusal(metadata: dict) -> str | None:
    """Why a message on a processing link does not follow this contract, or None."""
    version = metadata.get(CONTRACT_VERSION_KEY)
    if version is None:
        return _("no contract version")
    major = version.strip().split(".")[0]
    if major != str(CONTRACT_MAJOR_VERSION):
        return _("contract version {version}; this reader follows version {major}").format(
            version=version, major=CONTRACT_MAJOR_VERSION)
    return None


def isContractId(value) -> bool:
    """Whether `value` is a capture, request, work or run ID: 32 lowercase hexadecimal."""
    return isinstance(value, str) and _CONTRACT_ID.fullmatch(value) is not None


def _geometryRefusal(coordinateSystem: int, matrix) -> str | None:
    """Why an IMAGE's coordinate system and 12 matrix values (t, s, n, c) are unusable, or None."""
    if coordinateSystem not in _COORDINATE_SYSTEMS:
        return _("an IMAGE with coordinate system code {code}, not 1 (RAS) or 2 (LPS)").format(
            code=coordinateSystem)
    values = np.array(matrix, dtype=np.float64)
    if not np.all(np.isfinite(values)):
        return _("an IMAGE whose matrix has values that are not finite numbers")
    axes = values[:9].reshape(3, 3)
    lengths = np.linalg.norm(axes, axis=1)
    if (not np.all(lengths > 0)
            or abs(np.linalg.det(axes)) <= _SINGULAR_RATIO * float(np.prod(lengths))):
        return _("an IMAGE whose direction and spacing matrix does not span a volume")
    return None


def _wavelengthRefusal(text: str) -> str | None:
    """Why a declared wavelength is not a finite decimal number of nm, or None (contract 2)."""
    try:
        value = float(text)
    except ValueError:
        value = None
    if value is None or not np.isfinite(value):
        return _("an IMAGE whose wavelength {value!r} is not a finite decimal number").format(
            value=text)
    return None


def parseBandMessage(header: MessageHeader, body,
                     deviceName: str = HS_CUBE_DEVICE_NAME) -> BandMessage:
    """Read one band, or raise RefusedMessage saying what the message was instead.

    A band is an IMAGE named `deviceName`, with a usable geometry, and with a
    wavelength, when it declares one, that is a number (contract sections 2,
    3 and 5): any other is refused, and so ends the cube being received.
    """
    body = _checkedBody(header, body)
    if header.messageType != "IMAGE":
        raise RefusedMessage(_("a {type} message, not an IMAGE").format(
            type=header.messageType or "?"))
    if header.deviceName != deviceName:
        raise RefusedMessage(_("an IMAGE from device {name!r}, not {expected}").format(
            name=header.deviceName, expected=deviceName))
    if header.headerVersion not in _HEADER_VERSIONS:
        raise RefusedMessage(_("an IMAGE with header version {version}, not 1 or 2").format(
            version=header.headerVersion))
    try:
        content, metadata = _splitVersion2(body) if header.headerVersion >= 2 else (body, {})
        fields = _IMAGE_HEADER.unpack_from(content)
    except (struct.error, ValueError) as error:
        raise RefusedMessage(_("an IMAGE whose header could not be read ({error})").format(
            error=error)) from error
    imageVersion, components, scalarCode, endianness = fields[0:4]
    samples, lines, bands = fields[5:8]
    offset = tuple(fields[20:23])
    subvolume = tuple(fields[23:26])
    if imageVersion != _IMAGE_HEADER_VERSION:
        raise RefusedMessage(_("an IMAGE with image header version {version}, not 1").format(
            version=imageVersion))
    if components != 1:
        raise RefusedMessage(_("an IMAGE with {count} components, not one band").format(
            count=components))
    if scalarCode not in _SCALAR_TYPES:
        raise RefusedMessage(_("an IMAGE of scalar type {code}, not uint16 or float32").format(
            code=scalarCode))
    if endianness not in _BYTE_ORDERS:
        raise RefusedMessage(_(
            "an IMAGE with byte order code {code}, not 1 (big endian) or 2 (little endian)"
        ).format(code=endianness))
    if 0 in (samples, lines, bands):
        raise RefusedMessage(_("an IMAGE of {samples} x {lines} x {bands}, with no pixels").format(
            samples=samples, lines=lines, bands=bands))
    if (subvolume != (samples, lines, 1) or offset[:2] != (0, 0) or not 0 <= offset[2] < bands):
        raise RefusedMessage(_(
            "an IMAGE whose sub-volume {size} at {offset} is not one whole band of its "
            "{samples} x {lines} x {bands} cube"
        ).format(size=" x ".join(map(str, subvolume)), offset=offset, samples=samples,
                 lines=lines, bands=bands))
    refusal = _geometryRefusal(fields[4], fields[8:20])
    if refusal is not None:
        raise RefusedMessage(refusal)
    dtype = _SCALAR_TYPES[scalarCode].newbyteorder(_BYTE_ORDERS[endianness])
    pixelBytes = content[_IMAGE_HEADER.size:]
    expected = samples * lines * dtype.itemsize
    if len(pixelBytes) != expected:
        raise RefusedMessage(_("an IMAGE with {actual} bytes of pixels for a band of {expected}")
                             .format(actual=len(pixelBytes), expected=expected))
    band = BandMessage(header.deviceName, header.headerVersion, metadata, dtype, samples, lines,
                       bands, offset[2],
                       np.frombuffer(pixelBytes, dtype=dtype).reshape(lines, samples),
                       (fields[4],) + tuple(fields[8:20]))
    named = metadata.get(BAND_NUMBER_KEY)
    if named is not None and named.strip() != str(band.bandNumber):
        raise RefusedMessage(_(
            "an IMAGE that says it is band {named} but is band {band} by its offset"
        ).format(named=named, band=band.bandNumber))
    # A malformed wavelength is refused, not read as none: a band without one
    # may take the workers' 109-band fallback (contract section 3).
    if band.wavelengthText is not None:
        refusal = _wavelengthRefusal(band.wavelengthText)
        if refusal is not None:
            raise RefusedMessage(refusal)
    if CAPTURE_ID_KEY in metadata:
        # A capture ID is the distributor's (contract section 4): such a band
        # follows the contract, whose version it must say.
        refusal = contractVersionRefusal(metadata)
        if refusal is not None:
            raise RefusedMessage(_("an IMAGE with a capture ID but {problem}").format(
                problem=refusal))
        if not isContractId(metadata[CAPTURE_ID_KEY]):
            raise RefusedMessage(_(
                "an IMAGE with capture ID {captureId}, not 32 lowercase hexadecimal characters"
            ).format(captureId=metadata[CAPTURE_ID_KEY]))
    return band


# ----------------------------------------------------------------------
# Assembly
# ----------------------------------------------------------------------


def allocateNumpyCube(bands: int, lines: int, samples: int, dtype):
    """The default buffer: a numpy array that is its own owner."""
    values = np.empty((bands, lines, samples), dtype=np.dtype(dtype).newbyteorder("="))
    return values, values


def formatBandRanges(bands) -> str:
    """Band numbers with runs as ranges: `5, 17, 80-84`."""
    runs = []
    for band in sorted(bands):
        if runs and band == runs[-1][1] + 1:
            runs[-1][1] = band
        else:
            runs.append([band, band])
    return ", ".join(str(first) if first == last else f"{first}-{last}" for first, last in runs)


@dataclass
class AssembledCube:
    """A complete cube. `owner` holds the memory `values` views."""

    owner: object
    values: np.ndarray = field(repr=False)
    deviceName: str
    simulated: bool
    simulationDetail: str | None
    host: str = ""
    port: int = 0
    receivedAt: datetime | None = None
    # The distributor's capture ID, from the bands, or None from the app itself.
    captureId: str | None = None
    # The sender's own capture ID, when it declared one (contract section 5).
    senderCaptureId: str | None = None
    # The origin as the sender declared it, or None when it declared none.
    dataOrigin: str | None = None
    # The work ID on a worker link (contract section 3), or None.
    workId: str | None = None
    # Each band's wavelength in nm as the sender wrote it, passed on unchanged
    # (SLIA-047 review), or None for a band that declared none.
    wavelengths: tuple = ()
    # The IMAGE geometry the bands declared (BandMessage.geometry), or None.
    geometry: tuple | None = None
    # The recorded capture the sender said it is, and the distributor's own
    # calibration of it (SLIA-051), or None.
    recordedCapture: str | None = None
    calibrationDetail: str | None = None

    @property
    def bands(self) -> int:
        return self.values.shape[0]

    @property
    def lines(self) -> int:
        return self.values.shape[1]

    @property
    def samples(self) -> int:
        return self.values.shape[2]

    @property
    def dtype(self) -> np.dtype:
        return self.values.dtype


@dataclass(frozen=True)
class CubeProgress:
    """What the HS Cube row says about the cube."""

    bandsReceived: int = 0
    # The band count the messages declare, once one arrived.
    bandsDeclared: int | None = None
    complete: bool = False
    # Why the current cube was thrown away, while no band of a new one arrived.
    incompleteDetail: str | None = None
    # Why the cube before the one being received was thrown away.
    previousIncompleteDetail: str | None = None


@dataclass(frozen=True)
class DroppedCube:
    """A cube that was not handed over, and why (contract sections 5 and 8)."""

    bandsDeclared: int
    # Band numbers from 1, in the order they arrived.
    received: tuple
    missing: tuple
    detail: str


class CubeRefused(Exception):
    """Raised by an allocation function for a cube it will not hold; the text says why."""


class _PendingCube:
    """The bands of one capture so far. `values` is None once it cannot be complete."""

    def __init__(self, form, metadata, deviceName: str, lateBands: set) -> None:
        self.form = form
        self.metadata = metadata
        self.deviceName = deviceName
        self.lateBands = lateBands
        self.received: list = []
        self.lastBandTime = 0.0
        self.owner = None
        self.values = None
        self.refusal: str | None = None
        self.wavelengths = [None] * form[2]

    @property
    def lastBand(self) -> int:
        return self.received[-1]


class CubeAssembler:
    """Bands into cubes, by the processing contract's section 5. Not thread-safe: the reader locks it.

    A cube is bands 1 to N, each the next one, on one connection, with one
    size, pixel type, geometry and cube-level metadata, and no silence of
    `idleSec` between two bands. A band that is not the next one ends the
    capture being received: a band 1 starts the next, any other band is
    counted but never put into a cube, so two captures are never mixed. A cube
    that ends incomplete is reported, with its missing bands, once and in
    `takeDropped`.
    """

    MISSING_BANDS_DETAIL = _("Missing bands: {bands}.")
    LATE_BANDS = _("{bands} (connected after the capture started)")
    CHANGED_CUBE_DETAIL = _("The sender changed to a {cube} cube before this one was complete.")
    CHANGED_METADATA_DETAIL = _("The bands' {key} changed before this cube was complete.")
    REFUSED_BAND_DETAIL = _("A message among its bands was refused: {reason}.")
    DISPLACED_DETAIL = _("It was complete, but a newer cube was complete before it was taken.")
    ALLOCATION_FAILED_DETAIL = _("Its memory could not be allocated ({error}).")

    def __init__(self, allocate=allocateNumpyCube, idleSec: float = CUBE_IDLE_SEC) -> None:
        self._allocate = allocate
        self.idleSec = idleSec
        self._pending: _PendingCube | None = None
        self._dropped: list = []
        self._firstBandSinceConnect = False
        self._connected = False
        self._progress = CubeProgress()

    @property
    def assembling(self) -> bool:
        return self._pending is not None

    def progress(self) -> CubeProgress:
        return self._progress

    def takeDropped(self) -> list:
        """The cubes dropped since the last call, oldest first."""
        dropped, self._dropped = self._dropped, []
        return dropped

    def connectionOpened(self) -> None:
        """A new connection may be another sender: nothing carries over."""
        self._pending = None
        self._progress = CubeProgress()
        self._connected = True
        self._firstBandSinceConnect = True

    def connectionLost(self) -> None:
        if self.assembling:
            self._throwAway()
        self._connected = False

    def tick(self, now: float) -> None:
        """End a cube that has had no band for `idleSec`."""
        if self.assembling and now - self._pending.lastBandTime >= self.idleSec:
            self._throwAway()

    def refuseBand(self, reason: str) -> None:
        """A message in the band stream was refused: the capture being received ends (section 5).

        The refused message may have been one of its bands, so it cannot be
        complete. Bands after it are dropped until a valid band 1.
        """
        if self.assembling:
            self._throwAway(self.REFUSED_BAND_DETAIL.format(reason=reason))

    def reportDisplaced(self, cube: AssembledCube) -> None:
        """A complete cube nobody took before a newer one completed: reported, never handed over."""
        bands = tuple(range(1, cube.bands + 1))
        self._dropped.append(DroppedCube(cube.bands, bands, (), self.DISPLACED_DETAIL))

    def _missingDetail(self, missing) -> str:
        late = sorted(set(missing) & self._pending.lateBands)
        others = sorted(set(missing) - self._pending.lateBands)
        parts = []
        if late:
            parts.append(self.LATE_BANDS.format(bands=formatBandRanges(late)))
        if others:
            parts.append(formatBandRanges(others))
        return self.MISSING_BANDS_DETAIL.format(bands=", ".join(parts))

    def _throwAway(self, extra: str | None = None) -> str:
        pending = self._pending
        bands = pending.form[2]
        held = set(pending.received)
        missing = tuple(number for number in range(1, bands + 1) if number not in held)
        parts = [self._missingDetail(missing)] if missing else []
        parts += [text for text in (pending.refusal, extra) if text]
        detail = " ".join(parts)
        self._dropped.append(DroppedCube(bands, tuple(pending.received), missing, detail))
        self._progress = CubeProgress(len(held), bands, False, detail)
        self._pending = None
        return detail

    def _start(self, band: BandMessage, form, metadata) -> None:
        lateBands = set()
        if self._connected and self._firstBandSinceConnect:
            # Bands before the first one this connection saw went out before
            # it was there to read them.
            lateBands = set(range(1, band.bandNumber))
        self._firstBandSinceConnect = False
        pending = _PendingCube(form, metadata, band.deviceName, lateBands)
        if band.bandNumber == 1:
            try:
                pending.owner, pending.values = self._allocate(band.bands, band.lines,
                                                               band.samples, form[3])
            except CubeRefused as refusal:
                pending.refusal = str(refusal)
            except Exception as error:
                # MemoryError, or a vtkImageData whose scalars were not
                # allocated: the cube is refused like one that would not fit,
                # reported, and the next band 1 tries again (SLIA-047
                # review). The reader thread must not end on it.
                pending.refusal = self.ALLOCATION_FAILED_DETAIL.format(
                    error=f"{type(error).__name__} {error}".strip())
        self._pending = pending

    def accept(self, band: BandMessage, now: float) -> AssembledCube | None:
        """Take one band; return the cube once its band N completes bands 1 to N in order."""
        form = (band.samples, band.lines, band.bands, band.dtype.newbyteorder("="), band.geometry)
        metadata = tuple(band.metadata.get(key) for key in CUBE_METADATA_KEYS)
        previousDetail = None
        pending = self._pending
        if pending is not None and now - pending.lastBandTime >= self.idleSec:
            previousDetail = self._throwAway()
        elif pending is not None and form != pending.form:
            previousDetail = self._throwAway(self.CHANGED_CUBE_DETAIL.format(
                cube=f"{band.samples} x {band.lines} x {band.bands} {form[3].name}"))
        elif pending is not None and metadata != pending.metadata:
            changed = next(key for key, before, after in zip(
                CUBE_METADATA_KEYS, pending.metadata, metadata, strict=True) if before != after)
            previousDetail = self._throwAway(self.CHANGED_METADATA_DETAIL.format(key=changed))
        elif pending is not None and band.bandNumber <= pending.lastBand:
            # A band again, or one before the last: another capture began.
            previousDetail = self._throwAway()
        if self._pending is None:
            if (previousDetail is None and self._progress.incompleteDetail
                    and not self._progress.complete):
                previousDetail = self._progress.incompleteDetail
            self._start(band, form, metadata)
        elif band.bandNumber != self._pending.lastBand + 1:
            # A band was lost: this capture cannot be complete. Its buffer goes now.
            self._pending.owner = self._pending.values = None
        pending = self._pending
        if pending.values is not None:
            pending.values[band.offset] = band.pixels
        pending.received.append(band.bandNumber)
        pending.wavelengths[band.offset] = band.wavelengthText
        pending.lastBandTime = now
        if band.bandNumber == band.bands:
            if pending.values is None:
                self._throwAway()
                return None
            return self._complete(pending)
        # The note stays until this cube ends, not only for its first band.
        self._progress = CubeProgress(
            len(pending.received), band.bands,
            previousIncompleteDetail=previousDetail or self._progress.previousIncompleteDetail)
        return None

    def _complete(self, pending: _PendingCube) -> AssembledCube:
        (origin, detail, senderCaptureId, captureId, workId, _version, recordedCapture,
         calibrationDetail) = pending.metadata
        cube = AssembledCube(pending.owner, pending.values, pending.deviceName,
                             origin == SIMULATED_ORIGIN, detail, captureId=captureId,
                             senderCaptureId=senderCaptureId, dataOrigin=origin, workId=workId,
                             wavelengths=tuple(pending.wavelengths), geometry=pending.form[4],
                             recordedCapture=recordedCapture,
                             calibrationDetail=calibrationDetail)
        bands = pending.form[2]
        self._progress = CubeProgress(bands, bands, True)
        self._pending = None
        return cube


# ----------------------------------------------------------------------
# The socket thread
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class ReceivedMessage:
    """One message as the HS Cube row describes it."""

    time: float
    deviceName: str
    messageType: str
    # (samples, lines, 1) of a band, or None.
    size: tuple | None = None
    scalarType: str | None = None
    bandNumber: int | None = None
    wavelengthNm: float | None = None
    simulated: bool = False
    # What was refused, or None for a message that was accepted.
    refusal: str | None = None
    # A STRING's text and metadata (the distributor's status, SLIA-047), or None.
    text: str | None = None
    metadata: dict | None = None


@dataclass
class ReaderUpdate:
    """Everything since the last poll."""

    state: int
    stateSince: float
    messages: list
    progress: CubeProgress
    # The last cube completed since the last poll, or None.
    completed: AssembledCube | None
    # The cubes dropped since the last poll (DroppedCube), oldest first.
    dropped: list = field(default_factory=list)
    # A connection can open and close between polls, even before the first poll.
    connectionLost: bool = False
    # The recorded captures named by the bands since the last poll, in order, also
    # those of a cube that was dropped and of a refused message (SLIA-051). None
    # stands for a refused message whose capture is not known.
    recordedCaptures: tuple = ()


class _ConnectionClosed(Exception):
    pass


class HsCubeReader:
    """The HS Cube port's one client: reads, checks and assembles on its own thread."""

    STALLED_MESSAGE = _("a message whose {part} stopped after {received} of {size} bytes for "
                        "{seconds} s; the connection is closed")

    def __init__(self, host: str, port: int, *, allocate=allocateNumpyCube,
                 idleSec: float = CUBE_IDLE_SEC, clock=time.monotonic) -> None:
        self.host = host
        self.port = int(port)
        self._clock = clock
        self._assembler = CubeAssembler(allocate, idleSec)
        self._lock = threading.Lock()
        self._sendLock = threading.Lock()
        self._stopRequested = threading.Event()
        self._thread: threading.Thread | None = None
        self._socket: socket.socket | None = None
        self._state = STATE_OFF
        self._stateSince = clock()
        self._connectionLost = False
        self._recordedCaptures: dict = {}  # The names, as keys: a set in order.
        self._messages: list = []
        self._completed: AssembledCube | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stopRequested.clear()
        self._setState(STATE_WAITING)
        self._thread = threading.Thread(target=self._run, name=f"SLIAFlow HS Cube {self.port}",
                                        daemon=True)
        self._thread.start()

    def stop(self, timeoutSec: float = 5.0) -> None:
        """Close the connection, wait for the thread, and drop every buffer."""
        self._stopRequested.set()
        sock = self._socket
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeoutSec)
            self._thread = None
        with self._lock:
            self._assembler.connectionLost()
            self._completed = None
            self._messages = []
        self._setState(STATE_OFF)

    def send(self, data: bytes) -> bool:
        """Send a whole message on the connection; False when there is none or it failed.

        Slicer's capture request to the distributor goes on this socket
        (contract section 9, SLIA-048). Nothing is sent to the app itself.
        """
        sock = self._socket
        if sock is None or self._state != STATE_CONNECTED:
            return False
        with self._sendLock:
            try:
                sock.sendall(data)
            except OSError:
                return False
        return True

    def poll(self) -> ReaderUpdate:
        """What happened since the last poll. Called on the main thread."""
        with self._lock:
            self._assembler.tick(self._clock())
            update = ReaderUpdate(self._state, self._stateSince, self._messages,
                                  self._assembler.progress(), self._completed,
                                  self._assembler.takeDropped(), self._connectionLost,
                                  tuple(self._recordedCaptures))
            self._connectionLost = False
            self._recordedCaptures = {}
            self._messages = []
            self._completed = None
        return update

    def _setState(self, state: int) -> None:
        with self._lock:
            if state != self._state:
                if self._state == STATE_CONNECTED:
                    self._connectionLost = True
                self._state = state
                self._stateSince = self._clock()

    def _run(self) -> None:
        while not self._stopRequested.is_set():
            try:
                sock = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT_SEC)
            except OSError:
                self._setState(STATE_WAITING)
                self._stopRequested.wait(RETRY_SEC)
                continue
            self._socket = sock
            with self._lock:
                self._assembler.connectionOpened()
            self._setState(STATE_CONNECTED)
            try:
                sock.settimeout(READ_POLL_SEC)
                self._readMessages(sock)
            except (OSError, _ConnectionClosed):
                pass
            finally:
                self._socket = None
                try:
                    sock.close()
                except OSError:
                    pass
                with self._lock:
                    self._assembler.connectionLost()
                self._setState(STATE_WAITING)
            if not self._stopRequested.is_set():
                self._stopRequested.wait(RETRY_SEC)

    def _receiveInto(self, sock, view: memoryview, header: MessageHeader | None = None) -> None:
        """Fill `view`: a header when `header` is None, else that message's body.

        A connection may be silent between messages for as long as it likes,
        between two captures. Once a message has begun, a silence of the
        cube's idle time closes the connection (SLIA-047 review): the rest of
        the message may never come, and the reader then connects again.
        """
        received = 0
        lastProgress = self._clock()
        while received < len(view):
            if self._stopRequested.is_set():
                raise _ConnectionClosed()
            try:
                count = sock.recv_into(view[received:])
            except socket.timeout:
                now = self._clock()
                with self._lock:
                    self._assembler.tick(now)
                if ((header is not None or received)
                        and now - lastProgress >= self._assembler.idleSec):
                    self._refuseMessage(
                        "" if header is None else header.deviceName,
                        "?" if header is None else header.messageType,
                        self.STALLED_MESSAGE.format(
                            part=_("header") if header is None else _("body"),
                            received=received, size=len(view),
                            seconds=f"{self._assembler.idleSec:g}"))
                    raise _ConnectionClosed() from None
                continue
            if count == 0:
                raise _ConnectionClosed()
            received += count
            lastProgress = self._clock()

    def _readMessages(self, sock) -> None:
        headerBytes = bytearray(HEADER_SIZE)
        body = bytearray()
        while not self._stopRequested.is_set():
            self._receiveInto(sock, memoryview(headerBytes))
            header = parseHeader(headerBytes)
            if header.bodySize > MAX_BODY_BYTES:
                self._refuse(header, _("a {type} message declaring {size} bytes, more than any "
                                       "band; the connection is closed").format(
                                           type=header.messageType or "?", size=header.bodySize))
                raise _ConnectionClosed()
            if len(body) != header.bodySize:
                body = bytearray()
                try:
                    body = bytearray(header.bodySize)
                except MemoryError:
                    # The message cannot be read, so the stream cannot be
                    # followed past it: the connection is closed (contract 5).
                    self._refuse(header, _("a {type} message of {size} bytes, for which there "
                                           "was no memory; the connection is closed").format(
                                               type=header.messageType or "?",
                                               size=header.bodySize))
                    raise _ConnectionClosed() from None
            self._receiveInto(sock, memoryview(body), header)
            now = self._clock()
            if header.messageType == "STRING":
                self._acceptString(header, body, now)
                continue
            try:
                band = parseBandMessage(header, body)
            except RefusedMessage as refusal:
                self._refuse(header, str(refusal))
                # Contract section 5: anything but a STRING here may have been
                # a band, so the cube being received cannot be trusted.
                try:
                    named = captureNamedByRefused(header, body)
                    tells = named is not None
                except RefusedMessage:
                    named, tells = None, True  # It may have named another
                with self._lock:
                    self._assembler.refuseBand(str(refusal))
                    if tells:
                        self._recordedCaptures[named] = None
                continue
            with self._lock:
                completed = self._assembler.accept(band, now)
                if RECORDED_CAPTURE_KEY in band.metadata:
                    self._recordedCaptures[band.metadata[RECORDED_CAPTURE_KEY]] = None
                self._messages.append(ReceivedMessage(
                    now, band.deviceName, "IMAGE", (band.samples, band.lines, 1),
                    band.dtype.name, band.bandNumber, band.wavelengthNm, band.simulated))
                if completed is not None:
                    completed.host, completed.port = self.host, self.port
                    completed.receivedAt = datetime.now()
                    # An unclaimed earlier cube is dropped, and freed with it,
                    # and reported (SLIA-047 review): the distributor reads
                    # the reports, Slicer only the newest cube.
                    if self._completed is not None:
                        self._assembler.reportDisplaced(self._completed)
                    self._completed = completed
                    # Kept here, it would live until the next band: a raw cube the
                    # distributor has calibrated is 1.9 GB (SLIA-051).
                    completed = None

    def _acceptString(self, header: MessageHeader, body, now: float) -> None:
        """A STRING is status for a person to read: kept with its text, never put in a cube."""
        try:
            message = parseStringMessage(header, body)
        except RefusedMessage as refusal:
            self._refuse(header, str(refusal))
            return
        with self._lock:
            self._messages.append(ReceivedMessage(now, message.deviceName, "STRING",
                                                  text=message.text, metadata=message.metadata))

    def _refuse(self, header: MessageHeader, reason: str) -> None:
        self._refuseMessage(header.deviceName, header.messageType, reason)

    def _refuseMessage(self, deviceName: str, messageType: str, reason: str) -> None:
        with self._lock:
            self._messages.append(ReceivedMessage(self._clock(), deviceName, messageType,
                                                  refusal=reason))
