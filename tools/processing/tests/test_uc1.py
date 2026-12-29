"""The UC1 process, end to end on 127.0.0.1 (SLIA-049 acceptance criteria).

A raw test sender stands for the distributor's UC1 port and sends cubes with
the metadata of the contract's section 3. The process runs `fake_uc1.py` in
place of `stratum.opt.intermediate.exe`, in a temporary staged build with the
identity of the measured build, with the real checks, lock, band mapping and
output rules of `SLIAFlowUc1Run` and `SLIAFlowUc1Input`. The fake's image k is
model bands k, k + 10 and k + 20 times 8, so a test predicts it from the cube it
sent. A test client reads the result port with the suite's own parser.

Expected keys, device names, file names and states are the contract's
(docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md sections 2, 6, 7, 8, 10 and
12), written here, not imported from the process. Every cube is a placeholder
test fixture standing for no imagery.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import shutil
import signal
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

import numpy

import check_uc1_process
from stratum_processing import child_process, protocol, uc1, uc2
from stratum_processing.shared import uc1Run, workCube

from . import support
from .fake_uc1 import bmpBytes

ID = re.compile(r"^[0-9a-f]{32}$")
FAKE_UC1 = Path(__file__).resolve().parent / "fake_uc1.py"
FAKE_UC2 = FAKE_UC1.with_name("fake_uc2.py")
# Contract sections 1, 6 and 8: what UC1 sends on its port.
STATUS_DEVICE = "UC1Status"
RESULT_DEVICE = "UC1Result"
OUTPUT_FILES = ("pca.bmp", "svm.bmp", "knn.bmp", "kmeans.bmp", "imageRGB.bmp")
STATE = "SLIAFlow.State"
CAPTURE_ID = "SLIAFlow.CaptureId"
WORK_ID = "SLIAFlow.WorkId"
RUN_ID = "SLIAFlow.RunId"
RUN_SECONDS = "SLIAFlow.RunSeconds"
REASON = "SLIAFlow.Reason"
# 109 bands without wavelengths take the LCTF grid, 460-1000 nm (contract
# section 3); UC1's model band m is 440 + 5 m nm, fed by the LCTF band at that
# wavelength, or by the first one below 460 nm (ADR-0004 decision 4).
BANDS = 109
LOCK = ".uc1-runner.lock"


def lctfBandOf(modelBand: int) -> int:
    return max(0, modelBand - 4)


def cubeValues(seed: int, *, dtype=numpy.float32, lines: int = 3, samples: int = 4,
               bands: int = BANDS):
    """A placeholder cube whose bands times 8 are whole numbers below 256."""
    values = (numpy.arange(bands * lines * samples) + seed) % 31
    return (values.reshape(bands, lines, samples) / 8.0).astype(dtype)


def expectedImages(values) -> list:
    """The five images fake_uc1.py writes for this cube, in the contract's order."""
    images = []
    for index in range(len(OUTPUT_FILES)):
        bands = [values[lctfBandOf(model)] for model in (index, index + 10, index + 20)]
        images.append(numpy.stack([numpy.round(band * 8.0) for band in bands],
                                  axis=-1).astype(numpy.uint8))
    return images


class FakeUc1Process(child_process.PopenProcess):
    """Runs fake_uc1.py with this Python in place of the program it is given."""

    environment: dict = {}
    pids: list = []

    def start(self, program, arguments, workingDirectory, environment=None) -> None:
        merged = dict(environment or {})
        merged.update(self.environment)
        super().start(sys.executable, [str(FAKE_UC1), *arguments], workingDirectory, merged)
        if self._popen is not None:
            type(self).pids.append(self._popen.pid)


def stageFakeBuild(buildRoot: Path) -> None:
    """A staged UC1 tree that passes Uc1Build's checks, with the measured build's identity."""
    source = buildRoot / "gpu_single_bsq" / "source"
    source.mkdir(parents=True)
    executable = source / "stratum.opt.intermediate.exe"
    executable.write_bytes(b"not UC1: fake_uc1.py runs in its place")
    parameters = source / "parameters.txt"
    parameters.write_text("placeholder\n", encoding="ascii")
    model = buildRoot / "svm_model"
    model.mkdir()
    for fileName, size in uc1Run.MODEL_FILE_SIZES.items():
        (model / fileName).write_bytes(b"\0" * size)
    digest = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
              for path in (executable, parameters)}
    (buildRoot / "uc1-build-identity.txt").write_text(
        f"build = {uc1Run.UC1_SIZE_LIMIT.build}\ndevice = GPU-00000000-0000-test\n"
        + "".join(f"{name} = {value}\n" for name, value in digest.items()), encoding="ascii")


