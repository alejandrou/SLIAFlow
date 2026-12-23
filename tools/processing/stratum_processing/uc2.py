"""The UC2 process: the blood-vessel enhancement outside Slicer (ADR-0008, SLIA-048).

It is a client of the distributor's UC2 port (18953), read with SLIAFlow's own
`HsCubeReader`, and the server of its own port (18956), which Slicer reads. For
each cube it receives it:

1. makes it runnable as SLIAFlow does (`SLIAFlowWorkCube`): a raw uint16 cube,
   or one whose wavelengths are not known, is refused with SLIAFlow's reason;
2. writes it to `build/uc2-process/received-from-app/` under the names UC2
   reads, never in `input/`;
3. runs `uc2_bvmap.exe` with SLIAFlow's own checks, lock and timeout
   (`SLIAFlowUc2Run.Uc2Run`), started with `subprocess` instead of Qt;
4. sends `finished` and the map, or `failed` and the reason, with the cube's
   capture ID, the work ID and its own run ID (contract sections 6 to 8);
5. deletes the cube it wrote.

The work folder has one owner: `start` takes an operating-system lock on
`.uc2-process.lock` in the work root before anything is written, and a second
UC2 process on the same work root is refused. Windows releases that lock when
the process ends, however it ends, so it is never left behind. A work root in
`input/` is refused.

The worker thread starts each run and is the only one that cancels it. `stop`
asks it to, and waits for the run's end: a map being read when it asks is read
and the build lock released first. If UC2's program cannot be confirmed to have
ended, or the worker has not ended, the build lock and the cube written stay
and `stop` returns False; the work root stays held until a later `stop` sees
the worker end.

One cube runs at a time and one waits; a newer cube takes the waiting place
(section 12). A work ID it has already taken is not run again (section 10).
Slicer, when it connects, gets the last result or failure again, then what UC2
is doing now.

Run it from tools/processing:

    ..\\..\\.venv\\Scripts\\python.exe -m stratum_processing.uc2

With `--reclaim-build-lock` it runs nothing: it deletes a build lock left by a
killed run, once `SLIAFlowUc2Run.reclaimLock` finds that nothing can still use
the build, and exits 0; otherwise it says why the lock stays and exits 1.
run-separated-session.ps1 runs it, with `--lock-owner` naming the processes
it started, after it has had to kill the UC2 process.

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

import cv2
import numpy

from . import protocol
from .child_process import PopenProcess
from .distributor import peakProcessMemory
from .links import DEFAULT_SEND_PROGRESS_TIMEOUT_SEC, ConsumerLink
from .shared import REPOSITORY_ROOT, igtl_transport, receivedCube, uc2Run, workCube

PREFIX = "[uc2]"
READY_LINE = "ready. Press Ctrl+C to stop."
POLL_SEC = 0.01
CONSUMER = "Slicer"
WORK_LOCK_NAME = ".uc2-process.lock"
INPUT_FOLDER = REPOSITORY_ROOT / "input"
# How long `stop` waits for the worker to end its run: the longer of the
# kill's own wait (child_process.KILL_WAIT_SEC) and that for a map being read
# (SLIAFlowUc2Run.FINISH_WAIT_SEC), and some margin.
STOP_WAIT_SEC = 15.0
STDIN_STOP_LINE = "Standard input closed: stopping."


class WorkRootRefusedError(RuntimeError):
    """The work root is in input/, or another UC2 process owns it."""


def workRootRefusal(workRoot) -> str | None:
    """Why the UC2 process may not write its cubes under `workRoot`, or None."""
    inputFolder = INPUT_FOLDER.resolve()
    root = Path(workRoot).resolve()
    for path in (root, (root / workCube.WORK_CUBE_NAME).resolve()):
        if path == inputFolder or inputFolder in path.parents:
            return (f"The work root {Path(workRoot)} is in {inputFolder}; the UC2 process never "
                    "writes in input/. Give a folder under build/.")
    return None


class WorkRootLock:
    """The work root's one owner: an operating-system lock that ends with its process."""

    def __init__(self, root) -> None:
        self.path = Path(root) / WORK_LOCK_NAME
        self._file = None

    @property
    def held(self) -> bool:
        return self._file is not None

    def acquire(self) -> None:
        """Hold the work root, or raise WorkRootRefusedError. Nothing else is written."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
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
                f"Another UC2 process uses the work root {self.path.parent}; stop it, or give "
                "this one another --work-root.") from error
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


def decodePngWithOpenCv(data: bytes, fileName: str) -> numpy.ndarray:
    """Decode PNG bytes as `SLIAFlowUc2Run.decodeBvMap` wants: top row first, RGB, uint8."""
    buffer = numpy.frombuffer(bytes(data), dtype=numpy.uint8)
    image = cv2.imdecode(buffer, cv2.IMREAD_UNCHANGED) if buffer.size else None
    if image is None:
        raise uc2Run.Uc2RunError(f"{fileName} is not a PNG.")
    if image.dtype != numpy.uint8:
        raise uc2Run.Uc2RunError(f"{fileName} is not an 8-bit picture.")
    # OpenCV gives BGR or BGRA.
    if image.ndim == 3 and image.shape[2] in (3, 4):
        image = image[..., [2, 1, 0, 3][:image.shape[2]]]
    return numpy.ascontiguousarray(image)


@dataclass
class Uc2Settings:
    distributorHost: str = protocol.DEFAULT_HOST
    distributorPort: int = protocol.UC2_PORT
    listenHost: str = protocol.DEFAULT_HOST
    resultPort: int = protocol.UC2_RESULT_PORT
    buildRoot: Path = field(
        default_factory=lambda: REPOSITORY_ROOT / uc2Run.BUILD_ROOT_RELATIVE_PATH)
    # Where each received cube is written for UC2, and deleted after its run.
    workRoot: Path = field(default_factory=lambda: REPOSITORY_ROOT / "build" / "uc2-process")
    timeoutSec: float = uc2Run.RUN_TIMEOUT_SEC
    idleSec: float = receivedCube.CUBE_IDLE_SEC
    sendProgressTimeoutSec: float = DEFAULT_SEND_PROGRESS_TIMEOUT_SEC


@dataclass(eq=False)
class _Work:
    """One cube offered for one work ID."""

    cube: object = field(repr=False)
    captureId: str
    workId: str
    # The provenance the sender declared, passed on unchanged (section 14).
    origin: str = protocol.RECEIVED_ORIGIN
    detail: str | None = None


class Uc2Process:
    """Runs UC2 on each cube from the distributor and serves the results, on threads of its own."""

    def __init__(self, settings: Uc2Settings | None = None, report=print,
                 processType=PopenProcess, decodePng=decodePngWithOpenCv) -> None:
        self.settings = settings or Uc2Settings()
        self._report = report
        self._processType = functools.partial(processType, report=report)
        self._decodePng = decodePng
        self._build = uc2Run.Uc2Build(self.settings.buildRoot)
        self._workFolder = Path(self.settings.workRoot) / workCube.WORK_CUBE_NAME
        self._workLock = WorkRootLock(self.settings.workRoot)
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
        self._waiting: _Work | None = None
        self._current: _Work | None = None
        self._seenWork: set = set()
        # Set when a run's program could not be confirmed to have ended: its
        # cube and the build lock stay.
        self._leftBehind = False
        # What Slicer is sent when it connects: the last outcome, then the state now.
        self._sendLock = threading.Lock()
        self._lastOutcome: list = []
        self._state: bytes | None = None
        self._distributorState = receivedCube.STATE_OFF
        self._stopRequested = threading.Event()
        self._threads: list = []

    @property
    def resultPort(self) -> int:
        return self._link.port

    # --- Lifecycle -------------------------------------------------------

    def start(self) -> None:
        """Hold the work root, serve the result port, then connect to the distributor.

        Raises WorkRootRefusedError or PortRefusedError, and then holds nothing.
        """
        refusal = workRootRefusal(self.settings.workRoot)
        if refusal is not None:
            raise WorkRootRefusedError(refusal)
        self._workLock.acquire()
        try:
            self._link.start()
        except BaseException:
            self._workLock.release()
            raise
        self._report(f"Serving Slicer on {self._link.host}:{self._link.port}.")
        self._setState(self._waitingText())
        self._reader.start()
        for target, name in ((self._poll, "uc2 reader"), (self._work, "uc2 worker")):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> bool:
        """Have the worker kill a run in progress, then stop. False if a run may go on.

        Only the worker starts and cancels a run, so a run it is starting is
        cancelled too. The cube written is deleted and the work root released
        only once UC2's program is known to have ended and the threads have:
        a thread still alive is kept, and joined again by the next `stop`.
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
            self._report(f"UC2 may still be running ({', '.join(stuck) or 'not ended'}): the cube "
                         f"in {self._workFolder} and {self._build.lockPath} stay. Once this "
                         "process has ended, --reclaim-build-lock deletes the lock if no UC2 "
                         "runs.")
            return False
        if self._workLock.held:
            # Only the work root's owner deletes what is in it.
            workCube.removeWorkCube(self._workFolder)
            self._workLock.release()
        return True

    # --- What Slicer is sent ---------------------------------------------

    @staticmethod
    def _noBands(delivery, bandIndex):
        raise RuntimeError("The UC2 process sends no cube.")

    def _status(self, state: str, text: str, work: _Work | None = None, **ids) -> bytes:
        if work is not None:
            ids.update(CaptureId=work.captureId, WorkId=work.workId)
        reason = ids.pop("Reason", None)
        metadata = protocol.statusMetadata(state, reason, **ids)
        return igtl_transport.buildStringMessage(text, protocol.UC2_STATUS_DEVICE_NAME,
                                                 metadata).pack()

    def _send(self, *messages: bytes, outcome: bool = False) -> None:
        with self._sendLock:
            if outcome:
                self._lastOutcome = list(messages)
            for message in messages:
                self._link.sendControl(message)

    def _setState(self, text: str, state: str = protocol.STATE_WAITING,
                  work: _Work | None = None, **ids) -> None:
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
        address = f"{self.settings.distributorHost}:{self.settings.distributorPort}"
        if self._distributorState == receivedCube.STATE_CONNECTED:
            return f"Waiting for a cube from the distributor at {address}."
        return f"Nothing answers at {address}, the distributor's UC2 port; trying again."

    # --- Reading the distributor -----------------------------------------

    def _poll(self) -> None:
        while not self._stopRequested.wait(POLL_SEC):
            update = self._reader.poll()
            if update.state != self._distributorState:
                self._distributorState = update.state
                with self._condition:
                    idle = self._current is None and self._waiting is None
                if idle:
                    self._setState(self._waitingText())
                else:
                    self._report(self._waitingText())
            for message in update.messages:
                if message.refusal is not None:
                    self._report(f"Refused from the distributor: {message.refusal}.")
            for dropped in update.dropped:
                self._report(f"Dropped a cube of {dropped.bandsDeclared} bands: {dropped.detail}")
            if update.completed is not None:
                self._offer(update.completed)
            del update

    def _offer(self, cube) -> None:
        captureId, workId = cube.captureId, cube.workId
        if not (receivedCube.isContractId(captureId) and receivedCube.isContractId(workId)):
            self._report(f"A cube came without the distributor's capture and work IDs "
                         f"({captureId}, {workId}); it is not run (contract section 3).")
            return
        work = _Work(cube, captureId, workId, cube.dataOrigin or protocol.RECEIVED_ORIGIN,
                     cube.simulationDetail)
        with self._condition:
            if workId in self._seenWork:
                self._report(f"Work {workId} on capture {captureId} was offered again; it is "
                             "not run again.")
                return
            self._seenWork.add(workId)
            displaced, self._waiting = self._waiting, work
            self._condition.notify_all()
        self._report(f"Cube received: capture {captureId}, work {workId}, {cube.bands} bands of "
                     f"{cube.samples} x {cube.lines} {cube.dtype.name}.")
        if displaced is not None:
            text = (f"Capture {displaced.captureId} (work {displaced.workId}) was not run: a "
                    "newer cube replaced it before it ran.")
            self._report(text)
            self._send(self._status(protocol.STATE_SKIPPED, text, displaced, Reason=text))

    # --- Running UC2 -----------------------------------------------------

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
                self._fail(work, f"The UC2 process failed on this cube: {error}")
            finally:
                with self._condition:
                    self._current = None
                    idle = self._waiting is None
                del work
            if self._stopRequested.is_set():
                return
            if idle:
                self._setState(self._waitingText())

    def _fail(self, work: _Work, reason: str, **ids) -> None:
        text = f"UC2 did not give a map of capture {work.captureId}: {reason}"
        self._report(text)
        self._send(self._status(protocol.STATE_FAILED, text, work, Reason=reason, **ids),
                   outcome=True)

    def _runWork(self, work: _Work) -> None:
        cube, work.cube = work.cube, None
        try:
            try:
                wavelengths = workCube.wavelengthsForRun(cube.dtype, cube.bands, cube.wavelengths)
                source = ("assumed: " + workCube.ASSUMED_WAVELENGTHS_TEXT if wavelengths.assumed
                          else "as the sender declared them")
                calibrated = workCube.writeWorkCube(
                    self._workFolder, cube.values, wavelengths.values,
                    f"{workCube.WORK_CUBE_NAME}, capture {work.captureId} received from the "
                    f"distributor and written by the UC2 process. Wavelengths {source}")
            except (workCube.CalibratedCubeError, OSError) as error:
                self._fail(work, str(error))
                return
            del cube
            self._runUc2(work, calibrated)
        finally:
            if not self._leftBehind:
                workCube.removeWorkCube(self._workFolder)

    def _runUc2(self, work: _Work, calibrated) -> None:
        done = threading.Event()
        outcome = {}

        def finished(result) -> None:
            outcome["result"] = result
            done.set()

        run = uc2Run.Uc2Run(self._build, calibrated, finished, timeoutSec=self.settings.timeoutSec,
                            processType=self._processType, decodePng=self._decodePng)
        runId = uuid.uuid4().hex
        if self._stopRequested.is_set():
            return
        # This thread alone starts and cancels the run: a stop asked for while
        # it starts is seen below, once there is a program to end.
        try:
            run.start()
        except uc2Run.Uc2RunError as error:
            self._fail(work, str(error))
            return
        self._setState(f"Running UC2 on capture {work.captureId}, run {runId}.",
                       protocol.STATE_RUNNING, work, RunId=runId)
        while not done.wait(0.1):
            if self._stopRequested.is_set():
                run.cancel()
                if run.lockKept:
                    self._leftBehind = True
                    self._report(f"UC2 on capture {work.captureId} did not end when it was "
                                 f"stopped; {self._build.lockPath} stays.")
                return
        result = outcome["result"]
        seconds = f"{result.elapsedSec:.3f}"
        if not result.success:
            self._fail(work, result.message, RunId=runId, RunSeconds=seconds)
            return
        mapPath = self._build.outputPath(calibrated)
        # The hash of the bytes the map was decoded from, under the build lock.
        self._report(f"Map {mapPath.name} of capture {work.captureId}, run {runId}: "
                     f"SHA-256 {result.outputSha256}.")
        text = f"UC2 finished on capture {work.captureId} in {result.elapsedSec:.1f} s."
        self._report(text)
        status = self._status(protocol.STATE_FINISHED, text, work, RunId=runId,
                              RunSeconds=seconds)
        self._send(status, self._mapMessage(work, result.image, mapPath.name, runId),
                   outcome=True)

    @staticmethod
    def _mapMessage(work: _Work, image, fileName: str, runId: str) -> bytes:
        """Section 6: the map, pixels as decoded, with the cube's IDs and provenance."""
        metadata = {
            protocol.CONTRACT_VERSION_KEY: protocol.CONTRACT_VERSION,
            protocol.CAPTURE_ID_KEY: work.captureId,
            protocol.DATA_ORIGIN_KEY: work.origin,
            protocol.WORK_ID_KEY: work.workId,
            protocol.RUN_ID_KEY: runId,
            protocol.OUTPUT_FILE_KEY: fileName,
            protocol.OUTPUT_INDEX_KEY: "1",
            protocol.OUTPUT_COUNT_KEY: "1",
        }
        if work.detail is not None:
            metadata[protocol.SIMULATION_DETAIL_KEY] = work.detail
        pixels = numpy.ascontiguousarray(image, dtype=numpy.uint8)[numpy.newaxis, ...]
        return igtl_transport.buildImageMessage(pixels, protocol.UC2_RESULT_DEVICE_NAME,
                                                metadata).pack()


