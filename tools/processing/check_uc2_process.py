"""Check the UC2 process on a recorded capture with the real UC2 build (SLIA-048 criterion 1).

The whole separated path, with nothing in place of a real part: the stand-in
sends the capture's calibrated cube once, the distributor gives it a capture
ID, the UC2 process runs the staged `uc2_bvmap.exe` on it, and SLIAFlow's own
result reader (`SLIAFlowResults.ResultLinkReader`, the reader Slicer uses)
receives the map. The script exits 0 only when:

- the process received the cube under the distributor's capture ID and ran UC2
  once;
- the PNG UC2 wrote has the SHA-256 the build wrote on 2026-10-07
  (`RECORDED_PNG_SHA256` in scripts/development/check-uc2.py), for S-N-002-04;
- the hash the process reported is that of the PNG;
- the map the reader received is, pixel for pixel, that PNG decoded.

That run-separated-session.ps1 stops the UC2 process cleanly in the middle
of a run is checked by the processing tests (`test_uc2.SessionStopTest`),
with placeholder cubes and a fake UC2 on free ports.

That the same pixels reach a Slicer volume is checked in Slicer (manual step 4
of SLIA-048). Usage, from tools/processing:

    ..\\..\\.venv\\Scripts\\python.exe check_uc2_process.py [capture]

Everything it writes is under build/. Prototype software, not clinically validated.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy

from stratum_processing import distributor, protocol, uc2
from stratum_processing.shared import REPOSITORY_ROOT, results

# scripts/development/check-uc2.py: UC2's map of S-N-002-04, 2026-10-07.
RECORDED_PNG_SHA256 = {"S-N-002-04": "605BF532810C85DC8752CB437E842CB1DC044225976CABF3EECC9FE7899E4CCD"}
WAIT_SEC = 180.0
STAND_IN_READY = "[stand-in] ready. Press Ctrl+C to stop."


def freePort() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def startStandIn(header: Path) -> tuple:
    for _attempt in range(3):
        basePort = freePort()
        lines: list = []
        process = subprocess.Popen(
            [sys.executable, "-m", "stratum_sim.iuma_app_standin", "--cube", str(header),
             "--base-port", str(basePort), "--band-interval", "0", "--cube-count", "1"],
            cwd=REPOSITORY_ROOT / "tools" / "simulators", stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, env=dict(os.environ, PYTHONUNBUFFERED="1"))
        threading.Thread(target=lambda p=process, out=lines: out.extend(p.stdout),
                         daemon=True).start()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and process.poll() is None:
            if any(line.strip() == STAND_IN_READY for line in list(lines)):
                return process, basePort + 2
            time.sleep(0.05)
        process.kill()
        process.wait()
    raise SystemExit(f"The stand-in did not start:\n{''.join(lines)}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("capture", nargs="?", default="S-N-002-04")
    arguments = parser.parse_args(argv)
    header = (REPOSITORY_ROOT / "input" / arguments.capture / arguments.capture
              / "LCTF_Calibrated_Cube_Single.hdr")
    if not header.is_file():
        print(f"ERROR: {header} is missing.")
        return 1
    report: list = []

    def log(source: str):
        def write(line: str) -> None:
            report.append(line)
            print(f"[{source}] {line}", flush=True)
        return write

    standIn, cubePort = startStandIn(header)
    running = distributor.Distributor(distributor.DistributorSettings(
        appPort=cubePort, slicerPort=0, uc1Port=0, uc2Port=0), report=log("distributor"))
    process = reader = None
    failures: list = []
    try:
        running.start()
        process = uc2.Uc2Process(uc2.Uc2Settings(
            distributorPort=running.links[protocol.UC2].port, resultPort=0), report=log("uc2"))
        process.start()
        reader = results.ResultLinkReader("127.0.0.1", process.resultPort)
        reader.start()
        outcome = None
        deadline = time.monotonic() + WAIT_SEC
        while outcome is None and time.monotonic() < deadline:
            for event in reader.poll().events:
                if isinstance(event, results.WorkerOutcome):
                    outcome = event
            time.sleep(0.05)
        if outcome is None:
            print("ERROR: no outcome from the UC2 process.")
            return 1
        if not outcome.succeeded:
            print(f"ERROR: UC2 failed: {outcome.reason}")
            return 1
        (image,) = outcome.images
        printed = re.findall(r"capture ID ([0-9a-f]{32})", "\n".join(report))
        if printed[:1] != [image.captureId]:
            failures.append(f"the map's capture ID {image.captureId} is not the distributor's "
                            f"{printed[:1]}")
        runs = [line for line in report if line.startswith("Running UC2 on capture")]
        if len(runs) != 1:
            failures.append(f"{len(runs)} runs, not 1")
        png = REPOSITORY_ROOT / "build" / "uc2" / "run" / image.outputFile
        digest = hashlib.sha256(png.read_bytes()).hexdigest().upper()
        expected = RECORDED_PNG_SHA256.get(arguments.capture)
        if expected is None:
            print(f"{png.name}: SHA-256 {digest} (no recorded hash for {arguments.capture})")
        elif digest != expected:
            failures.append(f"{png.name} is {digest[:8]}..., the build wrote {expected[:8]}... "
                            "on 2026-10-07")
        else:
            print(f"{png.name}: SHA-256 {digest}, the one recorded on 2026-10-07")
        data = png.read_bytes()
        reported = [line for line in report if line.startswith(f"Map {png.name}")]
        if not reported or not reported[-1].endswith(f"SHA-256 {digest}."):
            failures.append(f"the process reported {reported[-1:]} for {png.name}, whose "
                            f"SHA-256 is {digest}")
        decoded = uc2.decodePngWithOpenCv(data, png.name)
        if not numpy.array_equal(image.pixels, decoded):
            differing = int(numpy.count_nonzero(numpy.any(image.pixels != decoded, axis=-1)))
            failures.append(f"{differing} received pixel(s) differ from {png.name}")
        else:
            lines, samples = image.pixels.shape[:2]
            print(f"The map received, {samples} x {lines}, equals {png.name} pixel for pixel; "
                  f"capture {image.captureId}, run {image.runId}.")
    finally:
        if reader is not None:
            reader.stop()
        if process is not None:
            process.stop()
        running.stop()
        standIn.kill()
        standIn.wait()
    for failure in failures:
        print(f"FAILED: {failure}")
    print("passed." if not failures else "failed.")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