class Uc1TestCase(unittest.TestCase):

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.buildRoot = self.root / "build" / "uc1" / "UC1"
        stageFakeBuild(self.buildRoot)
        self.workRoot = self.root / "build" / "uc1-process"
        self.log = self.root / "fake-uc1.log"
        FakeUc1Process.environment = {"FAKE_UC1_LOG": str(self.log)}
        FakeUc1Process.pids = []
        self.sender = support.RawSender()
        self.addCleanup(self.sender.close)

    def newUc1(self, **settings) -> uc1.Uc1Process:
        self.report = []
        options = dict(distributorPort=self.sender.port, resultPort=0,
                       buildRoot=self.buildRoot, workRoot=self.workRoot)
        options.update(settings)
        return uc1.Uc1Process(uc1.Uc1Settings(**options), report=self.report.append,
                              processType=FakeUc1Process)

    def startUc1(self, **settings) -> uc1.Uc1Process:
        process = self.newUc1(**settings)
        process.start()
        self.addCleanup(process.stop)
        return process

    def connect(self, process) -> support.Consumer:
        client = support.Consumer(process.resultPort)
        self.addCleanup(client.close)
        return client

    def sendCube(self, values, captureId=None, workId=None, origin="simulated", wavelengths=(),
                 calibrationDetail=None):
        captureId = captureId or uuid.uuid4().hex
        workId = workId or captureId
        cube = SimpleNamespace(dataOrigin=origin, wavelengths=wavelengths,
                               simulationDetail="placeholder test fixture", senderCaptureId=None,
                               calibrationDetail=calibrationDetail)
        self.sender.send(*(support.packedBand(values, band + 1, metadata=protocol.bandMetadata(
            cube, captureId, band, workId)) for band in range(values.shape[0])))
        return captureId, workId

    def runs(self) -> list:
        """(process ID, folder) of each fake UC1 run, in order."""
        if not self.log.exists():
            return []
        return [line.split(" ", 1) for line in self.log.read_text().splitlines()]

    @staticmethod
    def statuses(client, state=None) -> list:
        return [message for message in client.strings(STATUS_DEVICE)
                if state is None or message.metadata.get(STATE) == state]

    @staticmethod
    def images(client) -> list:
        return [message for message in client.snapshot()
                if message.messageType == "IMAGE" and message.deviceName == RESULT_DEVICE]

    def waitUntil(self, predicate, description: str, timeoutSec: float = support.WAIT_SEC):
        deadline = time.monotonic() + timeoutSec
        while not predicate():
            self.assertLess(time.monotonic(), deadline,
                            f"Timed out waiting for {description}; report: {self.report}")
            time.sleep(0.02)

    def assertWholeResult(self, images, values, captureId=None) -> str:
        """Five images of one run, in order, with the cube's pixels; returns the run ID."""
        self.assertEqual([image.metadata["SLIAFlow.OutputFile"] for image in images],
                         list(OUTPUT_FILES))
        self.assertEqual([image.metadata["SLIAFlow.OutputIndex"] for image in images],
                         ["1", "2", "3", "4", "5"])
        self.assertEqual({image.metadata["SLIAFlow.OutputCount"] for image in images}, {"5"})
        runIds = {image.metadata[RUN_ID] for image in images}
        self.assertEqual(len(runIds), 1, "the images of one result carry one run ID")
        if captureId is not None:
            self.assertEqual({image.metadata[CAPTURE_ID] for image in images}, {captureId})
        for image, expected in zip(images, expectedImages(values), strict=True):
            self.assertEqual(image.size, (values.shape[2], values.shape[1], 1))
            numpy.testing.assert_array_equal(image.pixels, expected)
        return runIds.pop()


