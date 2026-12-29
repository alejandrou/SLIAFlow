"""The UC2 process, end to end on 127.0.0.1 (SLIA-048 acceptance criteria).

A raw test sender stands for the distributor's UC2 port and sends cubes with
the metadata of the contract's section 3. The process runs `fake_uc2.py` in
place of `uc2_bvmap.exe`, with the real checks, lock and output rules of
`SLIAFlowUc2Run`. The fake's map is bands 4, 16 and 50 times 8, so a test
predicts it from the cube it sent. A test client reads the result port with
the suite's own parser.

Expected keys, device names and states are the contract's
(docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md sections 2, 6, 7, 8 and 10),
written here, not imported from the process. Every cube is a placeholder test
fixture standing for no imagery.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy

from stratum_processing import child_process, protocol, uc2, worker
from stratum_processing.shared import workCube

from . import support

ID = re.compile(r"^[0-9a-f]{32}$")
FAKE_UC2 = Path(__file__).resolve().parent / "fake_uc2.py"
# Contract section 1 and 8: what UC2 sends on its port.
STATUS_DEVICE = "UC2Status"
RESULT_DEVICE = "UC2Result"
STATE = "SLIAFlow.State"
CAPTURE_ID = "SLIAFlow.CaptureId"
WORK_ID = "SLIAFlow.WorkId"
RUN_ID = "SLIAFlow.RunId"
RUN_SECONDS = "SLIAFlow.RunSeconds"
REASON = "SLIAFlow.Reason"
# The file UC2 writes for the folder the process gives it (png_writer.c; the
# folder is the received cube's name in SLIAFlow).
MAP_FILE = "received-from-app-BVMap.png"
# 109 bands without wavelengths take the LCTF grid (contract section 3), on
# which UC2's bands 4, 16 and 50 are 480, 540 and 710 nm.
BANDS = 109


class FakeUc2Process(child_process.PopenProcess):
    """Runs fake_uc2.py with this Python in place of the program it is given."""

    environment: dict = {}
    # The process ID of each program started, in order.
    pids: list = []

    def start(self, program, arguments, workingDirectory, environment=None) -> None:
        super().start(sys.executable, [str(FAKE_UC2), *arguments], workingDirectory,
                      dict(self.environment))
        if self._popen is not None:
            type(self).pids.append(self._popen.pid)


def cubeValues(seed: int, *, dtype=numpy.float32, lines: int = 3, samples: int = 4):
    """A placeholder cube whose bands times 8 are whole numbers below 256."""
    values = (numpy.arange(BANDS * lines * samples) + seed) % 31
    return (values.reshape(BANDS, lines, samples) / 8.0).astype(dtype)


def expectedMap(values) -> numpy.ndarray:
    return numpy.stack([numpy.round(values[band] * 8.0) for band in (4, 16, 50)],
                       axis=-1).astype(numpy.uint8)


class Uc2TestCase(unittest.TestCase):

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.buildRoot = self.root / "build" / "uc2"
        source = self.buildRoot / "source"
        source.mkdir(parents=True)
        # Uc2Build's checks: the program and its runtime are there.
        (source / "uc2_bvmap.exe").write_bytes(b"")
        (source / "msys-2.0.dll").write_bytes(b"")
        self.workRoot = self.root / "build" / "uc2-process"
        self.log = self.root / "fake-uc2.log"
        FakeUc2Process.environment = {"FAKE_UC2_LOG": str(self.log)}
        FakeUc2Process.pids = []
        self.sender = support.RawSender()
        self.addCleanup(self.sender.close)

    def newUc2(self, **settings) -> uc2.Uc2Process:
        self.report = []
        options = dict(distributorPort=self.sender.port, resultPort=0,
                       buildRoot=self.buildRoot, workRoot=self.workRoot)
        options.update(settings)
        return uc2.Uc2Process(uc2.Uc2Settings(**options), report=self.report.append,
                              processType=FakeUc2Process)

    def startUc2(self, **settings) -> uc2.Uc2Process:
        process = self.newUc2(**settings)
        process.start()
        self.addCleanup(process.stop)
        return process

    def connect(self, process) -> support.Consumer:
        client = support.Consumer(process.resultPort)
        self.addCleanup(client.close)
        return client

    def sendCube(self, values, captureId=None, workId=None, origin="simulated",
                 calibrationDetail=None):
        captureId = captureId or uuid.uuid4().hex
        workId = workId or captureId
        cube = SimpleNamespace(dataOrigin=origin, wavelengths=(),
                               simulationDetail="placeholder test fixture", senderCaptureId=None,
                               calibrationDetail=calibrationDetail)
        self.sender.send(*(support.packedBand(values, band + 1, metadata=protocol.bandMetadata(
            cube, captureId, band, workId)) for band in range(values.shape[0])))
        return captureId, workId

    def runs(self) -> list:
        """(process ID, folder) of each fake UC2 run, in order."""
        if not self.log.exists():
            return []
        return [line.split(" ", 1) for line in self.log.read_text().splitlines()]

    @staticmethod
    def statuses(client, state=None) -> list:
        return [message for message in client.strings(STATUS_DEVICE)
                if state is None or message.metadata.get(STATE) == state]

    @staticmethod
    def maps(client) -> list:
        return [message for message in client.snapshot()
                if message.messageType == "IMAGE" and message.deviceName == RESULT_DEVICE]

    def waitUntil(self, predicate, description: str, timeoutSec: float = support.WAIT_SEC):
        deadline = time.monotonic() + timeoutSec
        while not predicate():
            self.assertLess(time.monotonic(), deadline,
                            f"Timed out waiting for {description}; report: {self.report}")
            time.sleep(0.02)


class OneCubeTest(Uc2TestCase):

    def test_decoderIsStillTheFourthArgument(self) -> None:
        self.report, decoded, events = [], [], []

        def decoder(data, fileName):
            decoded.append(fileName)
            return uc2.decodePngWithOpenCv(data, fileName)

        process = uc2.Uc2Process(
            uc2.Uc2Settings(distributorPort=self.sender.port, resultPort=0,
                            buildRoot=self.buildRoot, workRoot=self.workRoot),
            self.report.append, FakeUc2Process, decoder, onEvent=events.append)
        self.addCleanup(process.stop)
        process.start()
        values = cubeValues(2)
        self.sendCube(values)
        self.waitUntil(lambda: any(event.kind == "finished" for event in events), "the map")
        self.assertEqual(decoded, [MAP_FILE])
        numpy.testing.assert_array_equal(events[-1].outputs[MAP_FILE], expectedMap(values))

    def test_oneCubeGivesOneRunAndOneMap(self) -> None:
        process = self.startUc2()
        client = self.connect(process)
        values = cubeValues(1)
        captureId, workId = self.sendCube(values)
        client.waitFor(lambda c: self.maps(c), "the map")
        time.sleep(0.5)
        self.assertEqual(len(self.runs()), 1)
        (running,) = self.statuses(client, "running")
        (finished,) = self.statuses(client, "finished")
        (image,) = self.maps(client)
        runId = running.metadata[RUN_ID]
        self.assertRegex(runId, ID)
        for message in (running, finished, image):
            self.assertEqual(message.metadata[CAPTURE_ID], captureId)
            self.assertEqual(message.metadata[WORK_ID], workId)
            self.assertEqual(message.metadata[RUN_ID], runId)
            self.assertEqual(message.metadata["SLIAFlow.ContractVersion"].split(".")[0], "1")
        seconds = float(finished.metadata[RUN_SECONDS])
        self.assertTrue(math.isfinite(seconds) and seconds >= 0)
        # Section 6: the result image after `finished`, RGB uint8, top row first.
        messages = client.snapshot()
        self.assertLess(messages.index(finished), messages.index(image))
        self.assertEqual(image.metadata["SLIAFlow.OutputFile"], MAP_FILE)
        self.assertEqual(image.metadata["SLIAFlow.OutputIndex"], "1")
        self.assertEqual(image.metadata["SLIAFlow.OutputCount"], "1")
        self.assertEqual(image.metadata["SLIAFlow.DataOrigin"], "simulated")
        self.assertEqual(image.metadata["SLIAFlow.SimulationDetail"], "placeholder test fixture")
        self.assertEqual(image.size, (4, 3, 1))
        numpy.testing.assert_array_equal(image.pixels, expectedMap(values))

    def test_theMapSaysHowItsCubeWasCalibrated(self) -> None:
        """SLIA-051 criterion 4: the distributor's calibration detail, unchanged, on the result."""
        detail = "calibrated by the distributor, provisional: placeholder \u00e1"
        client = self.connect(self.startUc2())
        self.sendCube(cubeValues(1), calibrationDetail=detail)
        client.waitFor(lambda c: self.maps(c), "the map")
        (image,) = self.maps(client)
        self.assertEqual(image.metadata["SLIAFlow.CalibrationDetail"], detail)
        self.assertEqual(image.metadata["SLIAFlow.SimulationDetail"], "placeholder test fixture")

    def test_slicerReconnectingReplaysWithoutRunning(self) -> None:
        process = self.startUc2()
        first = self.connect(process)
        self.sendCube(cubeValues(2))
        first.waitFor(lambda c: self.maps(c), "the map")
        first.close()
        second = self.connect(process)
        second.waitFor(lambda c: self.maps(c), "the map sent again")
        (finished,) = self.statuses(second, "finished")
        self.assertEqual(finished.metadata[RUN_ID], self.maps(first)[0].metadata[RUN_ID])
        self.assertEqual(self.maps(second)[0].metadata[RUN_ID], finished.metadata[RUN_ID])
        self.assertEqual(self.statuses(second, "running"), [])
        self.assertEqual(len(self.runs()), 1)

    def test_lateSlicerGetsTheLastOutcome(self) -> None:
        process = self.startUc2()
        values = cubeValues(3)
        captureId, _workId = self.sendCube(values)
        self.waitUntil(lambda: any("finished" in line for line in self.report), "the run")
        client = self.connect(process)
        client.waitFor(lambda c: self.maps(c), "the last map")
        (image,) = self.maps(client)
        self.assertEqual(image.metadata[CAPTURE_ID], captureId)
        numpy.testing.assert_array_equal(image.pixels, expectedMap(values))
        # Then what UC2 does now: it waits.
        client.waitFor(lambda c: self.statuses(c, "waiting"), "the state after the replay")
        messages = client.snapshot()
        self.assertLess(messages.index(image), messages.index(self.statuses(client, "waiting")[-1]))

    def test_workCubeIsDeletedAndNothingIsWrittenInInput(self) -> None:
        process = self.startUc2()
        client = self.connect(process)
        self.sendCube(cubeValues(4))
        client.waitFor(lambda c: self.maps(c), "the map")
        ((_pid, folder),) = self.runs()
        self.assertEqual(Path(folder), (self.workRoot / "received-from-app").resolve())
        self.waitUntil(lambda: not any((self.workRoot / "received-from-app").glob("*")),
                       "the working cube to be deleted")
        # The defaults are under build/, never under input/.
        defaults = uc2.Uc2Settings()
        for path in (defaults.workRoot, defaults.buildRoot):
            relative = Path(path).resolve().relative_to(support.REPOSITORY_ROOT)
            self.assertEqual(relative.parts[0], "build")
        self.assertFalse((self.buildRoot / ".uc2-runner.lock").exists())


