"""Receive a separate process's status and results, and decide which one is shown (SLIA-048).

ADR-0008 runs UC1 and UC2 outside Slicer. Each serves its own port, and Slicer
is its client (contract sections 1, 6, 8 and 11): UC2 sends `UC2Status`
STRINGs and, after each `finished`, its map as one `UC2Result` IMAGE; UC1
sends `UC1Status` and, after each `finished`, its five images as `UC1Result`
IMAGEs, in a fixed order (SLIA-049).

- `ResultLinkReader` is a socket thread, one link's client, as `HsCubeReader`
  is for the cube: every message is read whole, in order, with its own
  metadata, and checked before anything uses it. OpenIGTLinkIF is not used: it
  keeps a key a later message leaves out, and keeps one message per device
  name (contract section 2).
- `ResultBundler` puts a `finished` status and the images that follow it
  together, and hands over only a whole, checked result (section 11).
- `OutcomeMatcher` decides, from the stream's order and the capture ID of the
  cube on HS Cube, which result is current, which waits for its cube, and when
  the result shown becomes previous (ADR-0008 decision 4, section 10).
- `packStringMessage` packs the request Slicer sends the distributor
  (section 9): Slicer has no pyigtl.

Nothing here imports `slicer`, so all of it is tested on its own.
"""

import math
import socket
import struct
import threading
import time
from dataclasses import dataclass, field

import numpy as np

from .SLIAFlowReceivedCube import (
    _HEADER,
    _IMAGE_HEADER,
    CALIBRATION_DETAIL_KEY,
    CAPTURE_ID_KEY,
    DATA_ORIGIN_KEY,
    HEADER_SIZE,
    SIMULATION_DETAIL_KEY,
    STATE_CONNECTED,
    STATE_OFF,
    STATE_WAITING,
    WORK_ID_KEY,
    MessageHeader,
    ReceivedMessage,
    RefusedMessage,
    _checkedBody,
    _splitVersion2,
    contractVersionRefusal,
    crc64,
    isContractId,
    parseHeader,
    parseStringMessage,
)
from .SLIAFlowUc1Run import OUTPUT_FILE_NAMES as UC1_OUTPUT_FILES

try:
    from slicer.i18n import tr as _
except ImportError:  # Outside Slicer, messages stay in English.
    def _(text):
        return text

# The contract this side follows (docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md).
CONTRACT_VERSION = "1.1"

# Section 1: the processes' ports, and section 8: their device names.
UC1_PORT = 18954
UC1_STATUS_DEVICE = "UC1Status"
UC1_RESULT_DEVICE = "UC1Result"
UC2_PORT = 18956
UC2_STATUS_DEVICE = "UC2Status"
UC2_RESULT_DEVICE = "UC2Result"
DISTRIBUTOR_STATUS_DEVICE = "DistributorStatus"
CAPTURE_REQUEST_DEVICE = "CaptureRequest"
CAPTURE_REPLY_DEVICE = "CaptureReply"
# Section 6: UC2's one image is the PNG it writes, `<folder>-BVMap.png`.
UC2_OUTPUT_SUFFIX = "-BVMap.png"

# Section 2: the keys this side adds to those of the cube.
STATE_KEY = "SLIAFlow.State"
REASON_KEY = "SLIAFlow.Reason"
REQUEST_ID_KEY = "SLIAFlow.RequestId"
RUN_ID_KEY = "SLIAFlow.RunId"
RUN_SECONDS_KEY = "SLIAFlow.RunSeconds"
OUTPUT_FILE_KEY = "SLIAFlow.OutputFile"
OUTPUT_INDEX_KEY = "SLIAFlow.OutputIndex"
OUTPUT_COUNT_KEY = "SLIAFlow.OutputCount"

# Sections 8 and 9: states.
STATE_WAITING_WORD = "waiting"
STATE_RECEIVING_WORD = "receiving"
STATE_RUNNING = "running"
STATE_FINISHED = "finished"
STATE_FAILED = "failed"
STATE_SKIPPED = "skipped"
STATE_ACCEPTED = "accepted"
WORKER_STATES = (STATE_WAITING_WORD, STATE_RECEIVING_WORD, STATE_RUNNING, STATE_FINISHED,
                 STATE_FAILED, STATE_SKIPPED)