class OneCubeTest(Uc1TestCase):

    def test_oneCubeGivesOneRunAndFiveImages(self) -> None:
        process = self.startUc1()
        client = self.connect(process)
        values = cubeValues(1)
        captureId, workId = self.sendCube(values)
        client.waitFor(lambda c: len(self.images(c)) == 5, "the five images")
        time.sleep(0.5)
        self.assertEqual(len(self.runs()), 1)
        (running,) = self.statuses(client, "running")
        (finished,) = self.statuses(client, "finished")
        images = self.images(client)
        self.assertEqual(len(images), 5)
        runId = self.assertWholeResult(images, values, captureId)
        self.assertRegex(runId, ID)
        for message in (running, finished, *images):
            self.assertEqual(message.metadata[CAPTURE_ID], captureId)
            self.assertEqual(message.metadata[WORK_ID], workId)
            self.assertEqual(message.metadata[RUN_ID], runId)
            self.assertEqual(message.metadata["SLIAFlow.ContractVersion"].split(".")[0], "1")
        for image in images:
            self.assertEqual(image.metadata["SLIAFlow.DataOrigin"], "simulated")
            self.assertEqual(image.metadata["SLIAFlow.SimulationDetail"],
                             "placeholder test fixture")
        seconds = float(finished.metadata[RUN_SECONDS])
        self.assertTrue(math.isfinite(seconds) and seconds >= 0)
        # Section 6: the images follow `finished`, with nothing between them.
        messages = client.snapshot()
        start = messages.index(finished)
        self.assertEqual(messages[start + 1:start + 6], images)
        # Each image's SHA-256 is printed.
        for fileName in OUTPUT_FILES:
            self.assertTrue(any(line.startswith(f"{fileName} of capture {captureId}, run {runId}:"
                                                " SHA-256 ") for line in self.report),
                            self.report)
        # UC1 was given the mapped cube under the build, on the model's 93 bands.
        ((_pid, folder),) = self.runs()
        mapped = (self.buildRoot / "input" / "received-from-app").resolve()
        self.assertEqual(Path(folder), mapped)
        self.assertEqual((mapped / "raw.dat").stat().st_size, 93 * 3 * 4 * 4)

    def test_slicerReconnectingReplaysWithoutRunning(self) -> None:
        process = self.startUc1()
        first = self.connect(process)
        self.sendCube(cubeValues(2))
        first.waitFor(lambda c: len(self.images(c)) == 5, "the five images")
        first.close()
        second = self.connect(process)
        second.waitFor(lambda c: len(self.images(c)) == 5, "the five images sent again")
        (finished,) = self.statuses(second, "finished")
        self.assertEqual(finished.metadata[RUN_ID], self.images(first)[0].metadata[RUN_ID])
        self.assertEqual({image.metadata[RUN_ID] for image in self.images(second)},
                         {finished.metadata[RUN_ID]})
        self.assertEqual(self.statuses(second, "running"), [])
        self.assertEqual(len(self.runs()), 1)

    def test_lateSlicerGetsTheWholeLastResult(self) -> None:
        process = self.startUc1()
        values = cubeValues(3)
        captureId, _workId = self.sendCube(values)
        self.waitUntil(lambda: any("finished" in line for line in self.report), "the run")
        client = self.connect(process)
        client.waitFor(lambda c: len(self.images(c)) == 5, "the last result")
        self.assertWholeResult(self.images(client), values, captureId)
        # Then what UC1 does now: it waits.
        client.waitFor(lambda c: self.statuses(c, "waiting"), "the state after the replay")
        messages = client.snapshot()
        self.assertLess(messages.index(self.images(client)[-1]),
                        messages.index(self.statuses(client, "waiting")[-1]))

    def test_workCubeIsDeletedAndNothingIsWrittenInInput(self) -> None:
        process = self.startUc1()
        client = self.connect(process)
        self.sendCube(cubeValues(4))
        client.waitFor(lambda c: len(self.images(c)) == 5, "the five images")
        self.waitUntil(lambda: not any((self.workRoot / "received-from-app").glob("*")),
                       "the working cube to be deleted")
        # The defaults are under build/, never under input/.
        defaults = uc1.Uc1Settings()
        for path in (defaults.workRoot, defaults.buildRoot):
            relative = Path(path).resolve().relative_to(support.REPOSITORY_ROOT)
            self.assertEqual(relative.parts[0], "build")
        self.assertFalse((self.buildRoot / LOCK).exists())


