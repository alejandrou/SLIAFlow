"""A stand-in for `uc2_bvmap.exe` in the UC2 process's tests. It is not UC2.

Run as `python fake_uc2.py <folder>` in the run directory, as the process runs
UC2. Like UC2 with its patches, it reads `LCTF_Calibrated_Cube_Single.hdr` and
`.dat` from the folder and writes `<folder name>-BVMap.png` in the working
directory. Its map is not an enhancement: each pixel is bands 4, 16 and 50 of
the cube (UC2's fixed indices), times 8, as R, G and B, so a test can predict
it from the cube it sent.

What it does is chosen by environment variables, set by the test:

- `FAKE_UC2_MODE`: `map` (default), `sleep` (sleep `FAKE_UC2_SLEEP` seconds,
  then write the map), or `error` (print one of UC2's error lines, write
  nothing, exit 0, as UC2 does).
- `FAKE_UC2_LOG`: a file to which each run appends one line: its process ID
  and the folder it was given.

Run as `python tests/fake_uc2.py --uc2-process [UC2 process options]` from
tools/processing, it is the UC2 process itself (`stratum_processing.uc2`),
which runs this fake in place of `uc2_bvmap.exe`. The session tests in
test_uc2.py start it so through run-separated-session.ps1. With
`FAKE_UC2_IGNORE_STDIN` set, it does not stop when its standard input closes,
so the session has to kill it. `--uc2-app` in place of `--uc2-process` is the
UC2 app, the same process with its window (`stratum_processing.uc2_app`).
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import cv2
import numpy

UC2_BANDS = (4, 16, 50)
UC2_PROCESS_FLAG = "--uc2-process"
UC2_APP_FLAG = "--uc2-app"


def readCube(folder: Path) -> numpy.ndarray:
    header = (folder / "LCTF_Calibrated_Cube_Single.hdr").read_text(encoding="ascii")
    values = {}
    for line in header.splitlines():
        if "=" in line and "{" not in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    shape = (int(values["bands"]), int(values["lines"]), int(values["samples"]))
    return numpy.fromfile(folder / "LCTF_Calibrated_Cube_Single.dat", dtype="<f4").reshape(shape)


def runUc2Process(arguments, app: bool = False) -> int:
    """The UC2 process, or with `app` the UC2 app, starting this file in place of UC2's program."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    # First: `stratum_processing` puts tools/simulators, which has a `tests` too, on the path.
    from tests import support  # noqa: I001
    from stratum_processing import child_process, uc2, worker

    class FakeProgram(child_process.PopenProcess):
        def start(self, program, programArguments, workingDirectory, environment=None) -> None:
            super().start(sys.executable, [str(Path(__file__).resolve()), *programArguments],
                          workingDirectory, environment)

    if os.environ.get("FAKE_UC2_IGNORE_STDIN"):
        worker._watchStdin = lambda closed: None
    if app:
        from stratum_processing import uc2_app
        support.closeWhenFileExists("FAKE_UC2_CLOSE_FILE")
        return uc2_app.main(arguments, processType=FakeProgram)
    return uc2.main(arguments, processType=FakeProgram)


def main(argv) -> int:
    if len(argv) > 1 and argv[1] in (UC2_PROCESS_FLAG, UC2_APP_FLAG):
        return runUc2Process(argv[2:], app=argv[1] == UC2_APP_FLAG)
    folder = Path(argv[1])
    log = os.environ.get("FAKE_UC2_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as stream:
            stream.write(f"{os.getpid()} {folder.as_posix()}\n")
    mode = os.environ.get("FAKE_UC2_MODE", "map")
    if mode == "error":
        print("Error reading band 50")
        return 0
    if mode == "sleep":
        time.sleep(float(os.environ.get("FAKE_UC2_SLEEP", "60")))
    cube = readCube(folder)
    rgb = numpy.stack([numpy.clip(numpy.round(cube[band] * 8.0), 0, 255) for band in UC2_BANDS],
                      axis=-1).astype(numpy.uint8)
    # OpenCV writes BGR.
    if not cv2.imwrite(f"{folder.name}-BVMap.png", rgb[..., ::-1]):
        print("Failed to save the image.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