REPLY_STATES = (STATE_ACCEPTED, STATE_SKIPPED)
# Section 14.
DATA_ORIGINS = ("simulated", "received")

# A result whose images have not all arrived this long after its `finished` is
# discarded (section 11).
RESULT_TIMEOUT_SEC = 10.0
RETRY_SEC = 1.0
CONNECT_TIMEOUT_SEC = 2.0
READ_POLL_SEC = 0.25
# Once a message has begun, this long without a byte closes the connection.
STALL_SEC = 10.0
# A result image is samples x lines x 3 bytes; a raw-sized one is 26.5 MB.
MAX_BODY_BYTES = 1 << 28
_UINT8 = 3


# ----------------------------------------------------------------------
# Messages
# ----------------------------------------------------------------------


def _textEncoding(text: str) -> int:
    """IANA 3 (US-ASCII) for ASCII text, 106 (UTF-8) for any other."""
    return 3 if text.isascii() else 106


def packStringMessage(text: str, deviceName: str, metadata: dict) -> bytes:
    """A header version 2 STRING with metadata, packed from the OpenIGTLink layout."""
    encoded = text.encode("utf-8")
    content = struct.pack("> H H", _textEncoding(text), len(encoded)) + encoded
    items = [(key.encode("utf-8"), value.encode("utf-8"), _textEncoding(value))
             for key, value in metadata.items()]
    metadataHeader = struct.pack("> H", len(items)) + b"".join(
        struct.pack("> H H I", len(key), encoding, len(value)) for key, value, encoding in items)
    metadataBody = b"".join(key + value for key, value, _encoding in items)
    body = (struct.pack("> H H I I", 12, len(metadataHeader), len(metadataBody), 0)
            + content + metadataHeader + metadataBody)
    now = time.time()
    seconds = int(now)
    header = _HEADER.pack(2, b"STRING", deviceName.encode("utf-8")[:20], seconds,
                          int((now - seconds) * 2**32) & 0xFFFFFFFF, len(body), crc64(body))
    return header + body


@dataclass(frozen=True)
class ResultImage:
    """One result image, checked: (lines, samples, 3) uint8 RGB, top row first."""

    deviceName: str
    metadata: dict
    pixels: np.ndarray = field(repr=False)

    @property
    def captureId(self) -> str:
        return self.metadata[CAPTURE_ID_KEY]

    @property
    def workId(self) -> str:
        return self.metadata[WORK_ID_KEY]

    @property
    def runId(self) -> str:
        return self.metadata[RUN_ID_KEY]

    @property
    def outputFile(self) -> str:
        return self.metadata[OUTPUT_FILE_KEY]

    @property
    def outputIndex(self) -> int:
        return int(self.metadata[OUTPUT_INDEX_KEY])

    @property
    def outputCount(self) -> int:
        return int(self.metadata[OUTPUT_COUNT_KEY])

    @property
    def dataOrigin(self) -> str:
        return self.metadata[DATA_ORIGIN_KEY]

    @property
    def simulationDetail(self) -> str | None:
        return self.metadata.get(SIMULATION_DETAIL_KEY)

    @property
    def provenance(self) -> tuple:
        """(origin, simulation detail, calibration detail), each its own; None for one absent."""
        return (self.dataOrigin, self.simulationDetail or None,
                self.metadata.get(CALIBRATION_DETAIL_KEY) or None)


def _idRefusal(metadata: dict, key: str, required: bool) -> str | None:
    value = metadata.get(key)
    if value is None:
        return _("no {key}").format(key=key) if required else None
    if not isContractId(value):
        return _("{key} {value}, not 32 lowercase hexadecimal characters").format(
            key=key, value=value)
    return None