class WorkTest(Uc1TestCase):

    def test_requestWorkIdGivesANewRun(self) -> None:
        process = self.startUc1()
        client = self.connect(process)
        values = cubeValues(6)
        captureId, workId = self.sendCube(values)
        client.waitFor(lambda c: len(self.images(c)) == 5, "the first result")
        # The same work offered again, as the distributor does on a reconnection.
        self.sender.disconnect()
        self.sendCube(values, captureId, workId)
        self.waitUntil(lambda: any(workId in line and "not run again" in line
                                   for line in self.report), "the replay to be noticed")
        requestId = uuid.uuid4().hex
        self.sendCube(values, captureId, requestId)
        client.waitFor(lambda c: len(self.images(c)) == 10, "the second result")
        first, second = self.images(client)[:5], self.images(client)[5:]
        self.assertEqual({image.metadata[WORK_ID] for image in second}, {requestId})
        self.assertNotEqual(self.assertWholeResult(first, values, captureId),
                            self.assertWholeResult(second, values, captureId))
        self.assertEqual(len(self.runs()), 2)

    def test_threeCubesDuringARun(self) -> None:
        """Criterion 4: the run finishes, the third is next, and the second is skipped."""
        FakeUc1Process.environment.update(FAKE_UC1_MODE="sleep", FAKE_UC1_SLEEP="2")
        process = self.startUc1()
        client = self.connect(process)
        firstValues, thirdValues = cubeValues(11), cubeValues(13, lines=2, samples=5)
        firstId, _ = self.sendCube(firstValues)
        client.waitFor(lambda c: self.statuses(c, "running"), "the first run")
        secondId, _ = self.sendCube(cubeValues(12))
        # Two cubes within one poll of the reader would leave only the third to the queue.
        self.waitUntil(lambda: any(f"Cube received: capture {secondId}" in line
                                   for line in self.report), "the second cube to be queued")
        thirdId, _ = self.sendCube(thirdValues)
        client.waitFor(lambda c: len(self.images(c)) == 10, "two results")
        images = self.images(client)
        self.assertWholeResult(images[:5], firstValues, firstId)
        self.assertWholeResult(images[5:], thirdValues, thirdId)
        (skipped,) = self.statuses(client, "skipped")
        self.assertEqual(skipped.metadata[CAPTURE_ID], secondId)
        self.assertEqual(skipped.metadata[WORK_ID], secondId)
        self.assertEqual(len(self.runs()), 2)
        messages = client.snapshot()
        self.assertLess(messages.index(skipped), messages.index(images[0]),
                        "the second was skipped while the first ran")

    def test_cubeOffTheGridIsRefusedAndTheNextRuns(self) -> None:
        process = self.startUc1()
        client = self.connect(process)
        values = cubeValues(9)
        offGrid = tuple(f"{400 + 5 * band:g}" for band in range(BANDS))
        offId, _ = self.sendCube(values, wavelengths=offGrid)
        client.waitFor(lambda c: self.statuses(c, "failed"), "the refusal")
        (refusal,) = self.statuses(client, "failed")
        self.assertEqual(refusal.metadata[CAPTURE_ID], offId)
        # Section 7: a refusal before a run starts has no run ID or duration.
        self.assertNotIn(RUN_ID, refusal.metadata)
        self.assertNotIn(RUN_SECONDS, refusal.metadata)
        self.assertIn("LCTF grid", refusal.metadata[REASON])
        rawId, _ = self.sendCube(cubeValues(10, dtype=numpy.uint16))
        client.waitFor(lambda c: len(self.statuses(c, "failed")) == 2, "the raw refusal")
        self.assertEqual(self.statuses(client, "failed")[1].metadata[REASON],
                         workCube.RAW_REFUSAL)
        floatId, _ = self.sendCube(cubeValues(14))
        client.waitFor(lambda c: len(self.images(c)) == 5, "the next cube's result")
        self.assertEqual(self.images(client)[0].metadata[CAPTURE_ID], floatId)
        self.assertEqual(len(self.runs()), 1)
        self.assertNotIn(rawId, {image.metadata[CAPTURE_ID] for image in self.images(client)})

    def test_cubeOverTheMeasuredSizeIsRefused(self) -> None:
        limit = uc1Run.Uc1SizeLimit(build=uc1Run.UC1_SIZE_LIMIT.build, maxPixels=11,
                                    measured="a test limit")
        with mock.patch.object(uc1Run, "UC1_SIZE_LIMIT", limit):
            process = self.startUc1()
            client = self.connect(process)
            self.sendCube(cubeValues(15))
            client.waitFor(lambda c: self.statuses(c, "failed"), "the refusal")
        (refusal,) = self.statuses(client, "failed")
        self.assertIn("a test limit", refusal.metadata[REASON])
        self.assertNotIn(RUN_ID, refusal.metadata)
        self.assertEqual(self.runs(), [])
        self.assertFalse((self.buildRoot / LOCK).exists())


class FailureTest(Uc1TestCase):

    def assertFailedWithoutImages(self, client, reasonPart: str) -> None:
        client.waitFor(lambda c: self.statuses(c, "failed"), "the failure")
        time.sleep(0.3)
        (failed,) = self.statuses(client, "failed")
        self.assertIn(reasonPart, failed.metadata[REASON])
        self.assertRegex(failed.metadata[RUN_ID], ID)
        self.assertIn(RUN_SECONDS, failed.metadata)
        self.assertEqual(self.images(client), [])
        self.assertEqual(self.statuses(client, "finished"), [])
        self.assertFalse((self.buildRoot / LOCK).exists())

    def test_cudaErrorIsAFailureWithoutImages(self) -> None:
        """Criterion 5: UC1 wrote its five images and exited 0, after a GPU error."""
        FakeUc1Process.environment.update(FAKE_UC1_MODE="cuda")
        process = self.startUc1()
        client = self.connect(process)
        self.sendCube(cubeValues(16))
        self.assertFailedWithoutImages(client, "Cuda Error: out of memory")

    def test_missingImageIsAFailureWithoutImages(self) -> None:
        FakeUc1Process.environment.update(FAKE_UC1_MODE="missing")
        process = self.startUc1()
        client = self.connect(process)
        self.sendCube(cubeValues(17))
        self.assertFailedWithoutImages(client, "knn.bmp")