class WorkTest(Uc2TestCase):

    def test_sameWorkIdIsNotRunAgain(self) -> None:
        process = self.startUc2()
        client = self.connect(process)
        values = cubeValues(5)
        captureId, workId = self.sendCube(values)
        client.waitFor(lambda c: self.maps(c), "the map")
        # The distributor offers the newest work again to a worker that connects again.
        self.sender.disconnect()
        self.sendCube(values, captureId, workId)
        self.waitUntil(lambda: any(workId in line and "not run again" in line
                                   for line in self.report), "the replay to be noticed")
        time.sleep(0.5)
        self.assertEqual(len(self.runs()), 1)
        self.assertEqual(len(self.maps(client)), 1)

    def test_requestWorkIdGivesANewRun(self) -> None:
        process = self.startUc2()
        client = self.connect(process)
        values = cubeValues(6)
        captureId, workId = self.sendCube(values)
        client.waitFor(lambda c: self.maps(c), "the first map")
        requestId = uuid.uuid4().hex
        self.sendCube(values, captureId, requestId)
        client.waitFor(lambda c: len(self.maps(c)) == 2, "the second map")
        first, second = self.maps(client)
        self.assertEqual(second.metadata[CAPTURE_ID], captureId)
        self.assertEqual(second.metadata[WORK_ID], requestId)
        self.assertNotEqual(second.metadata[RUN_ID], first.metadata[RUN_ID])
        self.assertEqual(len(self.runs()), 2)

    def test_twoCapturesGiveTwoMaps(self) -> None:
        process = self.startUc2()
        client = self.connect(process)
        first, second = cubeValues(7, lines=3, samples=4), cubeValues(8, lines=5, samples=2)
        firstId, _ = self.sendCube(first)
        client.waitFor(lambda c: self.maps(c), "the first map")
        secondId, _ = self.sendCube(second)
        client.waitFor(lambda c: len(self.maps(c)) == 2, "the second map")
        maps = self.maps(client)
        self.assertEqual([image.metadata[CAPTURE_ID] for image in maps], [firstId, secondId])
        numpy.testing.assert_array_equal(maps[0].pixels, expectedMap(first))
        numpy.testing.assert_array_equal(maps[1].pixels, expectedMap(second))

    def test_aCubeLeftRawSaysWhyItWasNotCalibrated(self) -> None:
        client = self.connect(self.startUc2())
        detail = "not calibrated by the distributor: it is not a recorded capture"
        self.sendCube(cubeValues(9, dtype=numpy.uint16), calibrationDetail=detail)
        client.waitFor(lambda c: self.statuses(c, "failed"), "the refusal")
        self.assertEqual(self.statuses(client, "failed")[0].metadata[REASON],
                         f"The cube was {detail}.")

    def test_rawCubeIsRefusedAndTheNextRuns(self) -> None:
        process = self.startUc2()
        client = self.connect(process)
        rawId, _ = self.sendCube(cubeValues(9, dtype=numpy.uint16))
        client.waitFor(lambda c: self.statuses(c, "failed"), "the refusal")
        (refusal,) = self.statuses(client, "failed")
        self.assertEqual(refusal.metadata[CAPTURE_ID], rawId)
        self.assertEqual(refusal.metadata[WORK_ID], rawId)
        # Section 7: a refusal before a run starts has no run ID or duration.
        self.assertNotIn(RUN_ID, refusal.metadata)
        self.assertNotIn(RUN_SECONDS, refusal.metadata)
        self.assertEqual(refusal.metadata[REASON], workCube.RAW_REFUSAL)
        floatId, _ = self.sendCube(cubeValues(10))
        client.waitFor(lambda c: self.maps(c), "the next cube's map")
        self.assertEqual(self.maps(client)[0].metadata[CAPTURE_ID], floatId)
        self.assertEqual(len(self.runs()), 1)

    def test_newestOfferWinsTheWaitingPlace(self) -> None:
        FakeUc2Process.environment.update(FAKE_UC2_MODE="sleep", FAKE_UC2_SLEEP="2")
        process = self.startUc2()
        client = self.connect(process)
        firstId, _ = self.sendCube(cubeValues(11))
        client.waitFor(lambda c: self.statuses(c, "running"), "the first run")
        secondId, _ = self.sendCube(cubeValues(12))
        # Two cubes within one poll of the reader would leave only the third to the queue.
        self.waitUntil(lambda: any(f"Cube received: capture {secondId}" in line
                                   for line in self.report), "the second cube to be queued")
        thirdId, _ = self.sendCube(cubeValues(13))
        client.waitFor(lambda c: len(self.maps(c)) == 2, "two maps")
        self.assertEqual([image.metadata[CAPTURE_ID] for image in self.maps(client)],
                         [firstId, thirdId])
        (skipped,) = self.statuses(client, "skipped")
        self.assertEqual(skipped.metadata[CAPTURE_ID], secondId)
        self.assertEqual(skipped.metadata[WORK_ID], secondId)

    def test_restartRunsTheReplayedWorkAgain(self) -> None:
        process = self.startUc2()
        client = self.connect(process)
        values = cubeValues(14)
        captureId, workId = self.sendCube(values)
        client.waitFor(lambda c: self.maps(c), "the first map")
        firstRun = self.maps(client)[0].metadata[RUN_ID]
        process.stop()
        self.sender.disconnect()
        restarted = self.startUc2()
        again = self.connect(restarted)
        self.sendCube(values, captureId, workId)
        again.waitFor(lambda c: self.maps(c), "the map of the new run")
        (image,) = self.maps(again)
        self.assertEqual(image.metadata[CAPTURE_ID], captureId)
        self.assertEqual(image.metadata[WORK_ID], workId)
        self.assertNotEqual(image.metadata[RUN_ID], firstRun)
        self.assertEqual(len(self.runs()), 2)