def _positiveInteger(text) -> int | None:
    try:
        value = int(str(text).strip())
    except ValueError:
        return None
    return value if value >= 1 else None


def parseResultImage(header: MessageHeader, body, deviceName: str) -> ResultImage:
    """Read one result image (contract section 6), or raise RefusedMessage saying why not."""
    body = _checkedBody(header, body)
    if header.messageType != "IMAGE":
        raise RefusedMessage(_("a {type} message, not an IMAGE").format(
            type=header.messageType or "?"))
    if header.deviceName != deviceName:
        raise RefusedMessage(_("an IMAGE from device {name!r}, not {expected}").format(
            name=header.deviceName, expected=deviceName))
    if header.headerVersion != 2:
        raise RefusedMessage(_("an IMAGE with header version {version}, not 2").format(
            version=header.headerVersion))
    try:
        content, metadata = _splitVersion2(body)
        fields = _IMAGE_HEADER.unpack_from(content)
    except (struct.error, ValueError) as error:
        raise RefusedMessage(_("an IMAGE that could not be read ({error})").format(
            error=error)) from error
    components, scalarCode = fields[1], fields[2]
    size = tuple(fields[5:8])
    offset, subvolume = tuple(fields[20:23]), tuple(fields[23:26])
    samples, lines, depth = size
    if components != 3 or scalarCode != _UINT8:
        raise RefusedMessage(_("an IMAGE of {components} component(s) of scalar type {code}, "
                               "not RGB uint8").format(components=components, code=scalarCode))
    if depth != 1 or samples == 0 or lines == 0 or subvolume != size or offset != (0, 0, 0):
        raise RefusedMessage(_("an IMAGE of {size} at {offset}, not one whole picture").format(
            size=" x ".join(map(str, subvolume)), offset=offset))
    pixelBytes = content[_IMAGE_HEADER.size:]
    if len(pixelBytes) != samples * lines * 3:
        raise RefusedMessage(_("an IMAGE with {actual} bytes of pixels for {expected}").format(
            actual=len(pixelBytes), expected=samples * lines * 3))
    refusal = contractVersionRefusal(metadata)
    for key in (CAPTURE_ID_KEY, WORK_ID_KEY, RUN_ID_KEY):
        refusal = refusal or _idRefusal(metadata, key, required=True)
    if refusal is None and metadata.get(DATA_ORIGIN_KEY) not in DATA_ORIGINS:
        refusal = _("data origin {value!r}").format(value=metadata.get(DATA_ORIGIN_KEY))
    if refusal is None and not metadata.get(OUTPUT_FILE_KEY):
        refusal = _("no {key}").format(key=OUTPUT_FILE_KEY)
    index = _positiveInteger(metadata.get(OUTPUT_INDEX_KEY))
    count = _positiveInteger(metadata.get(OUTPUT_COUNT_KEY))
    if refusal is None and (index is None or count is None or index > count):
        refusal = _("output {index} of {count}").format(
            index=metadata.get(OUTPUT_INDEX_KEY), count=metadata.get(OUTPUT_COUNT_KEY))
    if refusal is not None:
        raise RefusedMessage(_("a result image with {problem}").format(problem=refusal))
    pixels = np.frombuffer(pixelBytes, dtype=np.uint8).reshape(lines, samples, 3).copy()
    return ResultImage(header.deviceName, metadata, pixels)


@dataclass(frozen=True)
class WorkerStatus:
    """One checked status of a process (contract section 8)."""

    deviceName: str
    text: str
    metadata: dict

    @property
    def state(self) -> str:
        return self.metadata[STATE_KEY]

    @property
    def captureId(self) -> str | None:
        return self.metadata.get(CAPTURE_ID_KEY)

    @property
    def workId(self) -> str | None:
        return self.metadata.get(WORK_ID_KEY)

    @property
    def runId(self) -> str | None:
        return self.metadata.get(RUN_ID_KEY)

    @property
    def reason(self) -> str | None:
        return self.metadata.get(REASON_KEY)

    @property
    def runSeconds(self) -> float | None:
        value = self.metadata.get(RUN_SECONDS_KEY)
        return None if value is None else float(value)