class StopTest(Uc1TestCase):

    def test_timeoutKillsTheRunAndReleasesTheLock(self) -> None:
        FakeUc1Process.environment.update(FAKE_UC1_MODE="sleep", FAKE_UC1_SLEEP="60")
        process = self.startUc1(timeoutSec=1.0)
        client = self.connect(process)
        self.sendCube(cubeValues(18))
        client.waitFor(lambda c: self.statuses(c, "failed"), "the timeout")
        (failed,) = self.statuses(client, "failed")
        self.assertIn("timed out", failed.metadata[REASON])
        ((pid, _folder),) = self.runs()
        self.assertFalse(support.processAlive(int(pid)))
        self.assertFalse((self.buildRoot / LOCK).exists())

    def test_stopKillsTheRunAndReleasesTheLock(self) -> None:
        FakeUc1Process.environment.update(FAKE_UC1_MODE="sleep", FAKE_UC1_SLEEP="60")
        process = self.startUc1()
        client = self.connect(process)
        self.sendCube(cubeValues(19))
        client.waitFor(lambda c: self.statuses(c, "running"), "the run")
        self.waitUntil(lambda: self.runs(), "the fake UC1 to start")
        ((pid, _folder),) = self.runs()
        # The lock names this process and the program it started.
        record = uc1Run.readLockRecord(self.buildRoot / LOCK)
        self.assertEqual(record["owner"], str(os.getpid()))
        self.assertEqual(record["program"], str(FakeUc1Process.pids[0]))
        self.assertTrue(process.stop())
        self.assertFalse(support.processAlive(int(pid)))
        self.assertFalse((self.buildRoot / LOCK).exists())
        self.assertFalse(any((self.workRoot / "received-from-app").glob("*")))

    def test_secondProcessOnTheWorkRootIsRefused(self) -> None:
        self.startUc1()
        with self.assertRaises(uc1.worker.WorkRootRefusedError) as raised:
            self.newUc1().start()
        self.assertIn("Another UC1 process", str(raised.exception))
        inside = support.REPOSITORY_ROOT / "input" / f"uc1-process-test-{uuid.uuid4().hex}"
        with self.assertRaises(uc1.worker.WorkRootRefusedError) as raised:
            self.newUc1(workRoot=inside).start()
        self.assertIn("never writes in input/", str(raised.exception))
        self.assertFalse(inside.exists())

    def test_uc2OnUc1sWorkRootIsRefused(self) -> None:
        """Both write received-from-app in their work root, so one root has one process of either."""
        FakeUc1Process.environment.update(FAKE_UC1_MODE="sleep", FAKE_UC1_SLEEP="2")
        process = self.startUc1()
        client = self.connect(process)
        values = cubeValues(23)
        captureId, _ = self.sendCube(values)
        client.waitFor(lambda c: self.statuses(c, "running"), "the run")
        written = sorted((self.workRoot / "received-from-app").glob("*"))
        self.assertEqual(len(written), 2)

        def newUc2():
            other = uc2.Uc2Process(uc2.Uc2Settings(
                distributorPort=support.freeBasePort(), resultPort=0,
                buildRoot=self.root / "build" / "uc2", workRoot=self.workRoot),
                report=lambda line: None)
            self.addCleanup(other.stop)
            return other

        refused = newUc2()
        with self.assertRaises(uc2.WorkRootRefusedError):
            refused.start()
        # Stopping the refused one deletes nothing of UC1's.
        self.assertTrue(refused.stop())
        self.assertEqual(sorted((self.workRoot / "received-from-app").glob("*")), written)
        client.waitFor(lambda c: len(self.images(c)) == 5, "the five images")
        self.assertWholeResult(self.images(client), values, captureId)
        # Once UC1 has stopped, the folder is free, and is then UC2's alone.
        self.assertTrue(process.stop())
        newUc2().start()
        with self.assertRaises(uc1.worker.WorkRootRefusedError):
            self.newUc1().start()