class StopTest(Uc2TestCase):

    def test_timeoutKillsTheRunAndReleasesTheLock(self) -> None:
        FakeUc2Process.environment.update(FAKE_UC2_MODE="sleep", FAKE_UC2_SLEEP="60")
        process = self.startUc2(timeoutSec=1.0)
        client = self.connect(process)
        self.sendCube(cubeValues(15))
        client.waitFor(lambda c: self.statuses(c, "failed"), "the timeout")
        (failed,) = self.statuses(client, "failed")
        self.assertIn("timed out", failed.metadata[REASON])
        self.assertRegex(failed.metadata[RUN_ID], ID)
        self.assertIn(RUN_SECONDS, failed.metadata)
        ((pid, _folder),) = self.runs()
        self.assertFalse(support.processAlive(int(pid)))
        self.assertFalse((self.buildRoot / ".uc2-runner.lock").exists())

    def test_stopKillsTheRunAndReleasesTheLock(self) -> None:
        FakeUc2Process.environment.update(FAKE_UC2_MODE="sleep", FAKE_UC2_SLEEP="60")
        process = self.startUc2()
        client = self.connect(process)
        self.sendCube(cubeValues(16))
        client.waitFor(lambda c: self.statuses(c, "running"), "the run")
        self.waitUntil(lambda: self.runs(), "the fake UC2 to start")
        ((pid, _folder),) = self.runs()
        process.stop()
        self.assertFalse(support.processAlive(int(pid)))
        self.assertFalse((self.buildRoot / ".uc2-runner.lock").exists())
        self.assertFalse(any((self.workRoot / "received-from-app").glob("*")))

    def test_stopWhileARunIsLaunchedEndsIt(self) -> None:
        """A stop asked for just before UC2 is launched ends what is launched."""
        FakeUc2Process.environment.update(FAKE_UC2_MODE="sleep", FAKE_UC2_SLEEP="60")
        original = uc2.uc2Run.Uc2Run.start
        atLaunch, launch = threading.Event(), threading.Event()

        def pausedStart(run) -> None:
            atLaunch.set()
            launch.wait(support.WAIT_SEC)
            original(run)

        stopped = {}
        with mock.patch.object(uc2.uc2Run.Uc2Run, "start", pausedStart):
            process = self.startUc2()
            self.sendCube(cubeValues(18))
            self.assertTrue(atLaunch.wait(support.WAIT_SEC), "the run was not launched")
            stopping = threading.Thread(target=lambda: stopped.update(ended=process.stop()))
            stopping.start()
            # The stop is asked for; then the run is launched.
            time.sleep(0.3)
            launch.set()
            stopping.join(30)
        self.assertFalse(stopping.is_alive(), "stop did not return")
        self.assertTrue(stopped["ended"], self.report)
        (pid,) = FakeUc2Process.pids
        self.assertFalse(support.processAlive(pid), "the program launched is still running")
        self.assertFalse((self.buildRoot / ".uc2-runner.lock").exists())
        self.assertFalse(any((self.workRoot / "received-from-app").glob("*")))

    def stopDuringTheRunsEnd(self, pauseAfterHandoff: bool) -> None:
        """Stop while the program's end holds the build: stop waits, and the map is read locked.

        `pauseAfterHandoff` pauses the end just after it took the program;
        otherwise it pauses while the map is read.
        """
        uc2Run = uc2.uc2Run
        paused, resume = threading.Event(), threading.Event()
        lockAtRead: list = []
        originalTake, originalCollect = uc2Run.Uc2Run._takeProcess, uc2Run.collectOutput

        def take(run, *arguments, **options):
            process = originalTake(run, *arguments, **options)
            if (pauseAfterHandoff and process is not None
                    and threading.current_thread().name == "uc2 process"):
                paused.set()
                resume.wait(support.WAIT_SEC)
            return process

        def collect(build, *arguments, **options):
            lockAtRead.append(build.lockPath.exists())
            if not pauseAfterHandoff:
                paused.set()
                resume.wait(support.WAIT_SEC)
            return originalCollect(build, *arguments, **options)

        lock = self.buildRoot / ".uc2-runner.lock"
        stopped = {}
        with mock.patch.object(uc2Run.Uc2Run, "_takeProcess", take), \
                mock.patch.object(uc2Run, "collectOutput", collect):
            process = self.startUc2()
            self.sendCube(cubeValues(24))
            self.assertTrue(paused.wait(support.WAIT_SEC), "the run's end was not reached")
            stopping = threading.Thread(target=lambda: stopped.update(ended=process.stop()))
            stopping.start()
            stopping.join(0.5)
            stillStopping = stopping.is_alive()
            lockWhileStopping = lock.exists()
            resume.set()
            stopping.join(30)
        self.assertTrue(stillStopping, "stop returned while the run's end held the build")
        self.assertTrue(lockWhileStopping, "the lock was released while the map was read")
        self.assertFalse(stopping.is_alive(), "stop did not return")
        self.assertTrue(stopped["ended"], self.report)
        self.assertEqual(lockAtRead, [True], "the map was not read under the lock")
        self.assertFalse(lock.exists())
        self.assertFalse(any((self.workRoot / "received-from-app").glob("*")))

    def test_stopJustAfterTheEndTookTheProgramWaitsForIt(self) -> None:
        self.stopDuringTheRunsEnd(pauseAfterHandoff=True)

    def test_stopWhileTheMapIsReadWaitsForIt(self) -> None:
        self.stopDuringTheRunsEnd(pauseAfterHandoff=False)

    def test_secondStopKeepsTheWorkRootWhileTheWorkerRuns(self) -> None:
        """A stop that timed out, and one after it, leave the work root to a live worker."""
        original = uc2.uc2Run.Uc2Run.start
        atLaunch, launch = threading.Event(), threading.Event()

        def pausedStart(run) -> None:
            atLaunch.set()
            launch.wait(support.WAIT_SEC)
            original(run)

        folder = self.workRoot / "received-from-app"
        try:
            with mock.patch.object(uc2.uc2Run.Uc2Run, "start", pausedStart), \
                    mock.patch.object(worker, "STOP_WAIT_SEC", 0.2):
                process = self.startUc2()
                self.sendCube(cubeValues(25))
                self.assertTrue(atLaunch.wait(support.WAIT_SEC), "the run was not launched")
                written = sorted(folder.glob("*"))
                self.assertEqual(len(written), 2)
                self.assertFalse(process.stop())
                self.assertFalse(process.stop())
                # The worker still runs: the work root is still held, the cube still there.
                with self.assertRaises(uc2.WorkRootRefusedError):
                    self.newUc2().start()
                self.assertEqual(sorted(folder.glob("*")), written)
                launch.set()
                self.assertTrue(self.waitFor(process.stop), "the worker did not end")
        finally:
            launch.set()
        self.assertFalse((self.buildRoot / ".uc2-runner.lock").exists())
        self.assertFalse(any(folder.glob("*")))
        other = self.newUc2()
        other.start()
        self.assertTrue(other.stop())

    @staticmethod
    def waitFor(predicate, timeoutSec: float = support.WAIT_SEC) -> bool:
        deadline = time.monotonic() + timeoutSec
        while time.monotonic() < deadline:
            if predicate():
                return True
        return False

    def test_errorLineWithExitZeroIsAFailedRun(self) -> None:
        FakeUc2Process.environment.update(FAKE_UC2_MODE="error")
        process = self.startUc2()
        client = self.connect(process)
        self.sendCube(cubeValues(17))
        client.waitFor(lambda c: self.statuses(c, "failed"), "the failure")
        (failed,) = self.statuses(client, "failed")
        self.assertIn("Error reading band 50", failed.metadata[REASON])
        self.assertEqual(self.maps(client), [])


