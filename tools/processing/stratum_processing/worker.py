"""What the UC1 and UC2 processes share: one algorithm outside Slicer (ADR-0008).

SLIA-048 wrote it for UC2; SLIA-049 moved it here, so that the UC1 process
runs the same code around another algorithm. A worker process is a client of
one of the distributor's worker ports, read with SLIAFlow's own
`HsCubeReader`, and the server of its own result port, which Slicer reads. For
each cube it receives it:

1. makes it runnable as SLIAFlow does (`SLIAFlowWorkCube`): a raw uint16 cube,
   or one whose wavelengths are not known, is refused with SLIAFlow's reason;
2. writes it to `<work root>/received-from-app/`, never in `input/`;
3. runs the algorithm with SLIAFlow's own checks, lock and timeout (a
   `SLIAFlowUc1Run.BuildRun`), started with `subprocess` instead of Qt;
4. sends `finished` and the result, or `failed` and the reason, with the
   cube's capture ID, the work ID and its own run ID (contract sections 6 to 8);
5. deletes the cube it wrote.

The work folder has one owner: `start` takes an operating-system lock in the
work root before anything is written, and a second process on the same work
root, UC1's or UC2's, is refused: both write the same folder in it. Windows releases that lock when the process ends, however it
ends, so it is never left behind. A work root in `input/` is refused.

The worker thread starts each run and is the only one that cancels it. `stop`
asks it to, and waits for the run's end: a result being read when it asks is
read and the build lock released first. If the algorithm's program cannot be
confirmed to have ended, or the worker has not ended, the build lock and the
cube written stay and `stop` returns False; the work root stays held until a
later `stop` sees the worker end.

One cube runs at a time and one waits; a newer cube takes the waiting place
(section 12). A work ID it has already taken is not run again (section 10).
Slicer, when it connects, gets the last result or failure again, then what the
process is doing now.

A subclass (`uc1.Uc1Process`, `uc2.Uc2Process`) says which algorithm it runs:
its build, its run, and the result it sends.

A window in the same process (`window.py`, SLIA-057) is told what happens
through `onEvent`, as `WorkerEvent`s; nothing here imports Qt.

Prototype software, not clinically validated. Nothing here imports `slicer`.
"""

from __future__ import annotations

import argparse
import functools
import os
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import numpy

from . import protocol
from .child_process import PopenProcess
from .distributor import peakProcessMemory
from .links import DEFAULT_SEND_PROGRESS_TIMEOUT_SEC, ConsumerLink
from .shared import REPOSITORY_ROOT, igtl_transport, receivedCube, workCube

READY_LINE = "ready. Press Ctrl+C to stop."
POLL_SEC = 0.01
CONSUMER = "Slicer"
INPUT_FOLDER = REPOSITORY_ROOT / "input"
# One name for UC1 and UC2: they write the same folder in a work root.
WORK_LOCK_NAME = ".work-root.lock"
# How long `stop` waits for the worker to end its run: the longer of the
# kill's own wait (child_process.KILL_WAIT_SEC) and that for a result being
# read (SLIAFlowUc1Run.FINISH_WAIT_SEC), and some margin.
STOP_WAIT_SEC = 15.0
STDIN_STOP_LINE = "Standard input closed: stopping."
# What a `WorkerEvent` tells, beside the contract's running, finished and failed.
EVENT_DISTRIBUTOR = "distributor"
EVENT_RECEIVED = "received"
EVENT_OFFERED_AGAIN = "offered again"
EVENT_NOT_RECEIVED = "not received"
EVENT_READER_ENDED = "reader ended"


class WorkRootRefusedError(RuntimeError):
    """The work root is in input/, cannot be written, or another process owns it."""


class DistributorAddressError(ValueError):
    """The distributor's host or port is not an address that can ever answer."""


# Why `WorkerProcess.start` refuses to start.
START_REFUSALS = (igtl_transport.PortRefusedError, WorkRootRefusedError, DistributorAddressError)


def distributorAddressRefusal(host: str, port: int) -> str | None:
    """Why nothing can ever answer at `host:port`, or None. The name is not looked up."""
    problem = None
    if not 1 <= port <= 65535:
        problem = "the port is not from 1 to 65535"
    elif not host.strip():
        problem = "the host is empty"
    else:
        try:
            host.encode("idna")  # As the socket does.
        except UnicodeError as error:
            problem = f"the host is not a valid name ({error})"
    return None if problem is None else (
        f"The distributor's address {host}:{port} cannot be used: {problem}.")