class LatencyCheckTest(unittest.TestCase):

    def test_missingLastBandMarkerFailsTheCheck(self) -> None:
        """check_uc1_process.py cannot pass without the latency the card asks for."""
        whole = (10.0, "[stand-in] HsCube: sent 109 of 109 bands")
        partial = (11.0, "[stand-in] HsCube: sent 40 of 109 bands")
        for lines, seconds in (([], None), ([partial], None), ([whole], 2.5),
                               ([whole, partial], 2.5)):
            with self.subTest(lines=lines):
                failures: list = []
                self.assertEqual(
                    check_uc1_process.latencyFromLastBand(lines, 12.5, failures), seconds)
                self.assertEqual(len(failures), 0 if seconds is not None else 1)


class HashTest(unittest.TestCase):

    def test_hashesAreOfTheBytesDecoded(self) -> None:
        """Each image's SHA-256 is that of the bytes decoded, not of the file read again later."""
        first, second = expectedImages(cubeValues(20)), expectedImages(cubeValues(21))
        with tempfile.TemporaryDirectory() as folder:
            build = uc1Run.Uc1Build(Path(folder))
            case = SimpleNamespace(name="received-from-app", lines=3, samples=4)
            output = build.caseOutputDirectory(case.name)
            output.mkdir(parents=True)
            for fileName, image in zip(OUTPUT_FILES, first, strict=True):
                (output / fileName).write_bytes(bmpBytes(image))
            originalDecode = uc1Run.decodeUc1Bmp
            decoded = []

            def decodeWhileReplaced(data, samples, lines):
                decoded.append(bytes(data))
                # As if another run wrote every file again meanwhile.
                for fileName, image in zip(OUTPUT_FILES, second, strict=True):
                    (output / fileName).write_bytes(bmpBytes(image))
                return originalDecode(data, samples, lines)

            hashes = {}
            with mock.patch.object(uc1Run, "decodeUc1Bmp", decodeWhileReplaced):
                outputs = uc1Run.collectOutputs(build, case, 0.0, hashes)
            onDiskNow = (output / OUTPUT_FILES[0]).read_bytes()
        self.assertEqual(len(decoded), len(OUTPUT_FILES))
        for fileName, data in zip(OUTPUT_FILES, decoded, strict=True):
            self.assertEqual(hashes[fileName], hashlib.sha256(data).hexdigest().upper())
            numpy.testing.assert_array_equal(outputs[fileName], originalDecode(data, 4, 3))
        # The first image: its hash and pixels are of the file as read, not as it is now.
        self.assertEqual(decoded[0], bmpBytes(first[0]))
        self.assertNotEqual(hashes[OUTPUT_FILES[0]],
                            hashlib.sha256(onDiskNow).hexdigest().upper())
        numpy.testing.assert_array_equal(outputs[OUTPUT_FILES[0]], first[0])


class CommandLineStopTest(Uc1TestCase):
    """How run-separated-session.ps1 stops the UC1 process: its standard input closes."""

    def test_closedStandardInputEndsTheRunAndCleansUp(self) -> None:
        environment = dict(os.environ, FAKE_UC1_MODE="sleep", FAKE_UC1_SLEEP="60",
                           FAKE_UC1_LOG=str(self.log), PYTHONUNBUFFERED="1")
        command = [sys.executable, str(FAKE_UC1), "--uc1-process",
                   "--distributor-port", str(self.sender.port), "--result-port", "0",
                   "--build-root", str(self.buildRoot), "--work-root", str(self.workRoot),
                   "--stop-on-stdin-close"]
        process = subprocess.Popen(command, cwd=FAKE_UC1.parents[1], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                   env=environment)
        self.addCleanup(process.stdout.close)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        lines: list = []
        threading.Thread(target=lambda: lines.extend(process.stdout), daemon=True).start()
        self.report = lines
        self.waitUntil(lambda: any(line.startswith("[uc1] ready") for line in list(lines)),
                       "ready")
        self.sendCube(cubeValues(22))
        self.waitUntil(lambda: self.runs(), "the fake UC1 to start")
        ((pid, _folder),) = self.runs()
        process.stdin.close()
        self.assertEqual(process.wait(30), 0, "".join(lines))
        text = "".join(lines)
        self.assertIn("[uc1] Standard input closed: stopping.", text)
        self.assertIn("[uc1] stopped.", text)
        self.assertFalse(support.processAlive(int(pid)))
        self.assertFalse((self.buildRoot / LOCK).exists())
        self.assertFalse(any((self.workRoot / "received-from-app").glob("*")))