def parseWorkerStatus(message, deviceName: str) -> WorkerStatus:
    """Check a STRING (the reader's StringMessage) as a process's status, or raise RefusedMessage."""
    if message.deviceName != deviceName:
        raise RefusedMessage(_("a STRING from device {name!r}, not {expected}").format(
            name=message.deviceName, expected=deviceName))
    metadata = message.metadata
    refusal = contractVersionRefusal(metadata)
    state = metadata.get(STATE_KEY)
    if refusal is None and state not in WORKER_STATES:
        refusal = _("state {state!r}").format(state=state)
    started = state in (STATE_RUNNING, STATE_FINISHED)
    if refusal is None:
        refusal = (_idRefusal(metadata, CAPTURE_ID_KEY,
                              required=state in (STATE_RUNNING, STATE_FINISHED, STATE_FAILED))
                   or _idRefusal(metadata, WORK_ID_KEY,
                                 required=state in (STATE_RUNNING, STATE_FINISHED, STATE_FAILED))
                   or _idRefusal(metadata, RUN_ID_KEY, required=started))
    if refusal is None:
        seconds = metadata.get(RUN_SECONDS_KEY)
        needed = state == STATE_FINISHED or (state == STATE_FAILED and RUN_ID_KEY in metadata)
        if seconds is None and needed:
            refusal = _("no {key}").format(key=RUN_SECONDS_KEY)
        elif seconds is not None:
            try:
                value = float(seconds)
            except ValueError:
                value = math.nan
            if not math.isfinite(value) or value < 0:
                refusal = _("{key} {value!r}").format(key=RUN_SECONDS_KEY, value=seconds)
    if refusal is not None:
        raise RefusedMessage(_("a status with {problem}").format(problem=refusal))
    return WorkerStatus(message.deviceName, message.text, metadata)


# ----------------------------------------------------------------------
# Results (section 11)
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class WorkerOutcome:
    """The end of one piece of work: a whole result, or a failure."""

    status: WorkerStatus
    images: tuple = ()

    @property
    def succeeded(self) -> bool:
        return self.status.state == STATE_FINISHED

    @property
    def captureId(self) -> str:
        return self.status.captureId

    @property
    def workId(self) -> str:
        return self.status.workId

    @property
    def runId(self) -> str | None:
        return self.status.runId

    @property
    def reason(self) -> str | None:
        return self.status.reason


def provenanceText(origin: str | None, detail: str | None, calibration: str | None) -> str:
    """An origin, its simulation detail and the calibration, told apart, as a refusal quotes them."""
    text = f"{origin} ({detail})" if detail else str(origin)
    return f"{text}, calibration {calibration}" if calibration else text


def uc1BundleRefusal(images) -> str | None:
    """UC1's result is its five images, in the contract's order (section 6, ADR-0003 decision 5).

    They are of one run on one cube, so they declare one origin, one simulation
    detail and one calibration.
    """
    files = tuple(image.outputFile for image in images)
    if files != tuple(UC1_OUTPUT_FILES):
        return _("UC1's result is {expected}, in that order, not {files}").format(
            expected=", ".join(UC1_OUTPUT_FILES), files=", ".join(files) or _("no image"))
    first = images[0]
    for image in images[1:]:
        if image.provenance != first.provenance:
            return _("its images do not declare one provenance: {firstFile} {first}, "
                     "{file} {other}").format(
                firstFile=first.outputFile,
                first=provenanceText(*first.provenance),
                file=image.outputFile,
                other=provenanceText(*image.provenance))
    return None


def uc2BundleRefusal(images) -> str | None:
    """UC2's result is its one map, `<folder>-BVMap.png` (contract section 6)."""
    if len(images) != 1 or not images[0].outputFile.endswith(UC2_OUTPUT_SUFFIX):
        return _("UC2's result is one {suffix} image, not {files}").format(
            suffix=UC2_OUTPUT_SUFFIX, files=", ".join(image.outputFile for image in images))
    return None