class WorkRootTest(Uc2TestCase):

    def test_secondProcessOnTheWorkRootIsRefused(self) -> None:
        FakeUc2Process.environment.update(FAKE_UC2_MODE="sleep", FAKE_UC2_SLEEP="2")
        first = self.startUc2()
        client = self.connect(first)
        values = cubeValues(19)
        self.sendCube(values)
        client.waitFor(lambda c: self.statuses(c, "running"), "the first run")
        self.waitUntil(lambda: self.runs(), "the fake UC2 to start")
        written = sorted((self.workRoot / "received-from-app").glob("*"))
        self.assertEqual(len(written), 2)
        second = self.newUc2()
        with self.assertRaises(uc2.WorkRootRefusedError) as raised:
            second.start()
        self.assertIn("Another UC2 process", str(raised.exception))
        # Stopping the refused one deletes nothing of the first's.
        self.assertTrue(second.stop())
        self.assertEqual(sorted((self.workRoot / "received-from-app").glob("*")), written)
        client.waitFor(lambda c: self.maps(c), "the first process's map")
        numpy.testing.assert_array_equal(self.maps(client)[0].pixels, expectedMap(values))

    def test_workRootInInputIsRefused(self) -> None:
        inside = support.REPOSITORY_ROOT / "input" / f"uc2-process-test-{uuid.uuid4().hex}"
        process = self.newUc2(workRoot=inside)
        with self.assertRaises(uc2.WorkRootRefusedError) as raised:
            process.start()
        self.assertIn("never writes in input/", str(raised.exception))
        self.assertFalse(inside.exists())
        self.assertIsNone(uc2.workRootRefusal(self.workRoot))


