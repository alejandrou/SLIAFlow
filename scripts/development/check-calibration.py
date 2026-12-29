"""Compare the distributor's calibration with IUMA's on the recorded captures (SLIA-051).

For each capture in input/, or those named with `--capture`:

1. The raw cube is calibrated with the capture's own references by
   `stratum_processing.calibration`, the code the distributor runs, and compared
   with IUMA's `LCTF_Calibrated_Cube_Single`. Outside the last line and the last
   sample every value must be within TOLERANCE. IUMA's values in that line and
   sample follow no rule that was found (docs/development/calibration.md): their
   share of values off by more than TOLERANCE is shown and not judged.
2. UC1 and UC2 run on both cubes, each written alike under build/, with
   SLIAFlow's own runs, checks and locks. The table gives the share of pixels
   whose colour differs. `kmeans.bmp` and `imageRGB.bmp` also change a little
   between two runs on one cube (docs/development/uc1_changes.md).

The variant is the one the delivered cube was made with: band averaging in the
1301-sample cubes, none in the 1080-sample ones. The figures say how close the
two calibrations are, never how right a classification is.

Usage:

    .\\.venv\\Scripts\\python.exe scripts\\development\\check-calibration.py
    .\\.venv\\Scripts\\python.exe scripts\\development\\check-calibration.py --capture S-N-005-01
    .\\.venv\\Scripts\\python.exe scripts\\development\\check-calibration.py --cubes-only

It exits 1 if a cube is off by more than TOLERANCE, if a difference inside is not
finite, or if a run fails. It writes
nothing in `input/`, and deletes the cubes it wrote. All 16 captures take a few
minutes, `--cubes-only` less.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY_ROOT / "tools" / "processing"))

from stratum_processing import calibration  # noqa: E402
from stratum_processing.child_process import PopenProcess  # noqa: E402
from stratum_processing.shared import (  # noqa: E402
    standIn,
    uc1Input,
    uc1Run,
    uc2Run,
    workCube,
)
from stratum_processing.uc2 import decodePngWithOpenCv  # noqa: E402

INPUT_ROOT = REPOSITORY_ROOT / "input"
# The largest difference measured was 2.4e-7, float32's own rounding (SLIA-051).
TOLERANCE = 1e-6
UC1_IMAGES = ("pca.bmp", "svm.bmp", "knn.bmp", "kmeans.bmp", "imageRGB.bmp")
RUN_WAIT_SEC = 180


def mapped(header) -> numpy.ndarray:
    return numpy.memmap(header.dataPath, dtype=header.dtype, mode="r", shape=header.shape)


def compareCubes(ours: numpy.ndarray, theirs: numpy.ndarray) -> tuple:
    """(largest finite difference inside, share of the border off, bands not finite inside).

    Inside is all but the last line and the last sample; bands count from 1.
    `max` passes over a NaN, so what is not finite is told apart, never as a match.
    """
    if ours.shape != theirs.shape:
        raise ValueError(f"Cube shapes differ: {ours.shape} and {theirs.shape}.")
    inner, border, borderCount, notFinite = 0.0, 0, 0, []
    for number, (own, other) in enumerate(zip(ours, theirs, strict=True), start=1):
        with numpy.errstate(invalid="ignore"):  # inf - inf
            difference = numpy.abs(own - other)
        inside = difference[:-1, :-1]
        finite = numpy.isfinite(inside)
        if not finite.all():
            notFinite.append(number)
        inner = max(inner, float(inside.max(initial=0.0, where=finite)))
        edge = numpy.concatenate([difference[-1], difference[:-1, -1]])
        border += int(numpy.count_nonzero(~(edge <= TOLERANCE)))
        borderCount += edge.size
    return inner, border / borderCount, notFinite


def cubeFailures(name: str, inner: float, notFinite: list) -> list:
    """What is wrong with the capture's cube, one text each; none for a match."""
    failures = []
    if notFinite:
        failures.append(f"{name}: a difference is not finite in band(s) "
                        f"{standIn.formatBandList(notFinite)}")
    if not inner <= TOLERANCE:
        failures.append(f"{name}: a value differs by {inner:.2g}")
    return failures


def calibrate(name: str) -> dict:
    """IUMA's cube, ours, and how far apart they are."""
    folder = INPUT_ROOT / name / name
    # The distributor's own checks of the capture's files, and its choice of variant.
    references = calibration.captureReferences(folder)
    iuma = standIn.readHeader(folder / f"{calibration.DELIVERED_NAME}.hdr")
    raw = standIn.readHeader(folder / f"{calibration.RAW_NAME}.hdr")
    ours = numpy.empty(references.outputShape, dtype=numpy.float32)
    started = time.monotonic()
    references.calibrate(mapped(raw), ours)
    seconds = time.monotonic() - started
    theirs = numpy.fromfile(iuma.dataPath, dtype=iuma.dtype).reshape(iuma.shape)
    inner, border, notFinite = compareCubes(ours, theirs)
    return {"name": name, "ours": ours, "theirs": theirs, "wavelengths": iuma.wavelengths,
            "inner": inner, "border": border, "notFinite": notFinite, "seconds": seconds,
            "whiteNotAboveDark": references.whiteNotAboveDark}


