"""The HS cube distributor: the one client of the app's cube port (ADR-0008, SLIA-047).

It reads the app's port 18946 with SLIAFlow's own reader, accepts a cube only
when its bands arrived as one capture (contract section 5), gives it a new
capture ID, and sends it whole to Slicer (18951), UC1 (18952) and UC2 (18953),
each on a port of its own. It sends nothing to the app, and it changes neither
the pixels nor the origin the sender declared, with one exception, off unless
asked for: it calibrates a raw cube and says so (SLIA-051, ADR-0010), with the
references it was given, or with those of the recorded capture the cube is.

Run it from tools/processing:

    ..\\..\\.venv\\Scripts\\python.exe -m stratum_processing.distributor

Prototype software, not clinically validated. Nothing here imports `slicer`.
"""

from __future__ import annotations

import argparse
import ctypes
import gc
import sys
import threading
import time
import uuid
import weakref
from dataclasses import dataclass, replace
from pathlib import Path

import numpy

from . import calibration, protocol
from .links import (
    DEFAULT_SEND_PROGRESS_TIMEOUT_SEC,
    ConsumerLink,
    Delivery,
    DistributedCube,
)
from .shared import igtl_transport, receivedCube

PREFIX = "[distributor]"
READY_LINE = "ready. Press Ctrl+C to stop."

# Contract section 13: the cube being received, the newest complete one, and
# one older one still being sent.
MAX_CUBES = 3
# The bytes those cubes may take together. The default is set from SLIA-047's
# measurements (tools/processing/README.md).
DEFAULT_BYTE_BUDGET = 4 * 1024**3
POLL_SEC = 0.01
# How long to wait for a released cube's memory to be given back.
RELEASE_WAIT_SEC = 2.0
# Packed bands kept for the second worker: a few, as both read at about one pace.
PACKED_BANDS_KEPT = 8
OLDER_RELEASED_REASON = ("the connection was closed to release an older cube still being "
                         "sent, as only one cube older than the newest is kept")


@dataclass
class DistributorSettings:
    appHost: str = protocol.DEFAULT_HOST
    appPort: int = protocol.APP_CUBE_PORT
    listenHost: str = protocol.DEFAULT_HOST
    slicerPort: int = protocol.SLICER_PORT
    uc1Port: int = protocol.UC1_PORT
    uc2Port: int = protocol.UC2_PORT
    idleSec: float = receivedCube.CUBE_IDLE_SEC
    byteBudget: int = DEFAULT_BYTE_BUDGET
    maxCubes: int = MAX_CUBES
    sendProgressTimeoutSec: float = DEFAULT_SEND_PROGRESS_TIMEOUT_SEC
    # The references to calibrate raw cubes with, or None to pass them on raw.
    references: calibration.References | None = None
    # Or the recorded captures to recognise raw cubes among. Not both.
    captures: calibration.RecordedCaptures | None = None


class CubeBuffer:
    """The memory of one cube, owned by the cube; the distributor counts these while they live."""

    def __init__(self, values: numpy.ndarray, sequence: int) -> None:
        self.values = values
        self.sequence = sequence

    @property
    def nbytes(self) -> int:
        return self.values.nbytes


def _megabytes(count: int) -> str:
    return f"{count / 1024**2:.0f} MB"


def _halvedGeometry(geometry: tuple | None) -> tuple | None:
    """The geometry of the central crop at half the size: twice the pixel spacing, one centre."""
    if geometry is None:
        return None
    return (geometry[0], *(2 * value for value in geometry[1:7]), *geometry[7:])


def describeCube(cube) -> str:
    return (f"{cube.bands} bands of {cube.samples} x {cube.lines} {cube.dtype.name}, "
            f"{_megabytes(cube.values.nbytes)}")


