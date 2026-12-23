"""Check the UC1 process on a recorded capture with the real UC1 build (SLIA-049 criterion 1).

Two parts, with nothing in place of a real part:

1. Direct runs. SLIAFlow's own `Uc1Run`, the run Capture starts inside Slicer,
   started with `subprocess` instead of Qt, runs the staged
   `stratum.opt.intermediate.exe` six times on the capture's calibrated cube.
   - `pca.bmp`, `svm.bmp` and `knn.bmp` must have, in every run, the SHA-256 the
     build wrote on 2026-10-07 (`RECORDED_SHA256` in
     scripts/development/check-uc1.py), for S-N-002-04.
   - `kmeans.bmp` and `imageRGB.bmp` vary from run to run (K-means). Their limit
     is fixed by SLIA-050's method: the largest share of differing pixels among
     the ten pairs of the first five runs, times two, and never less than
     0.010 % (`kmeans.bmp`) and 0.002 % (`imageRGB.bmp`). The sixth run must be
     within it against each of the five, or the method is wrong.
2. The separated run, each part in a process of its own as in a session, so
   that its times are a session's. The stand-in sends the cube once, the
   distributor gives it a capture ID, the UC1 process runs the same build on
   it, and SLIAFlow's own result reader (`SLIAFlowResults.ResultLinkReader`,
   the reader Slicer uses) receives its five images. It must:
   - receive the cube under the distributor's capture ID and run UC1 once;
   - write a `raw.dat` byte for byte the direct runs' (the mapped cube);
   - send, pixel for pixel, the five BMPs that run wrote, decoded as Slicer
     decodes them, with the SHA-256 it printed being that of each file;
   - give `pca.bmp`, `svm.bmp` and `knn.bmp` the recorded SHA-256, and
     `kmeans.bmp` and `imageRGB.bmp` within the limit against each direct run.

It prints the time from the stand-in's last band to the five images received,
each direct run's time, and the UC1 process's own peak memory. Slicer and UC2 do
not read the cube here. Manual step 12 of SLIA-049 measures Slicer and each
process of a session.

That run-separated-session.ps1 stops the UC1 process cleanly in the middle of a
run is checked by the processing tests (`test_uc1.SessionStopTest`), with
placeholder cubes and a fake UC1 on free ports. That the same pixels reach
Slicer's volumes is checked in Slicer (manual step 4 of SLIA-049). Usage, from
tools/processing:

    ..\\..\\.venv\\Scripts\\python.exe check_uc1_process.py [capture]

Everything it writes is under build/. Prototype software, not clinically validated.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import itertools
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy

from stratum_processing.child_process import PopenProcess
from stratum_processing.shared import (
    REPOSITORY_ROOT,
    results,
    uc1Input,
    uc1Run,
    workCube,
)

# Registered by `shared`, so loaded after it.
calibratedCube = importlib.import_module("SLIAFlowLib.SLIAFlowCalibratedCube")
decodeUc1Bmp = importlib.import_module("SLIAFlowLib.SLIAFlowBmpReader").decodeUc1Bmp

# scripts/development/check-uc1.py: UC1's images of S-N-002-04, 2026-10-07.
RECORDED_SHA256 = {"S-N-002-04": {
    "pca.bmp": "B4F62BFB71B450F5EC8C6B2C0EE5AE038E769F59D47E9455482DEE487F0432CC",
    "svm.bmp": "C0A5EB4A29A556FFBAAC6D06BB318D7E61099FB67755878512347CA06BF07464",
    "knn.bmp": "C9769B093EB99FDC2C969CC27D0BA830C0DA96CCE1DB6079BF4DFA7B7F40CD66",
}}
KMEANS_OUTPUTS = ("kmeans.bmp", "imageRGB.bmp")
# SLIA-050's floors, as shares of the image's pixels.
LIMIT_FLOORS = {"kmeans.bmp": 0.00010, "imageRGB.bmp": 0.00002}
LIMIT_RUNS = 5
WAIT_SEC = 300.0
STAND_IN_READY = "[stand-in] ready. Press Ctrl+C to stop."
LAST_BAND_LINE = re.compile(r"HsCube: sent (\d+) of (\d+) bands")


def freePort() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def startStandIn(header: Path) -> tuple:
    """The stand-in, its HS Cube port, and its lines with the time each was read."""
    for _attempt in range(3):
        basePort = freePort()
        lines: list = []
        process = subprocess.Popen(
            [sys.executable, "-m", "stratum_sim.iuma_app_standin", "--cube", str(header),
             "--base-port", str(basePort), "--band-interval", "0", "--cube-count", "1"],
            cwd=REPOSITORY_ROOT / "tools" / "simulators", stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, env=dict(os.environ, PYTHONUNBUFFERED="1"))

        def follow(p=process, out=lines) -> None:
            for line in p.stdout:
                out.append((time.monotonic(), line.rstrip("\n")))

        threading.Thread(target=follow, daemon=True).start()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and process.poll() is None:
            if any(line.strip() == STAND_IN_READY for _time, line in list(lines)):
                return process, basePort + 2, lines
            time.sleep(0.05)
        process.kill()
        process.wait()
    raise SystemExit("The stand-in did not start:\n" + "\n".join(line for _t, line in lines))


class LabelledProcess:
    """One process of the session, run as run-separated-session.ps1 runs it.

    Its lines are kept without their label, and shown with it.
    """

    def __init__(self, label: str, *arguments: str) -> None:
        self.lines: list = []
        self._prefix = f"[{label}] "
        self._process = subprocess.Popen(
            [sys.executable, "-m", f"stratum_processing.{label}", *arguments],
            cwd=REPOSITORY_ROOT / "tools" / "processing", stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            env=dict(os.environ, PYTHONUNBUFFERED="1"))
        self._reader = threading.Thread(target=self._follow, daemon=True)
        self._reader.start()

    def _follow(self) -> None:
        for line in self._process.stdout:
            print(line, end="", flush=True)
            self.lines.append(line.rstrip("\n").removeprefix(self._prefix))

    def servedPort(self, consumer: str) -> int:
        """The port it says it serves `consumer` on, once it says it is ready."""
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and self._process.poll() is None:
            if any(line.startswith("ready.") for line in list(self.lines)):
                for line in list(self.lines):
                    served = re.match(rf"Serving {consumer} on [\d.]+:(\d+)\.", line)
                    if served:
                        return int(served.group(1))
            time.sleep(0.05)
        raise SystemExit(f"ERROR: {self._prefix}did not start.")

    def stop(self) -> int | None:
        """Close its standard input and wait for it to stop; its exit code, or None if killed."""
        self._process.stdin.close()
        try:
            code = self._process.wait(30)
        except subprocess.TimeoutExpired:
            code = None
            self.kill()
        self._reader.join(5)
        return code

    def kill(self) -> None:
        """End it and the interpreter its .venv launcher started, and nothing else."""
        if self._process.poll() is None:
            subprocess.run(["taskkill", "/PID", str(self._process.pid), "/T", "/F"],
                           capture_output=True)
            self._process.wait()


def differingShare(first: numpy.ndarray, second: numpy.ndarray) -> float:
    """The share of pixels whose colour differs between two images of one size."""
    return float(numpy.count_nonzero(numpy.any(first != second, axis=-1))) / (
        first.shape[0] * first.shape[1])


def directRun(build, cube) -> tuple:
    """One run as Capture starts it inside Slicer: (result, raw.dat SHA-256)."""
    case = uc1Input.describeUc1Input(cube, build.inputDirectory)
    uc1Run.assertUc1PathsFit(case)
    uc1Run.assertUc1SizeFits(build, case.name, case.samples, case.lines)
    done = threading.Event()
    outcome = {}

    def finished(result) -> None:
        outcome["result"] = result
        done.set()

    run = uc1Run.Uc1Run(build, case, finished, processType=PopenProcess)
    run.start()
    if not done.wait(WAIT_SEC):
        run.cancel()
        raise SystemExit("ERROR: a direct run did not finish.")
    result = outcome["result"]
    if not result.success:
        raise SystemExit(f"ERROR: a direct run failed: {result.message}")
    raw = case.folder / uc1Input.INPUT_DATA_FILE_NAME
    return result, hashlib.sha256(raw.read_bytes()).hexdigest().upper()


def checkRecorded(label: str, hashes: dict, recorded: dict | None, failures: list) -> None:
    for fileName, expected in (recorded or {}).items():
        if hashes[fileName].upper() != expected:
            failures.append(f"{label}: {fileName} is {hashes[fileName][:8]}..., the build wrote "
                            f"{expected[:8]}... on 2026-10-07")


def latencyFromLastBand(standInLines, receivedAt: float, failures: list) -> float | None:
    """Seconds from the stand-in's last whole cube to `receivedAt`; without its line, a failure."""
    stamps = []
    for stamp, line in standInLines:
        sent = LAST_BAND_LINE.search(line)
        if sent and sent.group(1) == sent.group(2):
            stamps.append(stamp)
    if not stamps:
        failures.append("the stand-in never said it had sent every band, so the time from its "
                        "last band to the five images was not measured")
        return None
    return receivedAt - stamps[-1]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("capture", nargs="?", default="S-N-002-04")
    arguments = parser.parse_args(argv)
    header = (REPOSITORY_ROOT / "input" / arguments.capture / arguments.capture
              / "LCTF_Calibrated_Cube_Single.hdr")
    if not header.is_file():
        print(f"ERROR: {header} is missing.")
        return 1
    recorded = RECORDED_SHA256.get(arguments.capture)
    if recorded is None:
        print(f"No recorded hashes for {arguments.capture}: pca, svm and knn are compared "
              "between runs only.")
    build = uc1Run.Uc1Build.forRepository(REPOSITORY_ROOT)
    cube = calibratedCube.loadCalibratedCube(header)
    failures: list = []

    # 1. Direct runs, and the limit.
    direct = []
    rawHashes = set()
    for number in range(1, LIMIT_RUNS + 2):
        result, rawHash = directRun(build, cube)
        direct.append(result)
        rawHashes.add(rawHash)
        print(f"Direct run {number}: {result.elapsedSec:.2f} s; raw.dat SHA-256 {rawHash}.")
        checkRecorded(f"direct run {number}", result.outputSha256, recorded, failures)
        if recorded is None and number > 1:
            for fileName in ("pca.bmp", "svm.bmp", "knn.bmp"):
                if result.outputSha256[fileName] != direct[0].outputSha256[fileName]:
                    failures.append(f"direct run {number}: {fileName} differs from run 1")
    if len(rawHashes) != 1:
        failures.append(f"the direct runs wrote {len(rawHashes)} different raw.dat files")
    rawHash = next(iter(rawHashes))
    limits = {}
    for fileName in KMEANS_OUTPUTS:
        shares = [differingShare(first.outputs[fileName], second.outputs[fileName])
                  for first, second in itertools.combinations(direct[:LIMIT_RUNS], 2)]
        limits[fileName] = max(2 * max(shares), LIMIT_FLOORS[fileName])
        sixth = [differingShare(direct[LIMIT_RUNS].outputs[fileName], run.outputs[fileName])
                 for run in direct[:LIMIT_RUNS]]
        print(f"{fileName}: largest share among the {len(shares)} pairs {max(shares):.6%}; "
              f"limit {limits[fileName]:.6%}; sixth run against the five, largest "
              f"{max(sixth):.6%}.")
        if max(sixth) > limits[fileName]:
            failures.append(f"the sixth direct run's {fileName} differs from a run of the five in "
                            f"{max(sixth):.6%} of pixels, over the limit {limits[fileName]:.6%}: "
                            "the method is wrong")

    # 2. The separated run.
    standIn, cubePort, standInLines = startStandIn(header)
    running = process = reader = None
    try:
        running = LabelledProcess("distributor", "--app-port", str(cubePort), "--slicer-port", "0",
                                  "--uc1-port", "0", "--uc2-port", "0")
        process = LabelledProcess("uc1", "--distributor-port", str(running.servedPort("UC1")),
                                  "--result-port", "0", "--stop-on-stdin-close")
        reader = results.ResultLinkReader(
            "127.0.0.1", process.servedPort("Slicer"), statusDevice=results.UC1_STATUS_DEVICE,
            resultDevice=results.UC1_RESULT_DEVICE, validateBundle=results.uc1BundleRefusal)
        reader.start()
        outcome = None
        receivedAt = None
        deadline = time.monotonic() + WAIT_SEC
        while outcome is None and time.monotonic() < deadline:
            for event in reader.poll().events:
                if isinstance(event, results.WorkerOutcome):
                    outcome, receivedAt = event, time.monotonic()
            time.sleep(0.02)
        if outcome is None:
            print("ERROR: no outcome from the UC1 process.")
            return 1
        if not outcome.succeeded:
            print(f"ERROR: UC1 failed: {outcome.reason}")
            return 1
        latency = latencyFromLastBand(list(standInLines), receivedAt, failures)
        if latency is not None:
            print(f"From the stand-in's last band to the five images received: {latency:.2f} s.")
        printed = re.findall(r"capture ID ([0-9a-f]{32})", "\n".join(running.lines))
        if printed[:1] != [outcome.captureId]:
            failures.append(f"the result's capture ID {outcome.captureId} is not the "
                            f"distributor's {printed[:1]}")
        runs = [line for line in process.lines if line.startswith("Running UC1 on capture")]
        if len(runs) != 1:
            failures.append(f"{len(runs)} runs, not 1")
        caseName = workCube.WORK_CUBE_NAME
        separatedRaw = build.inputDirectory / caseName / uc1Input.INPUT_DATA_FILE_NAME
        separatedRawHash = hashlib.sha256(separatedRaw.read_bytes()).hexdigest().upper()
        if separatedRawHash != rawHash:
            failures.append(f"the separated run's raw.dat is {separatedRawHash[:8]}..., the "
                            f"direct runs' {rawHash[:8]}...")
        else:
            print(f"raw.dat of the separated run equals the direct runs': SHA-256 {rawHash}.")
        hashes = {}
        allEqual = True
        lines, samples = outcome.images[0].pixels.shape[:2]
        for image in outcome.images:
            path = build.caseOutputDirectory(caseName) / image.outputFile
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest().upper()
            hashes[image.outputFile] = digest
            said = [line for line in process.lines
                    if line.startswith(f"{image.outputFile} of capture {outcome.captureId}")]
            if not said or not said[-1].endswith(f"SHA-256 {digest}."):
                failures.append(f"the process reported {said[-1:]} for {image.outputFile}, whose "
                                f"SHA-256 is {digest}")
            decoded = decodeUc1Bmp(data, samples, lines)
            if not numpy.array_equal(image.pixels, decoded):
                allEqual = False
                differing = int(numpy.count_nonzero(numpy.any(image.pixels != decoded, axis=-1)))
                failures.append(f"{differing} received pixel(s) differ from {image.outputFile}")
        print(f"The five images received, {samples} x {lines}, "
              f"{'equal' if allEqual else 'DO NOT equal'} the files that run wrote, pixel for "
              f"pixel; capture {outcome.captureId}, run {outcome.runId}.")
        checkRecorded("the separated run", hashes, recorded, failures)
        if recorded is None:
            for fileName in ("pca.bmp", "svm.bmp", "knn.bmp"):
                if hashes[fileName] != direct[0].outputSha256[fileName]:
                    failures.append(f"the separated run's {fileName} differs from direct run 1")
        received = {image.outputFile: image.pixels for image in outcome.images}
        for fileName in KMEANS_OUTPUTS:
            shares = [differingShare(received[fileName], run.outputs[fileName])
                      for run in direct[:LIMIT_RUNS]]
            print(f"{fileName} of the separated run against the five direct runs: largest "
                  f"{max(shares):.6%}, limit {limits[fileName]:.6%}.")
            if max(shares) > limits[fileName]:
                failures.append(f"the separated run's {fileName} differs from a direct run in "
                                f"{max(shares):.6%} of pixels, over {limits[fileName]:.6%}")
        runSeconds = outcome.status.runSeconds
        if runSeconds is not None:
            print(f"UC1's run in the UC1 process: {runSeconds:.2f} s; the direct runs: "
                  + ", ".join(f"{run.elapsedSec:.2f}" for run in direct) + " s.")
    finally:
        if reader is not None:
            reader.stop()
        if process is not None and process.stop() != 0:
            failures.append("the UC1 process did not stop cleanly")
        if running is not None:
            running.kill()
        standIn.kill()
        standIn.wait()
    for failure in failures:
        print(f"FAILED: {failure}")
    print("passed." if not failures else "failed.")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
