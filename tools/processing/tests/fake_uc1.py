"""A stand-in for `stratum.opt.intermediate.exe` in the UC1 process's tests. It is not UC1.

Run as `python fake_uc1.py <folder>` in the staged build's source folder, as the
process runs UC1. Like UC1 with its patches, it reads `raw.hdr` and `raw.dat`
(float32, band sequential, the cube mapped onto the model's bands) from the
folder, and writes `output/<folder name>/<image>.bmp` in the working directory,
as UC1's `writeBMP` does: 24-bit, rows bottom-up and padded to four bytes.

Its images are not a classification: image `k` (0 to 4, in the order pca, svm,
knn, kmeans, imageRGB) is model bands k, k + 10 and k + 20 times 8, as R, G and
B, so a test can predict it from the cube it sent.

What it does is chosen by environment variables, set by the test:

- `FAKE_UC1_MODE`: `images` (default); `sleep` (sleep `FAKE_UC1_SLEEP` seconds,
  then write the images); `cuda` (write the images, print UC1's
  `Cuda Error` line on standard output and exit 0, as UC1 without patch 0004
  does after running out of GPU memory); `missing` (write four images, not
  `knn.bmp`, and exit 0).
- `FAKE_UC1_LOG`: a file to which each run appends one line: its process ID
  and the folder it was given.

Run as `python tests/fake_uc1.py --uc1-process [UC1 process options]` from
tools/processing, it is the UC1 process itself (`stratum_processing.uc1`),
which runs this fake in place of UC1's program. The session tests in
test_uc1.py start it so through run-separated-session.ps1. With
`FAKE_UC1_IGNORE_STDIN` set, it does not stop when its standard input closes,
so the session has to kill it. `--uc1-app` in place of `--uc1-process` is the
UC1 app, the same process with its window (`stratum_processing.uc1_app`).
"""

from __future__ import annotations

import os
import struct
import sys
import time
from pathlib import Path

import numpy

OUTPUT_FILE_NAMES = ("pca.bmp", "svm.bmp", "knn.bmp", "kmeans.bmp", "imageRGB.bmp")
UC1_PROCESS_FLAG = "--uc1-process"
UC1_APP_FLAG = "--uc1-app"


def imageBands(index: int) -> tuple:
    """The model bands image `index` shows as R, G and B."""
    return index, index + 10, index + 20


def readCube(folder: Path) -> numpy.ndarray:
    values = {}
    for line in (folder / "raw.hdr").read_text(encoding="ascii").splitlines():
        if "=" in line and "{" not in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    shape = (int(values["bands"]), int(values["lines"]), int(values["samples"]))
    return numpy.fromfile(folder / "raw.dat", dtype="<f4").reshape(shape)


def bmpBytes(rgb: numpy.ndarray) -> bytes:
    """`rgb` (lines, samples, 3), top row first, as UC1's writeBMP writes it."""
    lines, samples = rgb.shape[:2]
    padding = (4 - (samples * 3) % 4) % 4
    rows = b"".join(rgb[row, :, ::-1].tobytes() + b"\0" * padding
                    for row in range(lines - 1, -1, -1))
    # writeBMP's bfSize leaves the padding out (SLIAFlowBmpReader).
    header = struct.pack("<2sIHHI", b"BM", 54 + 3 * samples * lines, 0, 0, 54)
    info = struct.pack("<IiiHHIIiiII", 40, samples, lines, 1, 24, 0, 0, 0, 0, 0, 0)
    return header + info + rows


def runUc1Process(arguments, app: bool = False) -> int:
    """The UC1 process, or with `app` the UC1 app, starting this file in place of UC1's program."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    # First: `stratum_processing` puts tools/simulators, which has a `tests` too, on the path.
    from tests import support  # noqa: I001
    from stratum_processing import child_process, uc1, worker

    class FakeProgram(child_process.PopenProcess):
        def start(self, program, programArguments, workingDirectory, environment=None) -> None:
            super().start(sys.executable, [str(Path(__file__).resolve()), *programArguments],
                          workingDirectory, environment)

    if os.environ.get("FAKE_UC1_IGNORE_STDIN"):
        worker._watchStdin = lambda closed: None
    if app:
        from stratum_processing import uc1_app
        support.closeWhenFileExists("FAKE_UC1_CLOSE_FILE")
        return uc1_app.main(arguments, processType=FakeProgram)
    return uc1.main(arguments, processType=FakeProgram)


def main(argv) -> int:
    if len(argv) > 1 and argv[1] in (UC1_PROCESS_FLAG, UC1_APP_FLAG):
        return runUc1Process(argv[2:], app=argv[1] == UC1_APP_FLAG)
    folder = Path(argv[1])
    log = os.environ.get("FAKE_UC1_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as stream:
            stream.write(f"{os.getpid()} {folder.as_posix()}\n")
    mode = os.environ.get("FAKE_UC1_MODE", "images")
    if mode == "sleep":
        time.sleep(float(os.environ.get("FAKE_UC1_SLEEP", "60")))
    cube = readCube(folder)
    output = Path("output") / folder.name
    output.mkdir(parents=True, exist_ok=True)
    for index, fileName in enumerate(OUTPUT_FILE_NAMES):
        if mode == "missing" and fileName == "knn.bmp":
            continue
        rgb = numpy.stack([numpy.clip(numpy.round(cube[band] * 8.0), 0, 255)
                           for band in imageBands(index)], axis=-1).astype(numpy.uint8)
        (output / fileName).write_bytes(bmpBytes(rgb))
    if mode == "cuda":
        print("Cuda Error: out of memory in kmeans")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