class Distributor:
    """Reads the app's cubes and serves them on three ports, each on threads of its own."""

    def __init__(self, settings: DistributorSettings | None = None, report=print) -> None:
        self.settings = settings or DistributorSettings()
        self._report = report
        self._reader = receivedCube.HsCubeReader(
            self.settings.appHost, self.settings.appPort, allocate=self._allocate,
            idleSec=self.settings.idleSec)
        ports = {protocol.SLICER: self.settings.slicerPort, protocol.UC1: self.settings.uc1Port,
                 protocol.UC2: self.settings.uc2Port}
        self.links = {
            consumer: ConsumerLink(
                consumer, self.settings.listenHost, port, packBand=self._packBand,
                onConnected=self._onConnected, onSkipped=self._onSkipped,
                onDelivered=self._onDelivered,
                onMessage=self._onMessage if consumer == protocol.SLICER else None,
                report=report, sendProgressTimeoutSec=self.settings.sendProgressTimeoutSec)
            for consumer, port in ports.items()
        }
        # Guards the newest cube and offer, and is held while they are offered,
        # so that offers reach each link in the order the cubes completed: a
        # replay or a request read under it cannot be overtaken by a newer cube
        # (SLIA-047 review). A link's own lock is taken under it, never the
        # other way round.
        self._lock = threading.Lock()
        self._memoryLock = threading.Lock()
        self._packLock = threading.Lock()
        # The bands packed last, oldest first: (cube sequence, work ID, band index) to bytes.
        self._packed: dict = {}
        self._buffers: weakref.WeakSet = weakref.WeakSet()
        self._nextSequence = 1
        self._latest: DistributedCube | None = None
        self._latestOffer: Delivery | None = None
        self._appState = receivedCube.STATE_OFF
        self._receiving = False
        # Why the references named at the start no longer apply (SLIA-051).
        self._declarationEnded: str | None = None
        # The raw cube being calibrated: it is not one that can be released.
        self._calibrating: int | None = None
        self._stopRequested = threading.Event()
        self._thread: threading.Thread | None = None
        self.peakHeldCubes = 0
        self.peakHeldBytes = 0
        self.completedCount = 0

    # --- Lifecycle -------------------------------------------------------

    def __enter__(self) -> Distributor:
        self.start()
        return self

    def __exit__(self, exceptionType, exceptionValue, traceback) -> None:
        self.stop()

    def start(self) -> None:
        """Serve the three ports, then connect to the app. Raises PortRefusedError."""
        started = []
        try:
            for link in self.links.values():
                link.start()
                started.append(link)
        except Exception:
            for link in started:
                link.stop()
            raise
        for consumer, link in self.links.items():
            self._report(f"Serving {consumer} on {link.host}:{link.port}.")
        self._reader.start()
        self._thread = threading.Thread(target=self._run, name="distributor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopRequested.set()
        if self._thread is not None:
            self._thread.join(timeout=10.0)
            self._thread = None
        self._reader.stop()
        for link in self.links.values():
            link.stop()
        with self._lock:
            self._latest = self._latestOffer = None

    # --- Memory (contract section 13) ------------------------------------

    def heldCubes(self) -> list:
        """The cube buffers alive now, oldest first."""
        return sorted(self._buffers, key=lambda buffer: buffer.sequence)

    def _allocate(self, bands: int, lines: int, samples: int, dtype):
        """The reader's allocation of a new cube, within the cube and byte limits."""
        needed = bands * lines * samples * numpy.dtype(dtype).itemsize
        with self._memoryLock:
            refusal = self._makeRoom(needed)
            if refusal is not None:
                self._report(f"Skipping a cube of {bands} bands of {samples} x {lines} "
                             f"{numpy.dtype(dtype).name}: {refusal}")
                raise receivedCube.CubeRefused(refusal)
            values = numpy.empty((bands, lines, samples), dtype=numpy.dtype(dtype))
            buffer = CubeBuffer(values, self._nextSequence)
            self._nextSequence += 1
            self._buffers.add(buffer)
            held = self.heldCubes()
            self.peakHeldCubes = max(self.peakHeldCubes, len(held))
            self.peakHeldBytes = max(self.peakHeldBytes, sum(item.nbytes for item in held))
        return buffer, values

    def _fits(self, needed: int) -> bool:
        held = self.heldCubes()
        return (len(held) + 1 <= self.settings.maxCubes
                and sum(item.nbytes for item in held) + needed <= self.settings.byteBudget)

    def _makeRoom(self, needed: int) -> str | None:
        """Release the oldest cubes still being sent until a new one fits; else say why not."""
        if needed > self.settings.byteBudget:
            return (f"it needs {_megabytes(needed)}, more than the distributor's budget of "
                    f"{_megabytes(self.settings.byteBudget)}")
        while not self._fits(needed):
            # The newest cube is read and the oldest other one released under
            # one lock, so that a cube completed meanwhile is never released.
            with self._lock:
                latest = None if self._latest is None else self._latest.sequence
                candidates = [buffer.sequence for buffer in self.heldCubes()
                              if buffer.sequence not in (latest, self._calibrating)]
                if not candidates:
                    held = self.heldCubes()
                    return (f"it needs {_megabytes(needed)} and the distributor holds "
                            f"{len(held)} cube(s), {_megabytes(sum(b.nbytes for b in held))}, "
                            f"within a budget of {_megabytes(self.settings.byteBudget)} "
                            f"and {self.settings.maxCubes} cubes")
                oldest = candidates[0]
                self._release(oldest, "its cube was released to make room for a newer one")
            deadline = time.monotonic() + RELEASE_WAIT_SEC
            while any(buffer.sequence == oldest for buffer in self._buffers):
                if time.monotonic() > deadline:
                    return "a cube still being sent could not be released in time"
                gc.collect()
                time.sleep(POLL_SEC)
        return None

    def _release(self, sequence: int, reason: str) -> None:
        """Stop sending the cube of `sequence` on every link. Called under `self._lock`."""
        for link in self.links.values():
            link.release(sequence, reason)

    def _releaseOlderSends(self, latest: int) -> None:
        """Contract section 13: besides the newest cube, one older cube may still be sent.

        Called under `self._lock` once the newest cube, `latest`, was offered.
        Every older cube still being sent, but the newest of them, is released.
        """
        sending = sorted({sequence for sequence in
                          (link.sendingSequence() for link in self.links.values())
                          if sequence is not None and sequence != latest})
        for sequence in sending[:-1]:
            self._release(sequence, OLDER_RELEASED_REASON)

    # --- Sending ---------------------------------------------------------

    def _packBand(self, delivery: Delivery, bandIndex: int) -> bytes:
        """One band as bytes. UC1 and UC2 get the same bytes, so a band is packed once for both."""
        distributed = delivery.distributed
        key = (distributed.sequence, delivery.workId, bandIndex)
        with self._packLock:
            packed = self._packed.get(key)
            if packed is None:
                cube = distributed.cube
                packed = igtl_transport.buildImageSlabMessage(
                    cube.values[bandIndex], bandCount=cube.bands, bandIndex=bandIndex,
                    deviceName=protocol.CUBE_DEVICE_NAME,
                    metadata=protocol.bandMetadata(cube, distributed.captureId, bandIndex,
                                                   delivery.workId),
                    geometry=cube.geometry).pack()
                self._packed[key] = packed
                while len(self._packed) > PACKED_BANDS_KEPT:
                    self._packed.pop(next(iter(self._packed)))
        return packed

    def _sendStatus(self, text: str, state: str, **ids) -> None:
        message = igtl_transport.buildStringMessage(
            text, protocol.STATUS_DEVICE_NAME, protocol.statusMetadata(state, text, **ids))
        self.links[protocol.SLICER].sendControl(message.pack())

    def _onConnected(self, link: ConsumerLink) -> None:
        """Contract section 10: a late client gets the newest cube, a worker the newest offer."""
        with self._lock:
            latest, offer = self._latest, self._latestOffer
            if link.consumer == protocol.SLICER:
                self._sendAppState()
                if latest is not None:
                    link.offer(Delivery(latest, None, "replay"))
            elif offer is not None:
                link.offer(offer)

    def _onSkipped(self, link: ConsumerLink, delivery: Delivery, reason: str) -> None:
        captureId = delivery.distributed.captureId
        text = f"{link.consumer} did not get capture {captureId}: {reason}."
        self._report(text)
        self._sendStatus(text, protocol.STATE_SKIPPED, CaptureId=captureId,
                         WorkId=delivery.workId, Consumer=link.consumer)

    def _onDelivered(self, link: ConsumerLink, delivery: Delivery, seconds: float) -> None:
        workId = "" if delivery.workId in (None, delivery.distributed.captureId) else (
            f", work ID {delivery.workId}")
        self._report(f"Sent capture ID {delivery.distributed.captureId} to {link.consumer} "
                     f"({delivery.kind}{workId}) in {seconds:.2f} s.")

    def _onMessage(self, link: ConsumerLink, message) -> None:
        """Contract section 9: a CaptureRequest from Slicer."""
        if message.deviceName != protocol.REQUEST_DEVICE_NAME:
            self._report(f"Slicer sent a STRING '{message.deviceName}'; ignored.")
            return
        metadata = message.metadata
        captureId = metadata.get(protocol.CAPTURE_ID_KEY)
        requestId = metadata.get(protocol.REQUEST_ID_KEY)
        refusal = receivedCube.contractVersionRefusal(metadata)
        if refusal is not None:
            reason = f"The request has {refusal}."
        elif not receivedCube.isContractId(requestId):
            reason = f"The request ID {requestId} is not 32 lowercase hexadecimal characters."
        else:
            reason = None
        offer = None
        if reason is None:
            with self._lock:
                latest = self._latest
                if latest is None:
                    reason = "The distributor holds no cube yet."
                elif captureId != latest.captureId:
                    reason = (f"The distributor holds capture {latest.captureId}, not "
                              f"{captureId}; only the newest complete cube can be sent again.")
                else:
                    offer = Delivery(latest, requestId, "request")
                    self._latestOffer = offer
                    for consumer in protocol.WORKERS:
                        self.links[consumer].offer(offer)
        if offer is not None:
            state, text = protocol.STATE_ACCEPTED, (
                f"Capture {captureId} is offered again to UC1 and UC2 as work {requestId}.")
        else:
            state, text = protocol.STATE_SKIPPED, reason
        self._report(f"Capture request {requestId}: {state}. {text}")
        metadata = protocol.statusMetadata(state, None if offer else reason,
                                           CaptureId=captureId, RequestId=requestId)
        reply = igtl_transport.buildStringMessage(text, protocol.REPLY_DEVICE_NAME, metadata)
        link.sendControl(reply.pack())

    # --- Reading the app -------------------------------------------------

    def _sendAppState(self) -> None:
        settings = self.settings
        address = f"{settings.appHost}:{settings.appPort}"
        if self._receiving:
            self._sendStatus(f"Receiving a cube from the app at {address}.",
                             protocol.STATE_RECEIVING)
        elif self._appState == receivedCube.STATE_CONNECTED:
            self._sendStatus(f"Connected to the app at {address}; waiting for a cube.",
                             protocol.STATE_WAITING)
        else:
            self._sendStatus(f"Nothing answers at {address}; trying again.",
                             protocol.STATE_WAITING)

    def _run(self) -> None:
        while not self._stopRequested.wait(POLL_SEC):
            update = self._reader.poll()
            self._followDeclaration(update)
            if update.state != self._appState:
                self._appState = update.state
                address = f"{self.settings.appHost}:{self.settings.appPort}"
                if update.state == receivedCube.STATE_CONNECTED:
                    self._report(f"Connected to the app's cube port at {address}.")
                else:
                    self._report(f"Nothing answers at {address}; trying again.")
                self._receiving = False
                self._sendAppState()
            for message in update.messages:
                if message.refusal is not None:
                    self._report(f"Refused from the app: {message.refusal}.")
                elif message.bandNumber == 1:
                    self._receiving = True
                    self._report(f"Receiving a cube of {message.size[0]} x {message.size[1]} "
                                 f"{message.scalarType}.")
                    self._sendAppState()
            for dropped in update.dropped:
                self._receiving = False
                text = (f"Dropped a cube of {dropped.bandsDeclared} bands: received "
                        f"{receivedCube.formatBandRanges(dropped.received) or 'none'}. "
                        f"{dropped.detail}")
                self._report(text)
                self._sendStatus(text, protocol.STATE_SKIPPED)
            if update.completed is not None:
                self._receiving = False
                self._distribute(update.completed)
            del update

    # --- Calibration (SLIA-051) ------------------------------------------

    def _endDeclaration(self, reason: str) -> None:
        if self._declarationEnded is None:
            self._declarationEnded = reason
            self._report(f"The references of {self.settings.references.captureName} are used no "
                         f"more: {reason}. Cubes are passed on as they come until the "
                         "distributor is started again with references.")

    def _followDeclaration(self, update) -> None:
        """The references were named for one connection and one capture.

        Another connection may be another session. What the sender named is read
        from all it sent, as the cube that named another capture may be dropped.
        """
        references = self.settings.references
        if references is None:
            return
        for name in update.recordedCaptures:
            if name is None:
                self._endDeclaration("a message among the bands was refused, and which capture it "
                                     "was of is not known")
            elif name != references.captureName:
                self._endDeclaration(f"the sender named capture {name}")
        if update.connectionLost:
            self._endDeclaration("the connection to the app was lost, and what sends now may be "
                                 "another capture or session")

    def _referencesFor(self, cube) -> tuple:
        """(the references for a raw cube, how they match it), or (None, why there are none)."""
        references, captures = self.settings.references, self.settings.captures
        if captures is None:
            if self._declarationEnded is not None:
                return None, self._declarationEnded
            return references, (calibration.MATCH_DECLARED if cube.recordedCapture is None
                                else calibration.MATCH_NAMED)
        self._report("Looking for the raw cube among the recorded captures in "
                     f"{captures.folder}.")
        try:
            return captures.referencesFor(cube.values, cube.recordedCapture)
        except (calibration.CalibrationError, OSError, MemoryError) as error:
            return None, str(error) or "there was no memory for its references"

    def _calibrated(self, cube):
        """The cube calibrated, or as it came with the reason why not."""
        if cube.dtype != calibration.RAW_DTYPE:
            return cube
        references, match = self._referencesFor(cube)
        reason = match if references is None else references.refusal(
            (cube.bands, cube.lines, cube.samples), cube.wavelengths)
        if reason is None:
            self._calibrating = cube.owner.sequence
            try:
                buffer, values = self._allocate(*references.outputShape, numpy.float32)
                started = time.monotonic()
                references.calibrate(cube.values, values)
            except (receivedCube.CubeRefused, MemoryError) as error:
                reason = f"there was no memory for the calibrated cube ({error})"
            finally:
                self._calibrating = None
        if reason is not None:
            detail = f"not calibrated by the distributor: {reason}"
            self._report(f"The cube is {detail}.")
            return replace(cube, calibrationDetail=detail)
        detail = references.detail(match)
        self._report(f"The raw cube was {detail}. It took {time.monotonic() - started:.2f} s; "
                     f"{references.whiteNotAboveDark} values have a white not above its dark.")
        return replace(cube, owner=buffer, values=values, calibrationDetail=detail,
                       wavelengths=tuple(f"{value:g}" for value in references.wavelengths),
                       geometry=_halvedGeometry(cube.geometry))

    def _distribute(self, cube) -> None:
        if cube.calibrationDetail is not None:
            # Workers copy it to their results and Slicer compares the two: it has to be ours.
            self._report(f"The sender's {protocol.CALIBRATION_DETAIL_KEY} is not passed on: only "
                         "the distributor says how it calibrated a cube.")
            cube = replace(cube, calibrationDetail=None)
        if self.settings.references is not None or self.settings.captures is not None:
            cube = self._calibrated(cube)
        distributed = DistributedCube(cube, uuid.uuid4().hex, cube.owner.sequence)
        automatic = Delivery(distributed, distributed.captureId, "live")
        origin = cube.dataOrigin or protocol.RECEIVED_ORIGIN
        sender = (f", sender capture ID {cube.senderCaptureId}"
                  if cube.senderCaptureId is not None else "")
        self._report(f"Cube complete: capture ID {distributed.captureId}, {describeCube(cube)}, "
                     f"{origin}{sender}.")
        with self._lock:
            self._latest = distributed
            self._latestOffer = automatic
            self.links[protocol.SLICER].offer(Delivery(distributed, None, "live"))
            for consumer in protocol.WORKERS:
                self.links[consumer].offer(automatic)
            self._releaseOlderSends(distributed.sequence)
            self.completedCount += 1


# ----------------------------------------------------------------------
# The command line
# ----------------------------------------------------------------------


class _ProcessMemoryCounters(ctypes.Structure):
    """`PROCESS_MEMORY_COUNTERS`."""

    _fields_ = [("cb", ctypes.c_uint32), ("PageFaultCount", ctypes.c_uint32)] + [
        (name, ctypes.c_size_t) for name in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
            "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
            "PagefileUsage", "PeakPagefileUsage")]


