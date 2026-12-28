"""Test clients, senders and fixtures for the distributor's tests.

The consumer here reads OpenIGTLink with its own parser, written from the
OpenIGTLink layout, so that what the distributor sends is not judged by the
reader the distributor itself uses. Every cube is a placeholder test fixture
written by the test, standing for no imagery.
"""

from __future__ import annotations

import itertools
import os
import random
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy

from stratum_processing.shared import igtl_transport

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SIMULATORS_ROOT = REPOSITORY_ROOT / "tools" / "simulators"
PROCESSING_ROOT = REPOSITORY_ROOT / "tools" / "processing"
WAIT_SEC = 30.0
STAND_IN_READY_LINE = "[stand-in] ready. Press Ctrl+C to stop."
PORT_TAKEN_TEXT = "already being served"
START_ATTEMPTS = 3

# Where `freeBasePort` looks: below 49152, from which Windows hands out ports to
# any program that asks for a free one, and above the ports SLIAFlow uses. A random
# start keeps two test runs apart; no port is offered twice in one run.
_TEST_PORTS = range(20000, 49000, 3)
_firstTestPort = random.randrange(len(_TEST_PORTS))
_testPorts = itertools.cycle((*_TEST_PORTS[_firstTestPort:], *_TEST_PORTS[:_firstTestPort]))

_HEADER = struct.Struct("> H 12s 20s I I Q Q")
_IMAGE_HEADER = struct.Struct("> H B B B B 3H 12f 3H 3H")
_SCALARS = {3: "u1", 5: "u2", 10: "f4"}


@dataclass
class Message:
    """One message as the test parser read it."""

    messageType: str
    deviceName: str
    headerVersion: int
    metadata: dict
    # IMAGE: the whole cube's (samples, lines, bands), the band's offset and pixels.
    size: tuple | None = None
    offset: int | None = None
    pixels: numpy.ndarray | None = field(default=None, repr=False)
    text: str | None = None

    @property
    def captureId(self):
        return self.metadata.get("SLIAFlow.CaptureId")


def parseMessage(header: bytes, body: bytes) -> Message:
    version, messageType, deviceName, _seconds, _fraction, _size, _crc = _HEADER.unpack(header)
    messageType = messageType.rstrip(b"\0").decode()
    deviceName = deviceName.rstrip(b"\0").decode()
    metadata = {}
    content = body
    if version >= 2:
        extendedSize, metadataHeaderSize, metadataSize, _id = struct.unpack_from("> H H I I", body)
        trailer = metadataHeaderSize + metadataSize
        content = body[extendedSize:len(body) - trailer]
        region = body[len(body) - trailer:]
        count = struct.unpack_from("> H", region)[0]
        position = metadataHeaderSize
        for index in range(count):
            keySize, _encoding, valueSize = struct.unpack_from("> H H I", region, 2 + 8 * index)
            key = region[position:position + keySize].decode()
            position += keySize
            metadata[key] = region[position:position + valueSize].decode()
            position += valueSize
    message = Message(messageType, deviceName, version, metadata)
    if messageType == "IMAGE":
        fields = _IMAGE_HEADER.unpack_from(content)
        components, scalar, endian = fields[1], fields[2], fields[3]
        message.size = tuple(fields[5:8])
        message.offset = fields[22]
        samples, lines = fields[23], fields[24]
        dtype = numpy.dtype(("<" if endian == 2 else ">") + _SCALARS[scalar])
        shape = (lines, samples) if components == 1 else (lines, samples, components)
        message.pixels = numpy.frombuffer(content[_IMAGE_HEADER.size:], dtype=dtype).reshape(
            shape)
    elif messageType == "STRING":
        _encoding, length = struct.unpack_from("> H H", content)
        message.text = content[4:4 + length].decode()
    return message


def _textEncoding(text: str) -> int:
    """IANA 3 (US-ASCII) for ASCII text, 106 (UTF-8) for any other."""
    return 3 if text.isascii() else 106


def _packVersion2(messageType: bytes, deviceName: str, content: bytes, metadata: dict) -> bytes:
    """A header version 2 message packed from the OpenIGTLink layout, CRC by the transport's reader.

    The metadata is packed here, not by pyigtl, so that a test of what the
    distributor sends does not depend on the encoder it uses itself.
    """
    from stratum_processing.shared import receivedCube

    entries = b"".join(struct.pack("> H H I", len(key.encode()), _textEncoding(value),
                                   len(value.encode())) for key, value in metadata.items())
    metadataHeader = struct.pack("> H", len(metadata)) + entries
    metadataBody = b"".join(key.encode() + value.encode() for key, value in metadata.items())
    body = (struct.pack("> H H I I", 12, len(metadataHeader), len(metadataBody), 0)
            + content + metadataHeader + metadataBody)
    return _HEADER.pack(2, messageType, deviceName.encode(), 0, 0, len(body),
                        receivedCube.crc64(body)) + body