class CommandLineStopTest(Uc2TestCase):
    """How run-separated-session.ps1 stops the UC2 process: its standard input closes."""

    def test_closedStandardInputEndsTheRunAndCleansUp(self) -> None:
        environment = dict(os.environ, FAKE_UC2_MODE="sleep", FAKE_UC2_SLEEP="60",
                           FAKE_UC2_LOG=str(self.log), PYTHONUNBUFFERED="1")
        command = [sys.executable, str(FAKE_UC2), "--uc2-process",
                   "--distributor-port", str(self.sender.port), "--result-port", "0",
                   "--build-root", str(self.buildRoot), "--work-root", str(self.workRoot),
                   "--stop-on-stdin-close"]
        process = subprocess.Popen(command, cwd=FAKE_UC2.parents[1], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                   env=environment)
        self.addCleanup(process.stdout.close)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        lines: list = []
        threading.Thread(target=lambda: lines.extend(process.stdout), daemon=True).start()
        self.report = lines
        self.waitUntil(lambda: any(uc2.READY_LINE in line for line in list(lines)), "ready")
        self.sendCube(cubeValues(22))
        self.waitUntil(lambda: self.runs(), "the fake UC2 to start")
        ((pid, _folder),) = self.runs()
        process.stdin.close()
        self.assertEqual(process.wait(30), 0, "".join(lines))
        self.assertTrue(any(uc2.STDIN_STOP_LINE in line for line in lines), "".join(lines))
        self.assertFalse(support.processAlive(int(pid)))
        self.assertFalse((self.buildRoot / ".uc2-runner.lock").exists())
        self.assertFalse(any((self.workRoot / "received-from-app").glob("*")))
        # A new run needs no cleanup by hand.
        self.sender.disconnect()
        FakeUc2Process.environment = {}
        fresh = self.startUc2()
        client = self.connect(fresh)
        values = cubeValues(23)
        self.sendCube(values)
        client.waitFor(lambda c: self.maps(c), "the map of the new process")
        numpy.testing.assert_array_equal(self.maps(client)[0].pixels, expectedMap(values))