def peakProcessMemory() -> tuple | None:
    """(peak working set, peak private bytes) of this process, or None where unreadable."""
    if sys.platform != "win32":
        return None
    counters = _ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    psapi = ctypes.WinDLL("psapi")
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p,
                                           ctypes.POINTER(_ProcessMemoryCounters),
                                           ctypes.c_uint32]
    if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters),
                                      counters.cb):
        return None
    return counters.PeakWorkingSetSize, counters.PeakPagefileUsage


class _PrefixedLines:
    """A text stream that starts every line it writes with the distributor's label."""

    def __init__(self, stream) -> None:
        self._stream = stream
        self._atLineStart = True
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        with self._lock:
            for piece in text.splitlines(keepends=True):
                if self._atLineStart and piece.strip():
                    self._stream.write(f"{PREFIX} ")
                self._stream.write(piece)
                self._atLineStart = piece.endswith("\n")
            self._stream.flush()
        return len(text)

    def flush(self) -> None:
        self._stream.flush()


def _parseArguments(argv):
    defaults = DistributorSettings()
    parser = argparse.ArgumentParser(
        prog="python -m stratum_processing.distributor",
        description="The HS cube distributor: the one client of the app's cube port, which sends "
                    "each complete cube, with a capture ID, to Slicer, UC1 and UC2.")
    parser.add_argument("--app-host", default=defaults.appHost,
                        help="host of the app or its stand-in (default: %(default)s)")
    parser.add_argument("--app-port", type=int, default=defaults.appPort,
                        help="the app's HS cube port (default: %(default)s)")
    parser.add_argument("--listen-host", default=defaults.listenHost,
                        help="address the consumer ports listen on (default: %(default)s)")
    parser.add_argument("--slicer-port", type=int, default=defaults.slicerPort)
    parser.add_argument("--uc1-port", type=int, default=defaults.uc1Port)
    parser.add_argument("--uc2-port", type=int, default=defaults.uc2Port)
    parser.add_argument("--byte-budget-mb", type=float, default=defaults.byteBudget / 1024**2,
                        help="memory the cubes held may take together (default: %(default)g)")
    parser.add_argument("--send-timeout", type=float, default=defaults.sendProgressTimeoutSec,
                        help="seconds a consumer may read nothing before it is disconnected "
                             "(default: %(default)g)")
    parser.add_argument("--duration", type=float, default=None,
                        help="stop after this many seconds (default: until Ctrl+C)")
    group = parser.add_argument_group(
        "calibration", "Off unless asked for: --captures for recorded captures, or the other four "
        "together, as a raw cube does not say whose references or which variant apply "
        "(docs/development/calibration.md).")
    group.add_argument("--captures", type=Path, default=None,
                       help="folder with recorded captures, only read: a raw cube equal to one's "
                            "raw_data is calibrated with that capture's own references")
    group.add_argument("--references", type=Path, default=None,
                       help="folder with WR, DR and DR_WR, only read")
    group.add_argument("--references-of", default=None,
                       help="the capture or acquisition session the references belong to")
    group.add_argument("--crop-samples", type=int, default=None,
                       help="samples of the calibrated cube: half the crop's width, 1080 or 1301 "
                            "in IUMA's captures")
    group.add_argument("--band-averaging", choices=("on", "off"), default=None,
                       help="mean of bands b-5 to b+4: on in IUMA's 1301-sample cubes, off in "
                            "the 1080-sample ones")
    arguments = parser.parse_args(argv)
    asked = {"--references": arguments.references, "--references-of": arguments.references_of,
             "--crop-samples": arguments.crop_samples, "--band-averaging": arguments.band_averaging}
    missing = [name for name, value in asked.items() if value in (None, "")]
    if missing and len(missing) < len(asked):
        parser.error(f"calibration needs {', '.join(missing)} too; there is no default")
    if arguments.captures is not None and not missing:
        parser.error("--captures finds the references by itself: leave the other four out")
    if arguments.captures is not None and not arguments.captures.is_dir():
        parser.error(f"--captures: {arguments.captures} is not a folder")
    return arguments