# ----------------------------------------------------------------------
# The command line
# ----------------------------------------------------------------------


class _PrefixedLines:
    """A text stream that starts every line it writes with the UC2 process's label."""

    def __init__(self, stream) -> None:
        self._stream = stream
        self._atLineStart = True
        self._lock = threading.Lock()

    def write(self, text: str) -> int:
        with self._lock:
            for piece in text.splitlines(keepends=True):
                if self._atLineStart and piece.strip() and not piece.startswith(PREFIX):
                    self._stream.write(f"{PREFIX} ")
                self._stream.write(piece)
                self._atLineStart = piece.endswith("\n")
            self._stream.flush()
        return len(text)

    def flush(self) -> None:
        self._stream.flush()


def _parseArguments(argv):
    defaults = Uc2Settings()
    parser = argparse.ArgumentParser(
        prog="python -m stratum_processing.uc2",
        description="The UC2 process: runs UC2's blood-vessel enhancement on each cube from the "
                    "distributor and serves the maps to Slicer.")
    parser.add_argument("--distributor-host", default=defaults.distributorHost,
                        help="host of the distributor (default: %(default)s)")
    parser.add_argument("--distributor-port", type=int, default=defaults.distributorPort,
                        help="the distributor's UC2 port (default: %(default)s)")
    parser.add_argument("--listen-host", default=defaults.listenHost,
                        help="address the result port listens on (default: %(default)s)")
    parser.add_argument("--result-port", type=int, default=defaults.resultPort,
                        help="the port Slicer reads UC2's status and maps on "
                             "(default: %(default)s)")
    parser.add_argument("--build-root", type=Path, default=defaults.buildRoot,
                        help="the staged UC2 build (default: build\\uc2)")
    parser.add_argument("--work-root", type=Path, default=defaults.workRoot,
                        help="where each cube is written for UC2 (default: build\\uc2-process)")
    parser.add_argument("--timeout", type=float, default=defaults.timeoutSec,
                        help="seconds a run may take before it is killed (default: %(default)g)")
    parser.add_argument("--duration", type=float, default=None,
                        help="stop after this many seconds (default: until Ctrl+C)")
    parser.add_argument("--stop-on-stdin-close", action="store_true",
                        help="also stop, as on Ctrl+C, when standard input closes: how "
                             "run-separated-session.ps1 stops it")
    parser.add_argument("--reclaim-build-lock", action="store_true",
                        help="run nothing: delete the build lock a killed run left, if neither "
                             "its owner nor any UC2 program of the build still runs")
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