def finish(makeRun):
    """Start the run and wait for its result."""
    done, outcome = threading.Event(), []

    def finished(result) -> None:
        outcome.append(result)
        done.set()

    run = makeRun(finished)
    run.start()
    if not done.wait(RUN_WAIT_SEC):
        run.cancel()
        raise RuntimeError("a run did not finish")
    if not outcome[0].success:
        raise RuntimeError(outcome[0].message)
    return outcome[0]


def runBoth(builds: tuple, folder: Path, values, wavelengths, source: str) -> dict:
    """UC1's five images and UC2's map on one cube, by name."""
    uc1Build, uc2Build = builds
    cube = workCube.writeWorkCube(folder, values, wavelengths, source)
    case = uc1Input.describeUc1Input(cube, uc1Build.inputDirectory)
    uc1Run.assertUc1PathsFit(case)
    uc1Run.assertUc1SizeFits(uc1Build, case.name, case.samples, case.lines)
    first = finish(lambda done: uc1Run.Uc1Run(uc1Build, case, done, processType=PopenProcess))
    second = finish(lambda done: uc2Run.Uc2Run(uc2Build, cube, done, processType=PopenProcess,
                                               decodePng=decodePngWithOpenCv))
    return {**{name: first.outputs[name] for name in UC1_IMAGES}, "UC2 map": second.image}


def differingShare(first: numpy.ndarray, second: numpy.ndarray) -> float:
    if first.shape != second.shape:
        raise ValueError(f"Image shapes differ: {first.shape} and {second.shape}.")
    return float(numpy.any(first != second, axis=-1).mean())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--capture", action="append", help="only this capture; repeatable")
    parser.add_argument("--cubes-only", action="store_true", help="leave out UC1 and UC2")
    arguments = parser.parse_args()
    names = arguments.capture or sorted(
        path.name for path in INPUT_ROOT.iterdir() if (path / path.name / "raw_data.hdr").is_file())
    if not names:
        print("ERROR: no capture with raw_data in input/.")
        return 1
    if arguments.cubes_only:
        return compareCaptures(names)
    builds = (uc1Run.Uc1Build.forRepository(REPOSITORY_ROOT),
              uc2Run.Uc2Build.forRepository(REPOSITORY_ROOT))
    # UC1 uses the folder name for its own input and output. Give each check
    # a distinct name so concurrent checks cannot overwrite each other's files.
    with tempfile.TemporaryDirectory(dir=REPOSITORY_ROOT / "build", prefix="cal-") as temporary:
        folder = Path(temporary)
        try:
            return compareCaptures(names, builds, folder)
        finally:
            for case in (builds[0].inputDirectory / folder.name,
                         builds[0].caseOutputDirectory(folder.name)):
                shutil.rmtree(case, ignore_errors=True)


def compareCaptures(names, builds=(), folder=None) -> int:
    images = (*UC1_IMAGES, "UC2 map") if builds else ()
    rows, failures = [], []
    # The next capture is calibrated while UC1 and UC2 run on this one: two
    # captures in memory, never more.
    with ThreadPoolExecutor(1) as ahead:
        upcoming = ahead.submit(calibrate, names[0])
        for index, name in enumerate(names):
            pair = upcoming.result()
            if index + 1 < len(names):
                upcoming = ahead.submit(calibrate, names[index + 1])
            failures += cubeFailures(name, pair["inner"], pair["notFinite"])
            largest = "not finite" if pair["notFinite"] else f"{pair['inner']:.1e}"
            row = [name, str(pair["ours"].shape[2]), largest,
                   f"{pair['border']:.0%}", str(pair["whiteNotAboveDark"])]
            if images:
                try:
                    ours, theirs = (runBoth(builds, folder, pair[key], pair["wavelengths"],
                                            f"{name} {key}, calibration check")
                                    for key in ("ours", "theirs"))
                    row += [f"{differingShare(ours[image], theirs[image]):.3%}"
                            for image in images]
                except Exception as error:  # One capture fails; the others go on.
                    failures.append(f"{name}: {error}")
                    row += ["failed"] * len(images)
            rows.append(row)
            print(f"{name}: calibrated in {pair['seconds']:.1f} s.", flush=True)
            del pair
    titles = ["Capture", "Samples", "Largest difference", "Last line and sample off",
              "White not above dark", *images]
    print()
    for row in (titles, ["---"] * len(titles), *rows):
        print("| " + " | ".join(row) + " |")
    for failure in failures:
        print(f"FAILED {failure}")
    print(f"{len(rows)} capture(s), {len(failures)} failure(s).")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