class ResultBundler:
    """Status and images in stream order, into statuses and whole results. Not thread-safe."""

    INCOMPLETE_DETAIL = _("A result of capture {captureId} was discarded before it was whole: "
                          "{why}.")

    def __init__(self, validateBundle=None, timeoutSec: float = RESULT_TIMEOUT_SEC) -> None:
        self._validate = validateBundle
        self.timeoutSec = timeoutSec
        self._finished: WorkerStatus | None = None
        self._images: list = []
        self._since = 0.0

    @property
    def collecting(self) -> bool:
        return self._finished is not None

    def _discard(self, why: str) -> str | None:
        finished, self._finished, self._images = self._finished, None, []
        if finished is None:
            return None
        return self.INCOMPLETE_DETAIL.format(captureId=finished.captureId, why=why)

    def connectionLost(self) -> str | None:
        """Discard a result not yet whole; the text says so, or None."""
        return self._discard(_("the connection was lost"))

    def tick(self, now: float) -> str | None:
        if self._finished is not None and now - self._since >= self.timeoutSec:
            return self._discard(_("its images did not arrive within {seconds:g} s").format(
                seconds=self.timeoutSec))
        return None

    def status(self, status: WorkerStatus, now: float) -> tuple:
        """(events, refusal): the status, or the start of a result; a refusal names what was lost."""
        refusal = None
        if self._finished is not None:
            refusal = self._discard(_("another status came first"))
        if status.state == STATE_FINISHED:
            self._finished, self._images, self._since = status, [], now
            return [], refusal
        if status.state == STATE_FAILED:
            return [WorkerOutcome(status)], refusal
        return [status], refusal

    def image(self, image: ResultImage) -> tuple:
        """(events, refusal) for one image: the whole result once its last image arrived."""
        finished = self._finished
        if finished is None:
            return [], _("a result image of capture {captureId} with no finished status before "
                         "it").format(captureId=image.captureId)
        expectedIndex = len(self._images) + 1
        if ((image.captureId, image.workId, image.runId)
                != (finished.captureId, finished.workId, finished.runId)
                or image.outputIndex != expectedIndex
                or (self._images and image.outputCount != self._images[0].outputCount)):
            return [], self._discard(_("image {index} of {count} does not belong to it").format(
                index=image.outputIndex, count=image.outputCount))
        self._images.append(image)
        if len(self._images) < image.outputCount:
            return [], None
        images = tuple(self._images)
        self._finished, self._images = None, []
        refusal = self._validate(images) if self._validate is not None else None
        if refusal is not None:
            return [], self.INCOMPLETE_DETAIL.format(captureId=finished.captureId, why=refusal)
        return [WorkerOutcome(finished, images)], None


# ----------------------------------------------------------------------
# Which result is shown (ADR-0008 decision 4, section 10)
# ----------------------------------------------------------------------