def packString(text: str, deviceName: str, metadata: dict) -> bytes:
    """A header version 2 STRING packed from the OpenIGTLink layout."""
    encoded = text.encode()
    content = struct.pack("> H H", _textEncoding(text), len(encoded)) + encoded
    return _packVersion2(b"STRING", deviceName, content, metadata)


def packBandWithOwnMetadata(values: numpy.ndarray, bandNumber: int, metadata: dict) -> bytes:
    """Band `bandNumber` (from 1) at header version 2, its metadata packed by `_packVersion2`."""
    bands = values.shape[0]
    message = igtl_transport.ImageSlabMessage(values[bandNumber - 1], bands, bandNumber - 1,
                                              "HsCube", timestamp=0.0)
    return _packVersion2(b"IMAGE", "HsCube", message._pack_content(), metadata)


class Consumer:
    """A client of one distributor port that records every message, in order."""

    def __init__(self, port: int, *, reading: bool = True) -> None:
        self.messages: list = []
        self.closed = threading.Event()
        self._reading = threading.Event()
        if reading:
            self._reading.set()
        self._lock = threading.Lock()
        self.socket = socket.create_connection(("127.0.0.1", port), timeout=WAIT_SEC)
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _receive(self, size: int) -> bytes:
        data = bytearray()
        while len(data) < size:
            self._reading.wait()
            try:
                chunk = self.socket.recv(min(size - len(data), 1 << 16))
            except socket.timeout:
                continue
            if not chunk:
                raise ConnectionError("closed")
            data += chunk
        return bytes(data)

    def _read(self) -> None:
        try:
            while True:
                header = self._receive(_HEADER.size)
                bodySize = _HEADER.unpack(header)[5]
                message = parseMessage(header, self._receive(bodySize))
                with self._lock:
                    self.messages.append(message)
        except (OSError, ConnectionError, ValueError):
            self.closed.set()

    def pause(self) -> None:
        self._reading.clear()

    def resume(self) -> None:
        self._reading.set()

    def send(self, data: bytes) -> None:
        self.socket.sendall(data)

    def close(self) -> None:
        self._reading.set()
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.socket.close()
        self._thread.join(timeout=5.0)

    def snapshot(self) -> list:
        with self._lock:
            return list(self.messages)

    def bands(self) -> list:
        return [message for message in self.snapshot() if message.messageType == "IMAGE"]

    def strings(self, deviceName: str) -> list:
        return [message for message in self.snapshot()
                if message.messageType == "STRING" and message.deviceName == deviceName]

    def cubes(self) -> list:
        """Complete cubes in arrival order: (first band's metadata, values (bands, lines, samples))."""
        cubes, current = [], []
        for message in self.bands():
            if message.offset == 0:
                current = []
            current.append(message)
            bands = message.size[2]
            if len(current) == bands and [band.offset for band in current] == list(range(bands)):
                cubes.append((current[0].metadata, current,
                              numpy.stack([band.pixels for band in current])))
                current = []
        return cubes

    def waitFor(self, predicate, description: str, timeoutSec: float = WAIT_SEC):
        deadline = time.monotonic() + timeoutSec
        while time.monotonic() < deadline:
            if predicate(self):
                return
            time.sleep(0.02)
        raise AssertionError(f"Timed out waiting for {description}; received "
                             f"{[(m.messageType, m.deviceName, m.text) for m in self.snapshot()]}")


def closeWhenFileExists(variable: str) -> None:
    """Have this process stop, as when its window is closed, once the file named there exists."""
    from stratum_processing import worker

    path = os.environ.get(variable)
    if path:
        asked = worker.StopRequests.requested
        worker.StopRequests.requested = property(
            lambda requests: asked.fget(requests) or os.path.exists(path))


class RawSender:
    """A one-client server on a local port, a free one by default, standing for the app.

    It sends what it is given.
    """

    def __init__(self, port: int = 0) -> None:
        self._listener = socket.socket()
        self._listener.bind(("127.0.0.1", port))
        self._listener.listen(1)
        self.port = self._listener.getsockname()[1]
        self._client = None
        self._accepted = threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        try:
            self._client, _address = self._listener.accept()
        except OSError:
            return
        self._accepted.set()

    @property
    def reached(self) -> bool:
        """Whether a client is, or was last, connected."""
        return self._accepted.is_set()

    def send(self, *messages: bytes) -> None:
        if not self._accepted.wait(WAIT_SEC):
            raise AssertionError("The distributor never connected to the test sender.")
        for message in messages:
            self._client.sendall(message)

    def disconnect(self) -> None:
        """Close the client's connection; the next one is accepted again."""
        if self._client is not None:
            self._client.close()
            self._client = None
        self._accepted.clear()
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
        self._listener.close()