@unittest.skipUnless(os.name == "nt", "processes are named by ID and creation time on Windows")
class BuildLockRecoveryTest(unittest.TestCase):
    """`reclaimLock` on UC1's build: a lock left by a killed run goes, through the command line."""

    def test_commandLineReclaimsALockOfAnEndedOwner(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            build = uc1Run.Uc1Build(Path(folder) / "UC1")
            build.sourceDirectory.mkdir(parents=True)
            script = ("import os, sys; from stratum_processing.shared import uc1Run; "
                      "uc1Run.Uc1Build(sys.argv[1]).acquireLock(); print(os.getpid())")
            done = subprocess.run([sys.executable, "-c", script, str(build.root)],
                                  cwd=support.PROCESSING_ROOT, capture_output=True, text=True,
                                  check=True)
            owner = int(done.stdout.strip())
            self.assertTrue(build.lockPath.exists())
            refused = subprocess.run(
                [sys.executable, "-m", "stratum_processing.uc1", "--reclaim-build-lock",
                 "--build-root", str(build.root), "--lock-owner", str(owner + 4)],
                cwd=support.PROCESSING_ROOT, capture_output=True, text=True)
            self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
            self.assertTrue(build.lockPath.exists())
            reclaimed = subprocess.run(
                [sys.executable, "-m", "stratum_processing.uc1", "--reclaim-build-lock",
                 "--build-root", str(build.root), "--lock-owner", str(owner)],
                cwd=support.PROCESSING_ROOT, capture_output=True, text=True)
            self.assertEqual(reclaimed.returncode, 0, reclaimed.stdout + reclaimed.stderr)
            self.assertIn("[uc1]", reclaimed.stdout)
            self.assertIn("no UC1 runs: it is deleted", reclaimed.stdout)
            self.assertFalse(build.lockPath.exists())


SESSION_SCRIPT = support.REPOSITORY_ROOT / "scripts" / "development" / "run-separated-session.ps1"
SESSION_SHELL = shutil.which("pwsh") or shutil.which("powershell")


@unittest.skipUnless(os.name == "nt" and SESSION_SHELL, "needs Windows PowerShell or pwsh")
class SessionStopTest(Uc1TestCase):
    """run-separated-session.ps1 ending in the middle of a UC1 run (criterion 7).

    The session is run with -RealApp against a test sender on a free port and
    -NoUc2; the distributor's UC1 port is a free one, and the UC1 process is
    fake_uc1.py --uc1-process with this test's build, work root and log. The
    distributor is killed once the fake program runs, which ends the session
    as Ctrl+C does. With `killUc1First`, the UC1 process is killed before it,
    and the session has to go on (requirement 3). With `uc2StopSec`, UC2 runs
    too, as fake_uc2.py --uc2-process on a build that does not exist, and
    `uc1Gone` says when UC1's program ended and whether UC2 still ran.
    """

    def runSession(self, *, ignoreStdin: bool, killUc1First: bool = False, uc1StopSec: int = 3,
                   uc2StopSec: int | None = None) -> list:
        distributorUc1Port = support.freeBasePort()
        # A port of its own draw: the system soon gives the one after UC1's to a
        # socket that asks for any.
        distributorUc2Port = 0 if uc2StopSec is None else support.freeBasePort()

        def listed(*items) -> str:
            return ",".join("'" + str(item).replace("'", "''") + "'" for item in items)

        distributorArguments = listed("--slicer-port", 0, "--uc1-port", distributorUc1Port,
                                      "--uc2-port", distributorUc2Port)
        uc1Command = listed(str(Path("tests") / FAKE_UC1.name), "--uc1-process",
                            "--distributor-port", distributorUc1Port, "--result-port", 0,
                            "--build-root", self.buildRoot, "--work-root", self.workRoot)
        uc2Options = "-NoUc2"
        if uc2StopSec is not None:
            uc2Command = listed(str(Path("tests") / FAKE_UC2.name), "--uc2-process",
                                "--distributor-port", distributorUc2Port, "--result-port", 0,
                                "--build-root", self.root / "build" / "uc2",
                                "--work-root", self.root / "build" / "uc2-process")
            uc2Options = f"-Uc2StopSec {uc2StopSec} -Uc2Command {uc2Command}"
        command = (f"& {listed(SESSION_SCRIPT)} -RealApp -AppPort {self.sender.port} {uc2Options} "
                   f"-Uc1StopSec {uc1StopSec} -DistributorArguments {distributorArguments} "
                   f"-Uc1Command {uc1Command}; exit $LASTEXITCODE")
        environment = dict(os.environ, FAKE_UC1_MODE="sleep", FAKE_UC1_SLEEP="120",
                           FAKE_UC1_LOG=str(self.log), PYTHONUNBUFFERED="1")
        if ignoreStdin:
            environment.update(FAKE_UC1_IGNORE_STDIN="1", FAKE_UC2_IGNORE_STDIN="1")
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
                           or any(line.startswith("[uc1] ready") for line in list(lines)),
                           "the UC1 process to start")
            self.assertIsNone(session.poll(), "".join(lines))
            if uc2StopSec is None:
                self.assertFalse(any(line.startswith("[uc2]") for line in list(lines)),
                                 "-NoUc2 started UC2")
            else:
                self.waitUntil(lambda: any(line.startswith("[uc2] ready") for line in list(lines)),
                               "the UC2 process to start")
            self.sender.send(*(support.packedBand(cubeValues(26), band + 1)
                               for band in range(BANDS)))
            self.waitUntil(lambda: self.runs(), "the fake program to start")

            def startedPid(label: str) -> str:
                (processId,) = {match.group(1) for match in (
                    re.search(rf"Started the {label}, PID (\d+)", line) for line in list(lines))
                    if match}
                return processId

            def kill(label: str) -> None:
                subprocess.run(["taskkill", "/PID", startedPid(label), "/T", "/F"],
                               capture_output=True)

            if killUc1First:
                # UC1 before its program, which `taskkill /T` may end first: UC1
                # would see that and release the lock itself.
                owner = int(uc1Run.readLockRecord(self.buildRoot / LOCK)["owner"])
                ((program, _folder),) = self.runs()
                os.kill(owner, signal.SIGTERM)
                os.kill(int(program), signal.SIGTERM)
                self.waitUntil(lambda: session.poll() is not None
                               or any("it is deleted" in line for line in list(lines)),
                               "the session to reclaim UC1's lock")
                time.sleep(1.0)
                self.assertIsNone(session.poll(), "".join(lines))
                self.assertFalse((self.buildRoot / LOCK).exists(), "".join(lines))
            kill("distributor")
            if uc2StopSec is not None:
                self.waitUntil(lambda: any("Asking the uc2 to stop" in line
                                           for line in list(lines)), "the session's stop")
                asked = time.monotonic()
                ((program, _folder),) = self.runs()
                self.waitUntil(lambda: not support.processAlive(int(program)),
                               "UC1's program to end", timeoutSec=60)
                self.uc1Gone = (time.monotonic() - asked,
                                support.processAlive(int(startedPid("uc2"))))
            session.wait(60)
        finally:
            if session.poll() is None:
                subprocess.run(["taskkill", "/PID", str(session.pid), "/T", "/F"],
                               capture_output=True)
                session.wait(30)
            reader.join(10)
            session.stdout.close()
        return lines

    def assertClean(self, lines) -> None:
        text = "".join(lines)
        ((pid, _folder),) = self.runs()
        self.assertFalse(support.processAlive(int(pid)), text)
        self.assertFalse((self.buildRoot / LOCK).exists(), text)

    def test_sessionStopsUc1InTheMiddleOfARun(self) -> None:
        lines = self.runSession(ignoreStdin=False)
        text = "".join(lines)
        self.assertIn("[session] Asking the uc1 to stop.", text)
        self.assertIn("[uc1] Standard input closed: stopping.", text)
        self.assertIn("[session] The uc1 stopped by itself with exit code 0.", text)
        self.assertNotIn("reclaiming", text)
        self.assertFalse(any((self.workRoot / "received-from-app").glob("*")), text)
        self.assertClean(lines)

    def test_sessionGoesOnWithoutAUc1ThatDied(self) -> None:
        lines = self.runSession(ignoreStdin=False, killUc1First=True)
        text = "".join(lines)
        self.assertIn("[session] WARNING: the uc1 ended with exit code", text)
        self.assertIn("The distributor ended with exit code", text)
        self.assertEqual(text.count("reclaiming the build lock"), 1, text)
        self.assertClean(lines)

    def test_sessionKillsEachWorkerAtItsOwnDeadline(self) -> None:
        """Both ignore the request to stop: UC1 is killed after 1 s, and UC2 keeps its 12 s."""
        lines = self.runSession(ignoreStdin=True, uc1StopSec=1, uc2StopSec=12)
        text = "".join(lines)
        seconds, uc2Alive = self.uc1Gone
        self.assertLess(seconds, 8.0, text)
        self.assertTrue(uc2Alive, text)
        self.assertIn("the uc1 did not stop within 1 s; it is killed", text)
        self.assertIn("the uc2 did not stop within 12 s; it is killed", text)
        self.assertNotIn("still running after the stop", text)
        self.assertClean(lines)

    def test_sessionReclaimsTheLockOfAKilledUc1(self) -> None:
        lines = self.runSession(ignoreStdin=True)
        text = "".join(lines)
        self.assertIn("did not stop within 3 s; it is killed", text)
        self.assertIn("reclaiming the build lock", text)
        self.assertIn("no UC1 runs: it is deleted", text)
        self.assertClean(lines)