@unittest.skipUnless(os.name == "nt", "processes are named by ID and creation time on Windows")
class BuildLockRecoveryTest(unittest.TestCase):
    """`reclaimLock`: a lock left by a killed run goes; one that may be in use stays."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.build = uc2.uc2Run.Uc2Build(Path(folder.name) / "uc2")
        self.build.sourceDirectory.mkdir(parents=True)

    def lockOfAnEndedProcess(self) -> int:
        """Have another process take the lock and end without releasing it; its ID."""
        script = ("import os, sys; from stratum_processing.shared import uc2Run; "
                  "uc2Run.Uc2Build(sys.argv[1]).acquireLock(); print(os.getpid())")
        done = subprocess.run([sys.executable, "-c", script, str(self.build.root)],
                              cwd=support.PROCESSING_ROOT, capture_output=True, text=True,
                              check=True)
        return int(done.stdout.strip())

    def sleeper(self, program=sys.executable) -> subprocess.Popen:
        process = subprocess.Popen([program, "-c", "import time; time.sleep(60)"])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def test_lockOfAnEndedOwnerIsReclaimed(self) -> None:
        owner = self.lockOfAnEndedProcess()
        record = uc2.uc2Run.readLockRecord(self.build.lockPath)
        self.assertEqual(record["owner"], str(owner))
        self.assertTrue(record["ownerCreated"].isdigit())
        done, why = uc2.uc2Run.reclaimLock(self.build, [owner])
        self.assertTrue(done, why)
        self.assertFalse(self.build.lockPath.exists())

    def test_lockInUseIsKept(self) -> None:
        self.build.acquireLock()
        self.addCleanup(self.build.releaseLock)
        done, why = uc2.uc2Run.reclaimLock(self.build)
        self.assertFalse(done)
        self.assertIn("still runs", why)
        self.assertTrue(self.build.lockPath.exists())

    def test_lockOfAnotherOwnerIsKept(self) -> None:
        owner = self.lockOfAnEndedProcess()
        done, why = uc2.uc2Run.reclaimLock(self.build, [owner + 4])
        self.assertFalse(done)
        self.assertIn("not one of", why)
        self.assertTrue(self.build.lockPath.exists())

    def test_lockWithoutCreationTimeIsKept(self) -> None:
        """A lock as the check scripts write it: an ID alone, which may have been reused."""
        self.build.lockPath.write_text("4\n", encoding="ascii")
        done, why = uc2.uc2Run.reclaimLock(self.build)
        self.assertFalse(done)
        self.assertIn("does not name", why)
        self.assertTrue(self.build.lockPath.exists())

    def test_recordedProgramStillRunningKeepsTheLock(self) -> None:
        owner = self.lockOfAnEndedProcess()
        program = self.sleeper()
        record = uc2.uc2Run.readLockRecord(self.build.lockPath)
        created = uc2.uc2Run.runningProcessCreationTime(program.pid)
        self.build.lockPath.write_text(
            f"owner={owner}\nownerCreated={record['ownerCreated']}\n"
            f"program={program.pid}\nprogramCreated={created}\n", encoding="ascii")
        done, why = uc2.uc2Run.reclaimLock(self.build)
        self.assertFalse(done)
        self.assertIn(f"process {program.pid}", why)
        program.kill()
        program.wait()
        done, why = uc2.uc2Run.reclaimLock(self.build)
        self.assertTrue(done, why)

    def test_programOfTheBuildStillRunningKeepsTheLock(self) -> None:
        """A program of the build that the lock never recorded: its owner died starting it."""
        system = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32"
        # A copy of a Windows program, as uc2_bvmap.exe, that waits for its input.
        shutil.copyfile(system / "cmd.exe", self.build.executablePath)
        program = subprocess.Popen([str(self.build.executablePath), "/d", "/c", "set /p x="],
                                   stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        self.addCleanup(program.wait)
        self.addCleanup(program.kill)
        self.assertIn(program.pid, uc2.uc2Run.runningProcessesOf(self.build.executablePath))
        self.lockOfAnEndedProcess()
        done, why = uc2.uc2Run.reclaimLock(self.build)
        self.assertFalse(done)
        self.assertIn(str(program.pid), why)
        program.stdin.close()
        program.wait(10)
        done, why = uc2.uc2Run.reclaimLock(self.build)
        self.assertTrue(done, why)

    def test_commandLineReclaims(self) -> None:
        owner = self.lockOfAnEndedProcess()
        done = subprocess.run(
            [sys.executable, "-m", "stratum_processing.uc2", "--reclaim-build-lock",
             "--build-root", str(self.build.root), "--lock-owner", str(owner)],
            cwd=support.PROCESSING_ROOT, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("it is deleted", done.stdout)
        self.assertFalse(self.build.lockPath.exists())


SESSION_SCRIPT = support.REPOSITORY_ROOT / "scripts" / "development" / "run-separated-session.ps1"
SESSION_SHELL = shutil.which("pwsh") or shutil.which("powershell")


@unittest.skipUnless(os.name == "nt" and SESSION_SHELL, "needs Windows PowerShell or pwsh")
class SessionStopTest(Uc2TestCase):
    """run-separated-session.ps1 ending in the middle of a run (SLIA-048 manual step 11).

    The session is run with -RealApp against a test sender on a free port, the
    distributor's UC2 port is a free one, and the UC2 process is fake_uc2.py
    --uc2-process with this test's build, work root and log. The distributor is
    killed once the fake program runs, which ends the session as Ctrl+C does.
    """

    def runSession(self, *, ignoreStdin: bool) -> list:
        """Run the session until the distributor is killed in the middle of a run; its lines."""
        distributorUc2Port = support.freeBasePort()

        def listed(*items) -> str:
            """PowerShell's array of these items, each quoted."""
            return ",".join("'" + str(item).replace("'", "''") + "'" for item in items)

        distributorArguments = listed("--slicer-port", 0, "--uc1-port", 0,
                                      "--uc2-port", distributorUc2Port)
        uc2Command = listed(str(Path("tests") / FAKE_UC2.name), "--uc2-process",
                            "--distributor-port", distributorUc2Port, "--result-port", 0,
                            "--build-root", self.buildRoot, "--work-root", self.workRoot)
        command = (f"& {listed(SESSION_SCRIPT)} -RealApp -AppPort {self.sender.port} -NoUc1 "
                   f"-Uc2StopSec 3 -DistributorArguments {distributorArguments} "
                   f"-Uc2Command {uc2Command}; exit $LASTEXITCODE")
        environment = dict(os.environ, FAKE_UC2_MODE="sleep", FAKE_UC2_SLEEP="120",
                           FAKE_UC2_LOG=str(self.log), PYTHONUNBUFFERED="1")
        if ignoreStdin:
            environment["FAKE_UC2_IGNORE_STDIN"] = "1"
        session = subprocess.Popen(
            [SESSION_SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
            cwd=support.REPOSITORY_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, env=environment)
        lines: list = []
        reader = threading.Thread(target=lambda: lines.extend(session.stdout), daemon=True)
        reader.start()
        self.report = lines
        try:
            self.waitUntil(lambda: session.poll() is not None
                           or any(line.startswith("[uc2] ready") for line in list(lines)),
                           "the UC2 process to start")
            self.assertIsNone(session.poll(), "".join(lines))
            self.sender.send(*(support.packedBand(cubeValues(26), band + 1)
                               for band in range(BANDS)))
            self.waitUntil(lambda: self.runs(), "the fake program to start")
            (distributor,) = {match.group(1) for match in (
                re.search(r"Started the distributor, PID (\d+)", line) for line in list(lines))
                if match}
            subprocess.run(["taskkill", "/PID", distributor, "/T", "/F"], capture_output=True)
            session.wait(60)
        finally:
            if session.poll() is None:
                # The whole tree: the session's processes would outlive PowerShell.
                subprocess.run(["taskkill", "/PID", str(session.pid), "/T", "/F"],
                               capture_output=True)
                session.wait(30)
            reader.join(10)
            session.stdout.close()
        return lines

    def assertCleanAndRunsAgain(self, lines) -> None:
        text = "".join(lines)
        ((pid, _folder),) = self.runs()
        self.assertFalse(support.processAlive(int(pid)), text)
        self.assertFalse((self.buildRoot / ".uc2-runner.lock").exists(), text)
        # A new run needs no cleanup by hand.
        self.sender.disconnect()
        FakeUc2Process.environment = {}
        fresh = self.startUc2()
        client = self.connect(fresh)
        values = cubeValues(27)
        self.sendCube(values)
        client.waitFor(lambda c: self.maps(c), "the map of the new process")
        numpy.testing.assert_array_equal(self.maps(client)[0].pixels, expectedMap(values))

    def test_sessionStopsUc2InTheMiddleOfARun(self) -> None:
        lines = self.runSession(ignoreStdin=False)
        text = "".join(lines)
        self.assertIn("[session] Asking the uc2 to stop.", text)
        self.assertIn(uc2.STDIN_STOP_LINE, text)
        self.assertIn("[session] The uc2 stopped by itself with exit code 0.", text)
        self.assertNotIn("reclaiming", text)
        self.assertFalse(any((self.workRoot / "received-from-app").glob("*")), text)
        self.assertCleanAndRunsAgain(lines)

    def test_sessionReclaimsTheLockOfAKilledUc2(self) -> None:
        lines = self.runSession(ignoreStdin=True)
        text = "".join(lines)
        self.assertIn("did not stop within 3 s; it is killed", text)
        self.assertIn("reclaiming the build lock", text)
        self.assertIn("it is deleted", text)
        self.assertCleanAndRunsAgain(lines)


class MapHashTest(unittest.TestCase):

    def test_hashIsOfTheBytesDecoded(self) -> None:
        """The map's SHA-256 is that of the bytes decoded, not of the file read again later."""
        uc2Run = uc2.uc2Run
        first, second = expectedMap(cubeValues(20)), expectedMap(cubeValues(21))
        firstBytes = cv2.imencode(".png", first[..., ::-1])[1].tobytes()
        secondBytes = cv2.imencode(".png", second[..., ::-1])[1].tobytes()
        with tempfile.TemporaryDirectory() as folder:
            build = uc2Run.Uc2Build(Path(folder))
            cube = SimpleNamespace(name="received-from-app", lines=3, samples=4,
                                   headerPath=Path(folder) / "received-from-app" / "cube.hdr")
            build.runDirectory.mkdir(parents=True)
            path = build.outputPath(cube)
            path.write_bytes(firstBytes)

            def decodeWhileReplaced(data, fileName):
                path.write_bytes(secondBytes)  # as if another run wrote the file meanwhile
                return uc2.decodePngWithOpenCv(data, fileName)

            pixels, digest = uc2Run.collectOutput(build, cube, 0.0, decodeWhileReplaced)
        self.assertEqual(digest, hashlib.sha256(firstBytes).hexdigest().upper())
        numpy.testing.assert_array_equal(pixels, first)


class WorkCubeRuleTest(unittest.TestCase):
    """The wavelength rule of contract section 3, shared with SLIAFlow's own runs."""

    def test_workCubeWavelengthRule(self) -> None:
        lctf = tuple(460.0 + 5.0 * band for band in range(109))
        rule = workCube.wavelengthsForRun(numpy.dtype("float32"), 109, (None,) * 109)
        self.assertEqual(rule.values, lctf)
        self.assertTrue(rule.assumed)
        declared = tuple(f"{400 + 3 * band:g}" for band in range(60))
        rule = workCube.wavelengthsForRun(numpy.dtype("float32"), 60, declared)
        self.assertEqual(rule.values, tuple(400.0 + 3 * band for band in range(60)))
        self.assertFalse(rule.assumed)
        for dtype, bands, wavelengths, fragment in (
            (numpy.dtype("uint16"), 109, (None,) * 109, "raw uint16"),
            (numpy.dtype("float32"), 60, (None,) * 60, "60 bands"),
            (numpy.dtype("float32"), 109, ("460",) + (None,) * 108, "1 of its 109 bands"),
        ):
            with self.subTest(dtype=dtype, bands=bands), self.assertRaises(
                    workCube.CalibratedCubeError) as raised:
                workCube.wavelengthsForRun(dtype, bands, wavelengths)
            self.assertIn(fragment, str(raised.exception))


if __name__ == "__main__":
    unittest.main()