def workRootRefusal(workRoot, name: str) -> str | None:
    """Why the `name` process may not write its cubes under `workRoot`, or None."""
    inputFolder = INPUT_FOLDER.resolve()
    root = Path(workRoot).resolve()
    for path in (root, (root / workCube.WORK_CUBE_NAME).resolve()):
        if path == inputFolder or inputFolder in path.parents:
            return (f"The work root {Path(workRoot)} is in {inputFolder}; the {name} process "
                    "never writes in input/. Give a folder under build/.")
    return None


class WorkRootLock:
    """The work root's one owner: an operating-system lock that ends with its process."""

    def __init__(self, root, name: str) -> None:
        self.path = Path(root) / WORK_LOCK_NAME
        self._name = name
        self._file = None

    @property
    def held(self) -> bool:
        return self._file is not None

    def acquire(self) -> None:
        """Hold the work root, or raise WorkRootRefusedError. Nothing else is written."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self.path, "a+b")
        except OSError as error:
            raise WorkRootRefusedError(
                f"The work root {self.path.parent} cannot be used: {error}") from error
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            handle.close()
            raise WorkRootRefusedError(
                f"Another {self._name} process, or one of the other algorithm, uses the work root "
                f"{self.path.parent}; stop it, or give this one another --work-root.") from error
        self._file = handle

    def release(self) -> None:
        handle, self._file = self._file, None
        if handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            handle.close()


@dataclass
class WorkerSettings:
    """Where a worker process reads cubes, serves Slicer, runs and writes."""

    distributorHost: str = protocol.DEFAULT_HOST
    distributorPort: int = 0
    listenHost: str = protocol.DEFAULT_HOST
    resultPort: int = 0
    buildRoot: Path = Path()
    # Where each received cube is written, and deleted after its run.
    workRoot: Path = Path()
    timeoutSec: float = 60.0
    idleSec: float = receivedCube.CUBE_IDLE_SEC
    sendProgressTimeoutSec: float = DEFAULT_SEND_PROGRESS_TIMEOUT_SEC


@dataclass(eq=False)
class Work:
    """One cube offered for one work ID."""

    cube: object = field(repr=False)
    captureId: str
    workId: str
    # The provenance the sender declared, passed on unchanged (section 14).
    origin: str = protocol.RECEIVED_ORIGIN
    detail: str | None = None
    # The distributor's own calibration of the cube, passed on as it says it (SLIA-051).
    calibration: str | None = None


@dataclass(frozen=True, eq=False)
class WorkerEvent:
    """One thing that happened, for a window in the same process (SLIA-057).

    `kind` is EVENT_DISTRIBUTOR (`connected` says whether the distributor
    answers), EVENT_RECEIVED (a whole cube arrived), EVENT_OFFERED_AGAIN (the
    distributor's newest cube is one already taken, which is not run again),
    EVENT_NOT_RECEIVED (a newer cube was refused or dropped, or came without
    IDs or with those of another cube, for the `reason`), EVENT_READER_ENDED
    (no cube can be received any more, for the `reason`), or STATE_RUNNING,
    STATE_FINISHED or STATE_FAILED for the work named. A cube is told as received before its run can start.
    """

    kind: str
    captureId: str | None = None
    workId: str | None = None
    connected: bool = False
    # Why it failed, was not received, or can no longer be.
    reason: str = ""
    seconds: float | None = None
    origin: str = ""
    detail: str | None = None
    # The images of a finished run, as decoded: (lines, samples, 3) uint8 by file name.
    outputs: dict = field(default_factory=dict, repr=False)


class WorkerProcess:
    """Runs an algorithm on each cube from the distributor and serves the results, on threads.

    A subclass gives:

    - `NAME` ("UC1"), `STATUS_DEVICE` and `RESULT_DEVICE`, and `RESULT_NOUN`
      ("a map") and `RESULTS_NOUN` ("maps"), for the messages;
    - `BUILD_TYPE`, the staged build's class (a `LockedBuild`), and
      `BUILD_SCRIPT`, the script that makes it;
    - `_newRun(calibrated, onFinished)`, a `BuildRun` on the cube written,
      or a `REFUSALS` error saying why the cube cannot be run;
    - `_outputs(result)`, the images sent after `finished`, by file name and in
      the contract's order (section 6), and `_reportResult`, what it prints of
      them.

    `onEvent` is called with each `WorkerEvent`, on the thread where it
    happened, and must return at once.
    """

    NAME = ""
    STATUS_DEVICE = ""
    RESULT_DEVICE = ""
    RESULT_NOUN = "a result"
    RESULTS_NOUN = "results"
    BUILD_TYPE = None
    BUILD_SCRIPT = ""
    # The errors a run, or the making of one, refuses a cube with.
    REFUSALS: tuple = ()

    def __init__(self, settings: WorkerSettings, report=print, processType=PopenProcess,
                 *, onEvent=None) -> None:
        self.settings = settings
        self._report = report
        self._onEvent = onEvent or (lambda event: None)
        self._processType = functools.partial(processType, report=report)
        self._build = self.BUILD_TYPE(self.settings.buildRoot)
        self._workFolder = Path(self.settings.workRoot) / workCube.WORK_CUBE_NAME
        self._workLock = WorkRootLock(self.settings.workRoot, self.NAME)
        self._reader = receivedCube.HsCubeReader(
            self.settings.distributorHost, self.settings.distributorPort,
            idleSec=self.settings.idleSec)
        self._link = ConsumerLink(
            CONSUMER, self.settings.listenHost, self.settings.resultPort,
            packBand=self._noBands, onConnected=self._onSlicerConnected,
            onSkipped=lambda *arguments: None, onDelivered=lambda *arguments: None,
            report=report, sendProgressTimeoutSec=self.settings.sendProgressTimeoutSec)
        # Guards the queue: the run in progress, the one cube waiting, and the
        # work IDs taken. A link's own lock is taken under it, never the other way.
        self._condition = threading.Condition()
        self._waiting: Work | None = None
        self._current: Work | None = None
        # The capture ID of each.
        self._seenWork: dict = {}
        # Set when a run's program could not be confirmed to have ended: its
        # cube and the build lock stay.
        self._leftBehind = False
        # What Slicer is sent when it connects: the last outcome, then the state now.
        self._sendLock = threading.Lock()
        self._lastOutcome: list = []
        self._state: bytes | None = None
        self._distributorState = receivedCube.STATE_OFF
        # Why no cube can be received any more, once the reader has ended by itself.
        self._readerProblem = ""
        self._stopRequested = threading.Event()
        self._threads: list = []

    # --- What a subclass gives ---------------------------------------------

    def _newRun(self, calibrated, onFinished):
        raise NotImplementedError

    def _outputs(self, result) -> dict:
        raise NotImplementedError

    def _reportResult(self, work: Work, result, runId: str) -> None:
        raise NotImplementedError

    @property
    def resultPort(self) -> int:
        return self._link.port

    def buildRefusal(self) -> str | None:
        """Why no run can start: the program was never built. Each run checks the rest."""
        program = self._build.executablePath
        if program.is_file():
            return None
        return f"{program} is missing. Build {self.NAME} with {self.BUILD_SCRIPT}."

    # --- Lifecycle -------------------------------------------------------

    def start(self) -> None:
        """Hold the work root, serve the result port, then connect to the distributor.

        Raises one of START_REFUSALS, and then holds nothing.
        """
        refusal = distributorAddressRefusal(self.settings.distributorHost,
                                            self.settings.distributorPort)
        if refusal is not None:
            raise DistributorAddressError(refusal)
        refusal = workRootRefusal(self.settings.workRoot, self.NAME)
        if refusal is not None:
            raise WorkRootRefusedError(refusal)
        self._workLock.acquire()
        try:
            self._link.start()
        except BaseException as error:
            self._workLock.release()
            if (isinstance(error, (OSError, OverflowError))
                    and not isinstance(error, igtl_transport.PortRefusedError)):
                # An address that is not this computer's, or no port number.
                raise igtl_transport.PortRefusedError(
                    f"The result port {self.settings.listenHost}:{self.settings.resultPort} "
                    f"cannot be opened: {error}") from error
            raise
        self._report(f"Serving Slicer on {self._link.host}:{self._link.port}.")
        self._setState(self._waitingText())
        self._reader.start()
        label = self.NAME.lower()
        for target, name in ((self._poll, f"{label} reader"), (self._work, f"{label} worker")):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> bool:
        """Have the worker kill a run in progress, then stop. False if a run may go on.

        Only the worker starts and cancels a run, so a run it is starting is
        cancelled too. The cube written is deleted and the work root released
        only once the algorithm's program is known to have ended and the
        threads have: a thread still alive is kept, and joined again by the
        next `stop`.
        """
        self._stopRequested.set()
        with self._condition:
            self._condition.notify_all()
        for thread in self._threads:
            thread.join(timeout=STOP_WAIT_SEC)
        self._threads = [thread for thread in self._threads if thread.is_alive()]
        stuck = [thread.name for thread in self._threads]
        self._reader.stop()
        self._link.stop()
        if stuck or self._leftBehind:
            self._report(f"{self.NAME} may still be running ({', '.join(stuck) or 'not ended'}): "
                         f"the cube in {self._workFolder} and {self._build.lockPath} stay. Once "
                         f"this process has ended, --reclaim-build-lock deletes the lock if no "
                         f"{self.NAME} runs.")
            return False
        if self._workLock.held:
            # Only the work root's owner deletes what is in it.
            workCube.removeWorkCube(self._workFolder)
            self._workLock.release()
        return True

    # --- What Slicer is sent ---------------------------------------------

    def _noBands(self, delivery, bandIndex):
        raise RuntimeError(f"The {self.NAME} process sends no cube.")

    def _status(self, state: str, text: str, work: Work | None = None, **ids) -> bytes:
        if work is not None:
            ids.update(CaptureId=work.captureId, WorkId=work.workId)
        reason = ids.pop("Reason", None)
        metadata = protocol.statusMetadata(state, reason, **ids)
        return igtl_transport.buildStringMessage(text, self.STATUS_DEVICE, metadata).pack()

    def _send(self, *messages: bytes, outcome: bool = False) -> None:
        with self._sendLock:
            if outcome:
                self._lastOutcome = list(messages)
            for message in messages:
                self._link.sendControl(message)

    def _setState(self, text: str, state: str = protocol.STATE_WAITING,
                  work: Work | None = None, **ids) -> None:
        self._report(text)
        message = self._status(state, text, work, **ids)
        with self._sendLock:
            self._state = message
            self._link.sendControl(message)

    def _onSlicerConnected(self, link: ConsumerLink) -> None:
        """Contract section 10: the last outcome again, with its run ID, then the state now."""
        with self._sendLock:
            for message in self._lastOutcome:
                link.sendControl(message)
            if self._state is not None:
                link.sendControl(self._state)

    def _waitingText(self) -> str:
        if self._readerProblem:
            return self._readerProblem
        address = f"{self.settings.distributorHost}:{self.settings.distributorPort}"
        if self._distributorState == receivedCube.STATE_CONNECTED:
            return f"Waiting for a cube from the distributor at {address}."
        return (f"Nothing answers at {address}, the distributor's {self.NAME} port; "
                "trying again.")

    def _resultImage(self, work: Work, pixels, fileName: str, runId: str, index: int,
                     count: int) -> bytes:
        """Section 6: one result image, pixels as decoded, with the cube's IDs and provenance."""
        metadata = {
            protocol.CONTRACT_VERSION_KEY: protocol.CONTRACT_VERSION,
            protocol.CAPTURE_ID_KEY: work.captureId,
            protocol.DATA_ORIGIN_KEY: work.origin,
            protocol.WORK_ID_KEY: work.workId,
            protocol.RUN_ID_KEY: runId,
            protocol.OUTPUT_FILE_KEY: fileName,
            protocol.OUTPUT_INDEX_KEY: str(index),
            protocol.OUTPUT_COUNT_KEY: str(count),
        }
        if work.detail is not None:
            metadata[protocol.SIMULATION_DETAIL_KEY] = work.detail
        if work.calibration is not None:
            metadata[protocol.CALIBRATION_DETAIL_KEY] = work.calibration
        values = numpy.ascontiguousarray(pixels, dtype=numpy.uint8)[numpy.newaxis, ...]
        return igtl_transport.buildImageMessage(values, self.RESULT_DEVICE, metadata).pack()

    # --- Reading the distributor -----------------------------------------

    def _poll(self) -> None:
        """Follow the reader until the stop. If either ends before, no cube comes: say so."""
        try:
            self._followReader()
            problem = "its thread stopped"
        except Exception as error:
            problem = repr(error)
        if self._stopRequested.is_set():
            return
        self._reader.stop()
        self._readerProblem = (f"No new cube will be received: start {self.NAME} again. Its "
                               f"process no longer reads the distributor ({problem}).")
        self._onEvent(WorkerEvent(EVENT_READER_ENDED, reason=self._readerProblem))
        self._tellWaiting()

    def _tellWaiting(self) -> None:
        with self._condition:
            idle = self._current is None and self._waiting is None
        if idle:
            self._setState(self._waitingText())
        else:
            self._report(self._waitingText())

    def _followReader(self) -> None:
        """Take what the reader gives until the stop, or until the reader's thread has ended."""
        running = True
        while running and not self._stopRequested.wait(POLL_SEC):
            # Asked first, so that the last poll has all that an ended reader left.
            running = self._reader.running
            update = self._reader.poll()
            if update.state != self._distributorState:
                self._distributorState = update.state
                self._onEvent(WorkerEvent(
                    EVENT_DISTRIBUTOR, connected=update.state == receivedCube.STATE_CONNECTED))
                self._tellWaiting()
            self._follow(update)
            del update

    def _follow(self, update) -> None:
        """Take the cube of one poll, and tell what was not received before and after it.

        The reader gives refusals and drops apart, so which of the two came
        last is not known: the last of each is told, together.
        """
        completedAt, droppedAfter = -1, False
        if update.completed is not None:
            # A completed cube clears both, so either is of a cube after it.
            droppedAfter = bool(update.progress.incompleteDetail
                                or update.progress.previousIncompleteDetail)
            completedAt = self._completionIndex(update, droppedAfter)
        # Of each side, the last refusal and the last drop.
        before, after = {}, {}
        for index, message in enumerate(update.messages):
            if message.refusal is None:
                continue
            text = f"Refused from the distributor: {message.refusal}."
            if message.messageType == "STRING":
                self._report(text)  # A status, never part of a cube.
            else:
                self._report(text)
                (after if index > completedAt else before)["refused"] = text
        for dropped in update.dropped:
            text = f"Dropped a cube of {dropped.bandsDeclared} bands: {dropped.detail}"
            self._report(text)
            (after if droppedAfter else before)["dropped"] = text
        self._tellNotReceived(*before.values())
        if update.completed is not None:
            self._offer(update.completed)
        self._tellNotReceived(*after.values())

    @staticmethod
    def _completionIndex(update, droppedAfter: bool) -> int:
        """Which message of the poll completed its cube.

        Its band N is not enough to know it: a later cube has one too. But every
        accepted band is of one cube, so those after it are taken off the end:
        the cube being received, then the dropped ones, newest first, until what
        is left ends as a whole cube does. If a drop came after it and more than
        one place is possible, the first is taken: a reason too many, never one lost.
        """
        accepted = [index for index, message in enumerate(update.messages)
                    if message.bandNumber is not None]
        numbers = [update.messages[index].bandNumber for index in accepted]
        progress = update.progress
        if not progress.complete and not progress.incompleteDetail:
            del numbers[len(numbers) - progress.bandsReceived:]
        whole = list(range(1, update.completed.bands + 1))
        places = []
        # A displaced cube was whole, and always before the completed one.
        dropped = [cube.received for cube in update.dropped
                   if cube.detail != receivedCube.CubeAssembler.DISPLACED_DETAIL]
        while numbers:
            # The first bands may have come in an earlier poll.
            if numbers[-len(whole):] == whole[-len(numbers):]:
                places.append(accepted[len(numbers) - 1])
            if not dropped or tuple(numbers[-len(dropped[-1]):]) != dropped[-1]:
                break
            del numbers[-len(dropped.pop()):]
        return places[-1 if droppedAfter else 0]

    def _tellNotReceived(self, *reasons: str) -> None:
        """Cubes newer than the image a window shows were lost, for these reasons, if any.

        One line each: a reason can hold text of the sender's.
        """
        if reasons:
            self._onEvent(WorkerEvent(EVENT_NOT_RECEIVED, reason="\n".join(
                " ".join(reason.split()) for reason in reasons)))

    def _refuseCube(self, reason: str) -> None:
        self._report(reason)
        self._tellNotReceived(reason)

    def _offer(self, cube) -> None:
        captureId, workId = cube.captureId, cube.workId
        if not (receivedCube.isContractId(captureId) and receivedCube.isContractId(workId)):
            self._refuseCube(f"A cube came without the distributor's capture and work IDs "
                             f"({captureId}, {workId}); it is not run (contract section 3).")
            return
        work = Work(cube, captureId, workId, cube.dataOrigin or protocol.RECEIVED_ORIGIN,
                    cube.simulationDetail, cube.calibrationDetail)
        with self._condition:
            seenCapture = self._seenWork.get(workId)
            if seenCapture is not None and seenCapture != captureId:
                self._refuseCube(f"A cube of capture {captureId} came with work ID {workId}, "
                                 f"which is of capture {seenCapture}; it is not run (contract "
                                 "section 9).")
                return
            if seenCapture is not None:
                self._report(f"Work {workId} on capture {captureId} was offered again; it is "
                             "not run again.")
                self._onEvent(WorkerEvent(EVENT_OFFERED_AGAIN, captureId, workId))
                return
            self._seenWork[workId] = captureId
            displaced, self._waiting = self._waiting, work
            # Under the condition, so that it is told before its run can start.
            self._onEvent(WorkerEvent(EVENT_RECEIVED, captureId, workId))
            self._condition.notify_all()
        self._report(f"Cube received: capture {captureId}, work {workId}, {cube.bands} bands of "
                     f"{cube.samples} x {cube.lines} {cube.dtype.name}.")
        if displaced is not None:
            text = (f"Capture {displaced.captureId} (work {displaced.workId}) was not run: a "
                    "newer cube replaced it before it ran.")
            self._report(text)
            self._send(self._status(protocol.STATE_SKIPPED, text, displaced, Reason=text))

    # --- Running the algorithm -------------------------------------------

    def _work(self) -> None:
        while True:
            with self._condition:
                while self._waiting is None and not self._stopRequested.is_set():
                    self._condition.wait(0.25)
                if self._stopRequested.is_set():
                    return
                work, self._waiting = self._waiting, None
                self._current = work
            try:
                self._runWork(work)
            except Exception as error:  # One cube fails; the process goes on.
                self._report(f"The run on capture {work.captureId} failed: {error!r}")
                self._fail(work, f"The {self.NAME} process failed on this cube: {error}")
            finally:
                with self._condition:
                    self._current = None
                    idle = self._waiting is None
                del work
            if self._stopRequested.is_set():
                return
            if idle:
                self._setState(self._waitingText())

    def _fail(self, work: Work, reason: str, **ids) -> None:
        text = f"{self.NAME} did not give {self.RESULT_NOUN} of capture {work.captureId}: {reason}"
        self._report(text)
        self._send(self._status(protocol.STATE_FAILED, text, work, Reason=reason, **ids),
                   outcome=True)
        self._onEvent(WorkerEvent(protocol.STATE_FAILED, work.captureId, work.workId,
                                  reason=reason))

    def _runWork(self, work: Work) -> None:
        cube, work.cube = work.cube, None
        try:
            try:
                wavelengths = workCube.wavelengthsForRun(cube.dtype, cube.bands, cube.wavelengths)
                source = ("assumed: " + workCube.ASSUMED_WAVELENGTHS_TEXT if wavelengths.assumed
                          else "as the sender declared them")
                calibrated = workCube.writeWorkCube(
                    self._workFolder, cube.values, wavelengths.values,
                    f"{workCube.WORK_CUBE_NAME}, capture {work.captureId} received from the "
                    f"distributor and written by the {self.NAME} process. Wavelengths {source}")
            except (workCube.CalibratedCubeError, OSError) as error:
                # A cube still raw says why, when calibration was asked for.
                raw = not numpy.issubdtype(cube.dtype, numpy.floating)
                self._fail(work, f"The cube was {work.calibration}." if raw and work.calibration
                           else str(error))
                return
            del cube
            self._runAlgorithm(work, calibrated)
        finally:
            if not self._leftBehind:
                workCube.removeWorkCube(self._workFolder)

    def _runAlgorithm(self, work: Work, calibrated) -> None:
        done = threading.Event()
        outcome = {}

        def finished(result) -> None:
            outcome["result"] = result
            done.set()

        try:
            run = self._newRun(calibrated, finished)
        except self.REFUSALS as error:
            self._fail(work, str(error))
            return
        runId = uuid.uuid4().hex
        if self._stopRequested.is_set():
            return
        # This thread alone starts and cancels the run: a stop asked for while
        # it starts is seen below, once there is a program to end.
        try:
            run.start()
        except self.REFUSALS as error:
            self._fail(work, str(error))
            return
        self._setState(f"Running {self.NAME} on capture {work.captureId}, run {runId}.",
                       protocol.STATE_RUNNING, work, RunId=runId)
        self._onEvent(WorkerEvent(protocol.STATE_RUNNING, work.captureId, work.workId))
        while not done.wait(0.1):
            if self._stopRequested.is_set():
                run.cancel()
                if run.lockKept:
                    self._leftBehind = True
                    self._report(f"{self.NAME} on capture {work.captureId} did not end when it "
                                 f"was stopped; {self._build.lockPath} stays.")
                return
        result = outcome["result"]
        seconds = f"{result.elapsedSec:.3f}"
        if not result.success:
            self._fail(work, result.message, RunId=runId, RunSeconds=seconds)
            return
        self._reportResult(work, result, runId)
        text = f"{self.NAME} finished on capture {work.captureId} in {result.elapsedSec:.1f} s."
        self._report(text)
        status = self._status(protocol.STATE_FINISHED, text, work, RunId=runId,
                              RunSeconds=seconds)
        outputs = self._outputs(result)
        images = [self._resultImage(work, pixels, fileName, runId, index, len(outputs))
                  for index, (fileName, pixels) in enumerate(outputs.items(), start=1)]
        self._send(status, *images, outcome=True)
        # For the window to show, both as one text.
        detail = "; ".join(text for text in (work.detail, work.calibration) if text) or None
        self._onEvent(WorkerEvent(protocol.STATE_FINISHED, work.captureId, work.workId,
                                  seconds=result.elapsedSec, origin=work.origin, detail=detail,
                                  outputs=outputs))


# ----------------------------------------------------------------------
# The command line
# ----------------------------------------------------------------------


class PrefixedLines:
    """A text stream that starts every line it writes with a process's label.

    A line that has it already, or one of `others`, is left as it is. Each thread's
    text is held until its line is whole, and the line is written in one step: `print`
    writes its parts one by one, and the lines of two threads would mix.
    """

    def __init__(self, stream, prefix: str, *others: str) -> None:
        self._stream = stream
        self._prefix = prefix
        self._labels = (prefix, *others)
        self._lock = threading.Lock()
        # Each thread's line that has not ended yet.
        self._begun = threading.local()

    def write(self, text: str) -> int:
        whole, newline, rest = (getattr(self._begun, "text", "") + text).rpartition("\n")
        self._begun.text = rest
        if newline:
            self._writeLines(whole + newline)
        return len(text)

    def flush(self) -> None:
        """Also write what this thread has begun, as a line: nothing is lost at the end."""
        rest, self._begun.text = getattr(self._begun, "text", ""), ""
        self._writeLines(rest + "\n" if rest else "")

    def _writeLines(self, text: str) -> None:
        lines = [line if not line.strip() or line.startswith(self._labels)
                 else f"{self._prefix} {line}" for line in text.splitlines(keepends=True)]
        with self._lock:
            self._stream.write("".join(lines))
            self._stream.flush()


def parseArguments(argv, defaults: WorkerSettings, name: str, program: str, buildHint: str,
                   workHint: str, module: str | None = None):
    """The worker's command line; `defaults` gives its ports, build and work root.

    `module` is the one started, if not the process's own.
    """
    label = name.lower()
    parser = argparse.ArgumentParser(
        prog=f"python -m stratum_processing.{module or label}",
        description=f"The {name} process: runs {program} on each cube from the distributor and "
                    "serves its results to Slicer.")
    parser.add_argument("--distributor-host", default=defaults.distributorHost,
                        help="host of the distributor (default: %(default)s)")
    parser.add_argument("--distributor-port", type=int, default=defaults.distributorPort,
                        help=f"the distributor's {name} port (default: %(default)s)")
    parser.add_argument("--listen-host", default=defaults.listenHost,
                        help="address the result port listens on (default: %(default)s)")
    parser.add_argument("--result-port", type=int, default=defaults.resultPort,
                        help=f"the port Slicer reads {name}'s status and results on "
                             "(default: %(default)s)")
    parser.add_argument("--build-root", type=Path, default=defaults.buildRoot,
                        help=f"the staged {name} build (default: {buildHint})")
    parser.add_argument("--work-root", type=Path, default=defaults.workRoot,
                        help=f"where each cube is written for {name} (default: {workHint})")
    parser.add_argument("--timeout", type=float, default=defaults.timeoutSec,
                        help="seconds a run may take before it is killed (default: %(default)g)")
    parser.add_argument("--duration", type=float, default=None,
                        help="stop after this many seconds (default: until Ctrl+C)")
    parser.add_argument("--stop-on-stdin-close", action="store_true",
                        help="also stop, as on Ctrl+C, when standard input closes: how "
                             "run-separated-session.ps1 stops it")
    parser.add_argument("--reclaim-build-lock", action="store_true",
                        help="run nothing: delete the build lock a killed run left, if neither "
                             f"its owner nor any {name} program of the build still runs")
    parser.add_argument("--lock-owner", type=int, action="append", default=None,
                        metavar="PID",
                        help="with --reclaim-build-lock: reclaim only a lock held by one of "
                             "these process IDs (repeat it)")
    return parser.parse_args(argv)


def _watchStdin(closed: threading.Event) -> None:
    """Set `closed` once standard input ends. Nothing read is used."""
    try:
        descriptor = sys.stdin.fileno() if sys.stdin is not None else None
        while descriptor is not None and os.read(descriptor, 4096):
            pass
    except (OSError, ValueError):
        pass
    closed.set()


class StopRequests:
    """What asks a worker to stop: Ctrl+C, standard input closing, or --duration ending.

    Made once the result port listens, as `InterruptFlag` asks, and used as a
    context manager, which gives the signal handlers back.
    """

    def __init__(self, arguments, name: str) -> None:
        self._stdinClosed = threading.Event()
        if arguments.stop_on_stdin_close:
            threading.Thread(target=_watchStdin, args=(self._stdinClosed,),
                             name=f"{name.lower()} stdin", daemon=True).start()
        self._deadline = (None if arguments.duration is None
                          else time.monotonic() + arguments.duration)
        self._interrupt = igtl_transport.InterruptFlag()

    def __enter__(self) -> StopRequests:
        return self

    def __exit__(self, *exception) -> None:
        self.restore()

    def restore(self) -> None:
        self._interrupt.restore()

    @property
    def requested(self) -> bool:
        return (self._interrupt.requested or self.stdinClosed
                or (self._deadline is not None and time.monotonic() >= self._deadline))

    @property
    def stdinClosed(self) -> bool:
        return self._stdinClosed.is_set()


def reclaimBuildLock(arguments, processClass, reclaim) -> int:
    """--reclaim-build-lock: `reclaim(build, owners)` is `SLIAFlowUc1Run.reclaimLock`."""
    done, why = reclaim(processClass.BUILD_TYPE(arguments.build_root), arguments.lock_owner)
    print(why)
    return 0 if done else 1


def printPrototypeNotice(processClass, report=print) -> None:
    report(f"Prototype software, not clinically validated. Its {processClass.RESULTS_NOUN} are "
           "not validated.")


def printReady(settings: WorkerSettings, readyText: str, report=print) -> None:
    report(f"Reading cubes from the distributor at {settings.distributorHost}:"
           f"{settings.distributorPort}; {readyText}; cubes written to "
           f"{Path(settings.workRoot) / workCube.WORK_CUBE_NAME}; a run is killed after "
           f"{settings.timeoutSec:g} s.")
    report(READY_LINE)


def printStopped(processClass, ended: bool, report=print) -> int:
    """The closing lines after `stop` gave `ended`, and the exit code."""
    peak = peakProcessMemory()
    if peak is not None:
        report(f"Peak memory: working set {peak[0] / 1024**2:.0f} MB, private "
               f"{peak[1] / 1024**2:.0f} MB.")
    if not ended:
        report(f"stopped, but {processClass.NAME} may still be running.")
        return 1
    report("stopped.")
    return 0


def runCommandLine(arguments, processClass, settings: WorkerSettings, reclaim, processType,
                   readyText: str) -> int:
    """Run a worker process without a window until it is asked to stop, then stop it.

    `window.runApp` takes the same arguments and shows a window meanwhile.
    """
    if arguments.reclaim_build_lock:
        return reclaimBuildLock(arguments, processClass, reclaim)
    printPrototypeNotice(processClass)
    process = processClass(settings, report=print, processType=processType)
    try:
        process.start()
    except START_REFUSALS as refusal:
        print(f"ERROR: {refusal}")
        return 1
    with StopRequests(arguments, processClass.NAME) as stopRequests:
        printReady(settings, readyText)
        while not stopRequests.requested:
            time.sleep(0.1)
    if stopRequests.stdinClosed:
        print(STDIN_STOP_LINE)
    return printStopped(processClass, process.stop())


def prefixOutput(prefix: str, *others: str) -> None:
    """Start every line printed from here on with `prefix`, unless it starts with one of `others`."""
    sys.stdout = PrefixedLines(sys.stdout, prefix, *others)
    sys.stderr = PrefixedLines(sys.stderr, prefix, *others)