def main(argv=None, processType=PopenProcess) -> int:
    sys.stdout = _PrefixedLines(sys.stdout)
    sys.stderr = _PrefixedLines(sys.stderr)
    arguments = _parseArguments(argv)
    if arguments.reclaim_build_lock:
        done, why = uc2Run.reclaimLock(uc2Run.Uc2Build(arguments.build_root),
                                       arguments.lock_owner)
        print(why)
        return 0 if done else 1
    settings = Uc2Settings(
        distributorHost=arguments.distributor_host, distributorPort=arguments.distributor_port,
        listenHost=arguments.listen_host, resultPort=arguments.result_port,
        buildRoot=arguments.build_root, workRoot=arguments.work_root,
        timeoutSec=arguments.timeout)
    print("Prototype software, not clinically validated. Its maps are not validated.")
    process = Uc2Process(settings, report=print, processType=processType)
    try:
        process.start()
    except (igtl_transport.PortRefusedError, WorkRootRefusedError) as refusal:
        print(f"ERROR: {refusal}")
        return 1
    stdinClosed = threading.Event()
    if arguments.stop_on_stdin_close:
        threading.Thread(target=_watchStdin, args=(stdinClosed,), name="uc2 stdin",
                         daemon=True).start()
    print(f"Reading cubes from the distributor at {settings.distributorHost}:"
          f"{settings.distributorPort}; UC2 build {settings.buildRoot}; cubes written to "
          f"{Path(settings.workRoot) / workCube.WORK_CUBE_NAME}; a run is killed after "
          f"{settings.timeoutSec:g} s.")
    print(READY_LINE)
    with igtl_transport.InterruptFlag() as interrupt:
        deadline = None if arguments.duration is None else time.monotonic() + arguments.duration
        while (not interrupt.requested and not stdinClosed.is_set()
               and (deadline is None or time.monotonic() < deadline)):
            time.sleep(0.1)
    if stdinClosed.is_set():
        print(STDIN_STOP_LINE)
    ended = process.stop()
    peak = peakProcessMemory()
    if peak is not None:
        print(f"Peak memory: working set {peak[0] / 1024**2:.0f} MB, private "
              f"{peak[1] / 1024**2:.0f} MB.")
    if not ended:
        print("stopped, but UC2 may still be running.")
        return 1
    print("stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