class OutcomeMatcher:
    """One process's results against the cube on HS Cube.

    - `shown` is the result of the cube on HS Cube, or None. `shownPrevious`
      says that a later run of the same capture failed.
    - `failure` is the last failure for that cube, if it came after `shown`:
      a failed run, or a result `validate` refused. `failureReason` says why.
      It stays until a result is shown or another cube arrives.
    - `waiting` is the latest outcome of another capture: it may be that of a
      cube still arriving, and is applied when that cube arrives.
    - `activity` is the last status for that cube, or not about a cube.

    Stream order decides: a later outcome replaces an earlier one. An outcome
    already shown, sent again after a reconnection, changes nothing.

    `validate(outcome)` is asked about each result before it is shown, and
    returns why it cannot be, or None. A refused result does not replace the
    one shown.

    The caller says with `confirmShown` that `shown` is in the scene. A
    result that `refuse` takes back gives way to the last one confirmed, not
    to one that came after it in the same poll and was never installed.
    """

    def __init__(self, validate=None) -> None:
        self._validate = validate
        self.reset()

    def reset(self) -> None:
        self.cubeCaptureId: str | None = None
        self.shown: WorkerOutcome | None = None
        self.shownPrevious = False
        self.failure: WorkerOutcome | None = None
        self.failureReason: str | None = None
        self._installed: WorkerOutcome | None = None
        self.waiting: WorkerOutcome | None = None
        self.activity: WorkerStatus | None = None

    def cubeArrived(self, captureId: str | None) -> bool:
        """A new cube is on HS Cube: what was shown is not about it. True if anything changed."""
        if captureId == self.cubeCaptureId:
            return False
        self.cubeCaptureId = captureId
        self.shown, self.shownPrevious, self.activity = None, False, None
        self.failure, self.failureReason, self._installed = None, None, None
        waiting = self.waiting
        if waiting is not None and captureId is not None and waiting.captureId == captureId:
            self.waiting = None
            self._apply(waiting)
        return True

    def outcomeArrived(self, outcome: WorkerOutcome) -> bool:
        """True if what is shown for the cube on HS Cube changed."""
        latest = self.failure or self.shown
        if latest is not None and (latest.runId, latest.status.state, latest.workId) == (
                outcome.runId, outcome.status.state, outcome.workId):
            return False
        if self.cubeCaptureId is None or outcome.captureId != self.cubeCaptureId:
            self.waiting = outcome
            return False
        self._apply(outcome)
        return True

    def statusArrived(self, status: WorkerStatus) -> bool:
        """True if the status is about the cube on HS Cube, or about no cube."""
        if status.captureId is not None and status.captureId != self.cubeCaptureId:
            return False
        self.activity = status
        return True

    def confirmShown(self) -> None:
        """`shown` is what is in the scene, or None: a result taken back later gives way to it."""
        self._installed = self.shown

    def refuse(self, outcome: WorkerOutcome, reason: str) -> None:
        """The result shown could not be shown after all: the last one confirmed is shown again."""
        if outcome is self.shown:
            self.shown = self._installed
        self._fail(outcome, reason)

    def _apply(self, outcome: WorkerOutcome) -> None:
        self.activity = None
        if outcome.succeeded:
            refusal = self._validate(outcome) if self._validate is not None else None
            if refusal is None:
                self.shown, self.shownPrevious = outcome, False
                self.failure, self.failureReason = None, None
                return
            self._fail(outcome, refusal)
        else:
            self._fail(outcome, outcome.reason)

    def _fail(self, outcome: WorkerOutcome, reason: str | None) -> None:
        self.failure, self.failureReason = outcome, reason
        self.shownPrevious = self.shown is not None


# ----------------------------------------------------------------------
# The socket thread
# ----------------------------------------------------------------------


@dataclass
class ResultLinkUpdate:
    """Everything since the last poll."""

    state: int
    stateSince: float
    # ReceivedMessage per message, for the row.
    messages: list
    # WorkerStatus and WorkerOutcome, in stream order.
    events: list = field(default_factory=list)


class _ConnectionClosed(Exception):
    pass