def main(argv=None) -> int:
    sys.stdout = _PrefixedLines(sys.stdout)
    sys.stderr = _PrefixedLines(sys.stderr)
    arguments = _parseArguments(argv)
    settings = DistributorSettings(
        appHost=arguments.app_host, appPort=arguments.app_port, listenHost=arguments.listen_host,
        slicerPort=arguments.slicer_port, uc1Port=arguments.uc1_port,
        uc2Port=arguments.uc2_port, byteBudget=int(arguments.byte_budget_mb * 1024**2),
        sendProgressTimeoutSec=arguments.send_timeout)
    print("Prototype software, not clinically validated.")
    if arguments.references is not None:
        started = time.monotonic()
        try:
            settings.references = references = calibration.References(
                arguments.references, arguments.references_of, arguments.crop_samples,
                arguments.band_averaging == "on")
        except (calibration.CalibrationError, OSError) as refusal:
            print(f"ERROR: {refusal}")
            return 1
        print(f"Raw cubes are calibrated with the references of {references.captureName} in "
              f"{references.folder}, read in {time.monotonic() - started:.1f} s, "
              f"{_megabytes(references.nbytes)} kept. Provisional: IUMA has not confirmed the "
              "recipe.")
    if arguments.captures is not None:
        settings.captures = calibration.RecordedCaptures(arguments.captures)
        print(f"A raw cube that is a recorded capture in {arguments.captures} is calibrated with "
              "that capture's references. Provisional: IUMA has not confirmed the recipe.")
    distributor = Distributor(settings, report=print)
    try:
        distributor.start()
    except igtl_transport.PortRefusedError as refusal:
        print(f"ERROR: {refusal}")
        return 1
    print(f"Reading the app's cubes from {settings.appHost}:{settings.appPort}; budget "
          f"{_megabytes(settings.byteBudget)} and {settings.maxCubes} cubes; a consumer that "
          f"reads nothing for {settings.sendProgressTimeoutSec:g} s is disconnected.")
    print(READY_LINE)
    with igtl_transport.InterruptFlag() as interrupt:
        deadline = None if arguments.duration is None else time.monotonic() + arguments.duration
        while not interrupt.requested and (deadline is None or time.monotonic() < deadline):
            time.sleep(0.1)
    distributor.stop()
    peak = peakProcessMemory()
    held = (f"at most {distributor.peakHeldCubes} cube(s), "
            f"{_megabytes(distributor.peakHeldBytes)}, held at once")
    if peak is not None:
        print(f"Peak memory: working set {_megabytes(peak[0])}, private {_megabytes(peak[1])}; "
              f"{held}.")
    else:
        print(f"Peak memory: {held}.")
    print("stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