def packedBand(values: numpy.ndarray, bandNumber: int, *, metadata=None,
               deviceName: str = "HsCube", geometry: tuple | None = None) -> bytes:
    """Band `bandNumber` (from 1) of a cube, packed as the app sends it, by the stand-in's transport.

    `deviceName` and `geometry` (a coordinate system code and 12 matrix
    values) stand for a sender that gets them wrong; by default they are the app's.
    """
    bands = values.shape[0]
    if metadata is None:
        message = igtl_transport.buildImageSlabMessage(
            values[bandNumber - 1], bandCount=bands, bandIndex=bandNumber - 1,
            deviceName=deviceName, metadata={}, headerVersion=1, timestamp=0.0,
            geometry=geometry)
    else:
        message = igtl_transport.buildImageSlabMessage(
            values[bandNumber - 1], bandCount=bands, bandIndex=bandNumber - 1,
            deviceName=deviceName, metadata=metadata, geometry=geometry)
    return message.pack()


def fixtureCube(bands: int, *, lines: int = 3, samples: int = 4, value=None,
                dtype=numpy.float32) -> numpy.ndarray:
    """A placeholder cube: distinct values per band, or `value` everywhere."""
    if value is not None:
        return numpy.full((bands, lines, samples), value, dtype=dtype)
    values = (numpy.arange(bands * lines * samples) % 251) / 8.0
    return values.reshape(bands, lines, samples).astype(dtype)


FIXTURE_WAVELENGTHS = (470.0, 480.0, 540.0, 650.0, 710.0)


def writeFixtureCube(folder: Path, values: numpy.ndarray) -> Path:
    """An ENVI float32 BSQ cube the stand-in reads; returns its header."""
    folder.mkdir(parents=True, exist_ok=True)
    bands, lines, samples = values.shape
    wavelengths = ", ".join(f"{value:g}" for value in FIXTURE_WAVELENGTHS[:bands])
    header = folder / "LCTF_Calibrated_Cube_Single.hdr"
    header.write_text(
        "ENVI\n"
        f"samples = {samples}\nlines = {lines}\nbands = {bands}\n"
        "header offset = 0\nfile type = ENVI Standard\ndata type = 4\n"
        "interleave = bsq\nbyte order = 0\n"
        f"wavelength = {{{wavelengths}}}\n", encoding="ascii")
    values.astype("<f4").tofile(header.with_suffix(".dat"))
    return header


class StandInProcess:
    """The stand-in for IUMA's app, run from the repository .venv on free ports."""

    def __init__(self, header: Path, *options: str) -> None:
        for attempt in range(1, START_ATTEMPTS + 1):
            self.basePort = freeBasePort()
            self.lines: list = []
            self.process = subprocess.Popen(
                [sys.executable, "-m", "stratum_sim.iuma_app_standin", "--cube", str(header),
                 "--base-port", str(self.basePort), "--frame-rate", "2", *options],
                cwd=SIMULATORS_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, env=dict(os.environ, PYTHONUNBUFFERED="1"))
            self._reader = threading.Thread(target=self._read, daemon=True)
            self._reader.start()
            deadline = time.monotonic() + WAIT_SEC
            while time.monotonic() < deadline and self.process.poll() is None:
                if any(line.rstrip() == STAND_IN_READY_LINE for line in list(self.lines)):
                    return
                time.sleep(0.05)
            self.stop()
            output = "".join(self.lines)
            if PORT_TAKEN_TEXT not in output or attempt == START_ATTEMPTS:
                raise AssertionError(f"The stand-in did not start:\n{output}")

    @property
    def cubePort(self) -> int:
        return self.basePort + 2

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.append(line)

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
        self.process.wait(timeout=10)
        self._reader.join(timeout=5)


def processAlive(processId: int) -> bool:
    """Whether a process of this ID is still running (Windows)."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(0x1000, False, processId)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_uint32()
        kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def freeBasePort() -> int:
    """A port P with P, P + 1 and P + 2 free at this moment."""
    for _attempt in range(500):
        base = next(_testPorts)
        held = []
        try:
            for offset in range(3):
                candidate = socket.socket()
                held.append(candidate)
                candidate.bind(("127.0.0.1", base + offset))
        except OSError:
            continue
        finally:
            for candidate in held:
                candidate.close()
        return base
    raise AssertionError("No three consecutive free local ports were found.")