class ResultLinkReader:
    """A process's result port, as its one client: reads, checks and bundles on its own thread."""

    STALLED_MESSAGE = _("a message that stopped after {received} of {size} bytes for {seconds} s; "
                        "the connection is closed")

    def __init__(self, host: str, port: int, *, statusDevice: str = UC2_STATUS_DEVICE,
                 resultDevice: str = UC2_RESULT_DEVICE, validateBundle=uc2BundleRefusal,
                 clock=time.monotonic, resultTimeoutSec: float = RESULT_TIMEOUT_SEC) -> None:
        self.host = host
        self.port = int(port)
        self.statusDevice = statusDevice
        self.resultDevice = resultDevice
        self._clock = clock
        self._bundler = ResultBundler(validateBundle, resultTimeoutSec)
        self._lock = threading.Lock()
        self._stopRequested = threading.Event()
        self._thread: threading.Thread | None = None
        self._socket: socket.socket | None = None
        self._state = STATE_OFF
        self._stateSince = clock()
        self._messages: list = []
        self._events: list = []

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stopRequested.clear()
        self._setState(STATE_WAITING)
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name=f"SLIAFlow results {self.port}")
        self._thread.start()

    def stop(self, timeoutSec: float = 5.0) -> None:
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
            self._bundler.connectionLost()
            self._messages, self._events = [], []
        self._setState(STATE_OFF)

    def poll(self) -> ResultLinkUpdate:
        """What happened since the last poll. Called on the main thread."""
        with self._lock:
            self._noteRefusal(self._bundler.tick(self._clock()))
            update = ResultLinkUpdate(self._state, self._stateSince, self._messages, self._events)
            self._messages, self._events = [], []
        return update

    def _setState(self, state: int) -> None:
        with self._lock:
            if state != self._state:
                self._state = state
                self._stateSince = self._clock()

    def _noteRefusal(self, refusal: str | None, deviceName: str = "",
                     messageType: str = "") -> None:
        """Called under the lock."""
        if refusal:
            self._messages.append(ReceivedMessage(self._clock(), deviceName, messageType,
                                                  refusal=refusal))

    def _run(self) -> None:
        while not self._stopRequested.is_set():
            try:
                sock = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT_SEC)
            except OSError:
                self._setState(STATE_WAITING)
                self._stopRequested.wait(RETRY_SEC)
                continue
            self._socket = sock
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
                    self._noteRefusal(self._bundler.connectionLost())
                self._setState(STATE_WAITING)
            if not self._stopRequested.is_set():
                self._stopRequested.wait(RETRY_SEC)

    def _receive(self, sock, size: int, begun: bool) -> bytearray:
        data = bytearray(size)
        view = memoryview(data)
        received = 0
        lastProgress = self._clock()
        while received < size:
            if self._stopRequested.is_set():
                raise _ConnectionClosed()
            try:
                count = sock.recv_into(view[received:])
            except socket.timeout:
                now = self._clock()
                with self._lock:
                    self._noteRefusal(self._bundler.tick(now))
                if (begun or received) and now - lastProgress >= STALL_SEC:
                    with self._lock:
                        self._noteRefusal(self.STALLED_MESSAGE.format(
                            received=received, size=size, seconds=f"{STALL_SEC:g}"))
                    raise _ConnectionClosed() from None
                continue
            if count == 0:
                raise _ConnectionClosed()
            received += count
            lastProgress = self._clock()
        return data

    def _readMessages(self, sock) -> None:
        while not self._stopRequested.is_set():
            header = parseHeader(self._receive(sock, HEADER_SIZE, begun=False))
            if header.bodySize > MAX_BODY_BYTES:
                with self._lock:
                    self._noteRefusal(_("a {type} message declaring {size} bytes; the connection "
                                        "is closed").format(type=header.messageType or "?",
                                                            size=header.bodySize),
                                      header.deviceName, header.messageType)
                raise _ConnectionClosed()
            body = self._receive(sock, header.bodySize, begun=True)
            self._dispatch(header, body, self._clock())

    def _dispatch(self, header: MessageHeader, body, now: float) -> None:
        try:
            if header.messageType == "STRING":
                status = parseWorkerStatus(parseStringMessage(header, body), self.statusDevice)
                with self._lock:
                    events, refusal = self._bundler.status(status, now)
                    self._noteRefusal(refusal)
                    self._messages.append(ReceivedMessage(now, status.deviceName, "STRING",
                                                          text=status.text,
                                                          metadata=status.metadata))
                    self._events += events
                return
            image = parseResultImage(header, body, self.resultDevice)
        except RefusedMessage as refusal:
            with self._lock:
                self._noteRefusal(str(refusal), header.deviceName, header.messageType)
            return
        lines, samples = image.pixels.shape[:2]
        with self._lock:
            events, refusal = self._bundler.image(image)
            self._noteRefusal(refusal, header.deviceName, header.messageType)
            self._messages.append(ReceivedMessage(now, image.deviceName, "IMAGE",
                                                  size=(samples, lines, 1), scalarType="uint8",
                                                  metadata=image.metadata))
            self._events += events
