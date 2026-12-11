"""Check that the patched UC1 build still writes what it wrote on S-N-002-04, and that each patch does its job.

Four checks on the staged `stratum.opt.intermediate.exe` built by
`build-uc1.ps1` (see docs/development/uc1_changes.md):

1. Mapped cube S-N-002-04. IUMA's calibrated cube
   `input/S-N-002-04/S-N-002-04`, byte for byte the cube that was
   `input/002-04` until 2026-10-08, is mapped onto the 93 model bands as
   ADR-0004 decision 4 states it - 460-900 nm one to one, 440-455 nm from the
   460 nm band, 905-1000 nm dropped - computed from the header's wavelengths by
   `uc_oracles.py`, not taken from SLIAFlow, and written as a float32 cube
   where UC1 is given its input. UC1 must exit 0 and write its six images,
   each of the cube's samples x lines.
   - `pca.bmp`, `svm.bmp`, `knn.bmp` and `CalibratedImage_BIP.bmp` must have the
     SHA-256 the build wrote on 2026-10-07 (RECORDED_SHA256). It wrote these same
     four hashes in five of five runs, so any difference is a change.
   - `kmeans.bmp` and `imageRGB.bmp` vary from run to run (K-means). They must
     differ from the saved run in `--baseline` in at most
     MAX_KMEANS_DIFFERING_FRACTION of pixels. The saved run is accepted only if
     its two files have the SHA-256 recorded here (RECORDED_BASELINE_SHA256), so
     a folder saved from another build, or the output under test, is refused.
   - Float32 path (patch 0002). UC1 multiplies the cube by 100 and transposes it
     to band interleaved, which is what `CalibratedImage_BIP.bmp` shows: it must
     be byte for byte the image `uc_oracles.py` predicts from the cube, with
     UC1's own BMP scaling.
   - Equal bands (patch 0003). The mapping makes model bands 1-5 equal, so
     UC1's Jacobi step meets equal diagonal entries; unpatched, it divides by
     zero and `pca.bmp` is black. `pca.bmp` shows 255 times the first principal
     component of the normalised cube, clipped to 0-255. NumPy computes that
     component in `uc_oracles.py` in double precision, independently of UC1's Jacobi
     rotations, and every pixel must be within MAX_PCA_LEVEL_DIFFERENCE grey
     level of it. An eigenvector's sign is arbitrary, so the sign that fits
     better is taken.
2. Band guard. UC1 is started on a header declaring 109 bands. It must exit
   nonzero, say "Band guard", and create no output folder.
3. Short float32 cube (patch 0002). The mapped cube one value shorter than its
   header describes must be refused, with no output folder.
4. Missing weights (patch 0001). Run from a folder whose `../../svm_model`
   does not exist, UC1 must refuse with the band guard's message.

`--build opt_v2` runs the same checks on IUMA's candidate 225afb1, staged by
`build-uc1.ps1 -Candidate opt_v2` in `build/uc1/opt_v2/` (SLIA-044), against the
same recorded run, plus:

- `kmeans.bmp` must show as many clusters as `parameters.txt` asks K-means
  for: opt_v2 dropped the writer and patch 0004 restores it.
- `pca.bmp` must have the hash the candidate's FP32 build wrote on 2026-12-10
  (CANDIDATE_RECORDED_SHA256), and still pass the PCA oracle; the other three
  images keep the working build's hashes.
- Smallest cube. The mapped cube cropped to 15 x 20 and 20 x 15, opt_v2's
  smallest side (SLIAFlowUc1Run.CANDIDATE_MINIMUM_SIDE), must run and write its
  six images at that size, and `kmeans.bmp`'s header must give its real size
  (patch 0004 counts the row padding). Smaller cubes are refused by SLIAFlow
  before Capture.

The candidate is given STRATUM_POOL_GB from SLIAFlowUc1Run.UC1_POOL_GB, as
SLIAFlow gives it; `--pool-gb` replaces it, to check that a pool that cannot be
reserved, or one that runs out, fails the check. Any run whose output holds
`[POOL] FATAL` fails, whatever its exit code and images.

After a deliberate change - a new patch, GPU, driver or nvcc - review the
difference, then record the build's run again with `--save-baseline`: it runs
check 1, saves the six images in `--baseline`, which must not exist yet or be
empty, and prints the hashes to put in RECORDED_SHA256 and
RECORDED_BASELINE_SHA256. It deletes nothing: the owner removes an old saved
run. `--baseline` must lie outside the repository or under `build/`, and not in
the UC1 build tree.

Usage:

    .\\.venv\\Scripts\\python.exe scripts\\development\\check-uc1.py
    .\\.venv\\Scripts\\python.exe scripts\\development\\check-uc1.py --baseline D:/elsewhere
    .\\.venv\\Scripts\\python.exe scripts\\development\\check-uc1.py --save-baseline --baseline build/uc1/baseline-new
    .\\.venv\\Scripts\\python.exe scripts\\development\\check-uc1.py --build opt_v2
    .\\.venv\\Scripts\\python.exe scripts\\development\\check-uc1.py --build opt_v2 --pool-gb 64

Written for SLIAFlow. It never writes into `input/` or `workspace/components/`.
It holds `.uc1-runner.lock` for the whole check, as SLIAFlow does for a run.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path

import numpy as np
from uc_oracles import (
    MAX_PCA_LEVEL_DIFFERENCE,
    calibratedBmpDifference,
    pcaDifference,
    readBmp,
    writeMappedCube,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
# The builds, the pool size and the pool's failure line are SLIAFlow's own
# (SLIA-044). SLIAFlowLib's __init__ imports Slicer, so the package is
# registered without running it, as check-captures.py does.
_library = types.ModuleType("SLIAFlowLib")
_library.__path__ = [str(REPOSITORY_ROOT / "extensions" / "SLIAFlow" / "SLIAFlow" / "SLIAFlowLib")]
sys.modules["SLIAFlowLib"] = _library
from SLIAFlowLib.SLIAFlowUc1Run import (  # noqa: E402
    BUILD_ROOT_RELATIVE_PATHS,
    CANDIDATE_BUILD_NAME,
    CANDIDATE_MINIMUM_SIDE,
    CURRENT_BUILD_NAME,
    POOL_FATAL_MARKER,
    UC1_POOL_ENVIRONMENT_VARIABLE,
    UC1_POOL_GB,
)

# Set by useBuild() for the build under check; the working build by default.
BUILD_NAME = CURRENT_BUILD_NAME
BUILD_ROOT = REPOSITORY_ROOT / BUILD_ROOT_RELATIVE_PATHS[CURRENT_BUILD_NAME]
SOURCE_DIRECTORY = BUILD_ROOT / "gpu_single_bsq" / "source"
EXECUTABLE = SOURCE_DIRECTORY / "stratum.opt.intermediate.exe"
LOCK_PATH = BUILD_ROOT / ".uc1-runner.lock"
# The candidate's GPU pool, in GB; None for the working build, which has none.
POOL_SIZE = None
# The capture that was input/002-04 until 2026-10-08, byte for byte (SLIA-040).
CUBE_FOLDER = REPOSITORY_ROOT / "input" / "S-N-002-04" / "S-N-002-04"
DEFAULT_BASELINE = REPOSITORY_ROOT / "build" / "uc1" / "baseline-002-04"
RUN_TIMEOUT_SEC = 120

# SHA-256 of the build's outputs on the mapped 002-04 cube, now S-N-002-04: build-uc1.ps1 with
# patches 0001-0003, run on 2026-10-07 (recorded in
# docs/development/uc1_changes.md). The authority is that run, not the build
# under test.
RECORDED_SHA256 = {
    "pca.bmp": "b4f62bfb71b450f5ec8c6b2c0ee5ae038e769f59d47e9455482dee487f0432cc",
    "svm.bmp": "c0a5eb4a29a556ffbaac6d06bb318d7e61099fb67755878512347ca06bf07464",
    "knn.bmp": "c9769b093eb99fdc2c969cc27d0ba830c0da96cce1db6079bf4dfa7b7f40cd66",
    "CalibratedImage_BIP.bmp": "ea59726ac65cd1ce9516d6c1231e7e63a792a4dad4c526ff500e1f6222deef81",
}
KMEANS_OUTPUTS = ("kmeans.bmp", "imageRGB.bmp")
# SHA-256 of the saved run in DEFAULT_BASELINE, from the same build on 2026-10-07.
RECORDED_BASELINE_SHA256 = {
    "kmeans.bmp": "e8efc5377595fac243529127c4110c63f8111e3aa57ae51348f0c1e4f121734c",
    "imageRGB.bmp": "0fed1c7a24acfc87a8b4dc133802e00d3e23fbb73f6e5573d6b3172620769fc1",
}
OUTPUTS = (*RECORDED_SHA256, *KMEANS_OUTPUTS)
# The candidate's PCA is single precision (build-uc1.ps1, owner's choice on
# 2026-12-10), so its pca.bmp is its own: 267 of 1,166,400 pixels from the
# working build's, one grey level each. This is the hash the FP32 build of
# 225afb1 with patches 0001-0004 wrote in five of five runs on 2026-12-10
# (trial optv2-fp32, uc1_changes.md). The PCA oracle is the independent check;
# the other three images keep the working build's hashes.
CANDIDATE_RECORDED_SHA256 = dict(
    RECORDED_SHA256,
    **{"pca.bmp": "22d052cd420427b09382390ebffc8c3dc97af65ad5db86e93eda4fd18526ec89"},
)
# Three times the largest difference seen between two of five runs on
# 2026-10-07: 0.0068 % of kmeans.bmp, 0.0015 % of imageRGB.bmp.
MAX_KMEANS_DIFFERING_FRACTION = 0.0002

GUARD_CASE_NAME = "band-guard-check"
GUARD_FOLDER = BUILD_ROOT / "input" / GUARD_CASE_NAME
GUARD_BAND_COUNT = 109
GUARD_MARKER = "Band guard"
# The guard refuses in about 0.1 s, before any image is read.
GUARD_TIMEOUT_SEC = 20

MAPPED_CASE_NAME = "check-S-N-002-04"
SHORT_READ_CASE_NAME = "short-read-check"
# `../../svm_model` from here does not exist; UC1 also needs parameters.txt here.
NO_MODEL_DIRECTORY = BUILD_ROOT / "no-model-check" / "run" / "source"
# Line 13 of parameters.txt: the number of clusters K-means is asked for.
KMEANS_K_LINE = 13
# The mapped cube cropped to opt_v2's smallest side, both ways.
BOUNDARY_SHAPES = ((CANDIDATE_MINIMUM_SIDE, 20), (20, CANDIDATE_MINIMUM_SIDE))


def useBuild(name: str, poolSize: int | None) -> None:
    """Point every check at the staged build `name`."""
    global BUILD_NAME, BUILD_ROOT, SOURCE_DIRECTORY, EXECUTABLE, LOCK_PATH, POOL_SIZE
    global GUARD_FOLDER, NO_MODEL_DIRECTORY
    BUILD_NAME = name
    BUILD_ROOT = REPOSITORY_ROOT / BUILD_ROOT_RELATIVE_PATHS[name]
    SOURCE_DIRECTORY = BUILD_ROOT / "gpu_single_bsq" / "source"
    EXECUTABLE = SOURCE_DIRECTORY / "stratum.opt.intermediate.exe"
    LOCK_PATH = BUILD_ROOT / ".uc1-runner.lock"
    GUARD_FOLDER = BUILD_ROOT / "input" / GUARD_CASE_NAME
    NO_MODEL_DIRECTORY = BUILD_ROOT / "no-model-check" / "run" / "source"
    POOL_SIZE = poolSize if name == CANDIDATE_BUILD_NAME else None


def poolFailure(result: subprocess.CompletedProcess, case: str) -> list[str]:
    """A run that printed the pool's failure line failed, whatever it exited with."""
    for line in (result.stderr + "\n" + result.stdout).splitlines():
        if POOL_FATAL_MARKER in line:
            return [f"UC1 reported '{line.strip()}' on {case} (exit {result.returncode})"]
    return []


def checkPca(output: Path, reflectance: np.ndarray) -> list[str]:
    worst, exact = pcaDifference(output, reflectance)
    within = worst <= MAX_PCA_LEVEL_DIFFERENCE
    print(f"  {'pca.bmp':<24} {exact:.4%} of pixels equal to NumPy's first component, "
          f"at most {worst} grey level(s) off ({'within' if within else 'OVER'} "
          f"{MAX_PCA_LEVEL_DIFFERENCE})")
    if not within:
        return [f"pca.bmp of {output.name} is up to {worst} grey levels from NumPy's first "
                f"principal component, over {MAX_PCA_LEVEL_DIFFERENCE}"]
    return []


def freshOutput(name: str) -> Path:
    output = SOURCE_DIRECTORY / "output" / name
    shutil.rmtree(output, ignore_errors=True)
    return output


def runUc1(folder: Path, timeoutSec=RUN_TIMEOUT_SEC,
           cwd: Path | None = None) -> tuple[subprocess.CompletedProcess, float]:
    """Run UC1 on one folder. On a timeout the process is killed and None returned.

    `cwd` defaults to the source folder of the build under check, looked up
    now: useBuild() changes it after this function is defined.
    """
    if cwd is None:
        cwd = SOURCE_DIRECTORY
    environment = None
    if POOL_SIZE is not None:
        environment = dict(os.environ, **{UC1_POOL_ENVIRONMENT_VARIABLE: str(POOL_SIZE)})
    started = time.perf_counter()
    try:
        result = subprocess.run([str(EXECUTABLE), str(folder)], cwd=cwd,
                                capture_output=True, text=True, errors="replace",
                                timeout=timeoutSec, env=environment)
    except subprocess.TimeoutExpired:
        result = None
    return result, time.perf_counter() - started


def runMappedCube(folder: Path, reflectance: np.ndarray) -> tuple[Path, list[str]]:
    """Run UC1 on the mapped cube; return its output folder and why the run failed, if it did."""
    output = freshOutput(MAPPED_CASE_NAME)
    runStart = time.time()
    result, elapsed = runUc1(folder)
    if result is None:
        return output, [f"UC1 did not finish on {MAPPED_CASE_NAME} within {RUN_TIMEOUT_SEC} s"]
    print(f"Mapped cube S-N-002-04: exit {result.returncode}, {elapsed:.2f} s")
    pool = poolFailure(result, MAPPED_CASE_NAME)
    if pool:
        return output, pool
    if result.returncode != 0:
        return output, [f"UC1 exited with {result.returncode} on {MAPPED_CASE_NAME}: "
                        f"{result.stderr.strip()[-300:]}"]
    _bands, lines, samples = reflectance.shape
    failures = []
    for fileName in OUTPUTS:
        path = output / fileName
        if not path.is_file() or path.stat().st_mtime < runStart - 1:
            failures.append(f"{fileName} was not written by this run")
        elif readBmp(path).shape != (lines, samples, 3):
            failures.append(f"{fileName} is {readBmp(path).shape[:2]}, not the cube's "
                            f"{lines} x {samples}")
    if not failures:
        print(f"  six images written, each {samples} x {lines}")
    return output, failures


def compareWithRecordedRun(output: Path, baseline: Path) -> list[str]:
    failures = []
    candidate = BUILD_NAME == CANDIDATE_BUILD_NAME
    recorded = CANDIDATE_RECORDED_SHA256 if candidate else RECORDED_SHA256
    for fileName, expected in recorded.items():
        actual = hashlib.sha256((output / fileName).read_bytes()).hexdigest()
        same = actual == expected
        print(f"  {fileName:<24} {'identical' if same else 'DIFFERENT'}  {actual}")
        if not same:
            when = "2026-12-10" if candidate and expected != RECORDED_SHA256[fileName] else "2026-10-07"
            failures.append(f"{fileName} differs from the run recorded on {when} ({actual})")

    for fileName in KMEANS_OUTPUTS:
        reference = baseline / fileName
        if not reference.is_file():
            failures.append(f"{reference} is missing, so {fileName} cannot be compared. "
                            "Record it with --save-baseline")
            continue
        saved = hashlib.sha256(reference.read_bytes()).hexdigest()
        if saved != RECORDED_BASELINE_SHA256[fileName]:
            failures.append(f"{reference} is not the run recorded on 2026-10-07 ({saved}), "
                            "so it cannot be compared with")
            continue
        current, saved = readBmp(output / fileName), readBmp(reference)
        if current.shape != saved.shape:
            failures.append(f"{fileName} is {current.shape}, the saved run {saved.shape}")
            continue
        fraction = float(np.any(current != saved, axis=2).mean())
        within = fraction <= MAX_KMEANS_DIFFERING_FRACTION
        print(f"  {fileName:<24} {fraction:.4%} of pixels differ from the saved run "
              f"({'within' if within else 'OVER'} {MAX_KMEANS_DIFFERING_FRACTION:.2%})")
        if not within:
            failures.append(f"{fileName}: {fraction:.4%} of pixels differ, over "
                            f"{MAX_KMEANS_DIFFERING_FRACTION:.2%}")
    return failures


def checkKmeansClusters(output: Path) -> list[str]:
    """kmeans.bmp shows one colour per cluster K-means was asked for (patch 0004 on opt_v2)."""
    lines = (SOURCE_DIRECTORY / "parameters.txt").read_text(encoding="ascii").split()
    requested = int(lines[KMEANS_K_LINE - 1])
    colours = len(np.unique(readBmp(output / "kmeans.bmp").reshape(-1, 3), axis=0))
    print(f"  {'kmeans.bmp':<24} {colours} clusters shown, {requested} requested")
    if colours != requested:
        return [f"kmeans.bmp shows {colours} clusters, but K-means was asked for {requested}"]
    return []


def checkBoundaryCubes(mappedFolder: Path) -> list[str]:
    """The mapped cube cropped to opt_v2's smallest side runs and writes its six images."""
    failures = []
    header = (mappedFolder / "raw.hdr").read_text(encoding="ascii")
    full = np.fromfile(mappedFolder / "raw.dat", dtype="<f4")
    samples = int(next(line.split("=")[1] for line in header.splitlines()
                       if line.strip().startswith("samples")))
    lines = int(next(line.split("=")[1] for line in header.splitlines()
                     if line.strip().startswith("lines")))
    bands = full.size // (samples * lines)
    cube = full.reshape(bands, lines, samples)
    for cropLines, cropSamples in BOUNDARY_SHAPES:
        name = f"boundary-{cropSamples}x{cropLines}"
        folder = BUILD_ROOT / "input" / name
        folder.mkdir(parents=True, exist_ok=True)
        np.ascontiguousarray(cube[:, :cropLines, :cropSamples]).tofile(folder / "raw.dat")
        (folder / "raw.hdr").write_text(
            header.replace(f"samples = {samples}", f"samples = {cropSamples}")
                  .replace(f"lines = {lines}", f"lines = {cropLines}"),
            encoding="ascii")
        output = freshOutput(name)
        runStart = time.time()
        result, elapsed = runUc1(folder)
        if result is None:
            failures.append(f"UC1 did not finish on {name} within {RUN_TIMEOUT_SEC} s")
            continue
        print(f"{name}: exit {result.returncode}, {elapsed:.2f} s")
        failures += poolFailure(result, name)
        if result.returncode != 0:
            failures.append(f"UC1 exited with {result.returncode} on {name}: "
                            f"{result.stderr.strip()[-300:]}")
            continue
        written = [fileName for fileName in OUTPUTS
                   if (output / fileName).is_file()
                   and (output / fileName).stat().st_mtime >= runStart - 1
                   and readBmp(output / fileName).shape == (cropLines, cropSamples, 3)]
        missing = sorted(set(OUTPUTS) - set(written))
        print(f"  {len(written)} of {len(OUTPUTS)} images written at {cropSamples} x {cropLines}")
        if missing:
            failures.append(f"UC1 on {name} did not write {', '.join(missing)} at its size")
        failures += kmeansFileSizeProblem(output / "kmeans.bmp", name)
    return failures


def kmeansFileSizeProblem(path: Path, name: str) -> list[str]:
    """kmeans.bmp's header gives its real size: patch 0004 counts the row padding.

    At a width whose rows are not a multiple of 4 bytes, the working build's
    writer, which 0004 restores, left the padding out of bfSize. Only this
    writer is checked: the others are IUMA's, and not patched.
    """
    if not path.is_file():
        return []
    data = path.read_bytes()
    declared = int.from_bytes(data[2:6], "little")
    if declared != len(data):
        return [f"{path.name} on {name} declares {declared} bytes in its header and holds {len(data)}"]
    return []


def checkPatchedPaths(output: Path, reflectance: np.ndarray) -> list[str]:
    failures = []
    name = "CalibratedImage_BIP.bmp"
    detail = calibratedBmpDifference(output, reflectance)
    print(f"  {name:<24} {'identical to the prediction' if detail is None else detail}")
    if detail is not None:
        failures.append(f"{name} of {MAPPED_CASE_NAME} is not the predicted image: {detail}")
    return failures + checkPca(output, reflectance)


def checkBandGuard() -> list[str]:
    # Only the header: the guard must refuse before any image is read.
    GUARD_FOLDER.mkdir(parents=True, exist_ok=True)
    wavelengths = ", ".join(str(460 + 5 * band) for band in range(GUARD_BAND_COUNT))
    (GUARD_FOLDER / "raw.hdr").write_text(
        "ENVI\nsamples = 4\nlines = 3\n"
        f"bands = {GUARD_BAND_COUNT}\ndata type = 4\ninterleave = bsq\nbyte order = 0\n"
        f"wavelength = {{{wavelengths}}}\n",
        encoding="ascii",
    )
    output = freshOutput(GUARD_CASE_NAME)
    result, elapsed = runUc1(GUARD_FOLDER, GUARD_TIMEOUT_SEC)
    if result is None:
        # Without the guard, UC1 goes on to read a raw.dat that is not there
        # and computes on uninitialised memory; it was seen running past 120 s.
        return [f"UC1 did not refuse the {GUARD_BAND_COUNT}-band header within "
                f"{GUARD_TIMEOUT_SEC} s; it was killed"]
    message = next((line for line in result.stderr.splitlines() if GUARD_MARKER in line), "")
    print(f"Band guard, {GUARD_BAND_COUNT}-band header: exit {result.returncode}, {elapsed:.2f} s")
    print(f"  {message or '(no band guard message)'}")
    failures = []
    if result.returncode == 0:
        failures.append("UC1 exited 0 on a 109-band header")
    if not message:
        failures.append(f"UC1 did not print '{GUARD_MARKER}' on a 109-band header")
    if output.exists():
        failures.append(f"UC1 created {output} on a 109-band header")
    return failures


def checkShortRead(mappedFolder: Path) -> list[str]:
    folder = BUILD_ROOT / "input" / SHORT_READ_CASE_NAME
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(mappedFolder / "raw.hdr", folder / "raw.hdr")
    shutil.copyfile(mappedFolder / "raw.dat", folder / "raw.dat")
    with open(folder / "raw.dat", "r+b") as data:
        data.truncate((folder / "raw.dat").stat().st_size - np.dtype("<f4").itemsize)
    output = freshOutput(SHORT_READ_CASE_NAME)
    result, elapsed = runUc1(folder)
    if result is None:
        return [f"UC1 did not refuse the short cube within {RUN_TIMEOUT_SEC} s; it was killed"]
    message = next((line for line in result.stderr.splitlines() if "header describes" in line), "")
    print(f"{SHORT_READ_CASE_NAME}: exit {result.returncode}, {elapsed:.2f} s")
    # A pool that could not be reserved also refuses the cube, for another reason.
    pool = poolFailure(result, SHORT_READ_CASE_NAME)
    if pool:
        return pool
    print(f"  {message or '(no short read message)'}")
    failures = []
    if result.returncode == 0:
        failures.append("UC1 exited 0 on a float32 cube one value short")
    if not message:
        failures.append("UC1 did not report the short float32 cube")
    if output.exists():
        failures.append(f"UC1 created {output} on a float32 cube one value short")
    return failures


def checkMissingWeights(inputFolder: Path) -> list[str]:
    NO_MODEL_DIRECTORY.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SOURCE_DIRECTORY / "parameters.txt", NO_MODEL_DIRECTORY / "parameters.txt")
    output = NO_MODEL_DIRECTORY / "output"
    shutil.rmtree(output, ignore_errors=True)
    result, elapsed = runUc1(inputFolder, GUARD_TIMEOUT_SEC, cwd=NO_MODEL_DIRECTORY)
    if result is None:
        return [f"UC1 did not refuse to run without its weights within {GUARD_TIMEOUT_SEC} s"]
    message = next((line for line in result.stderr.splitlines()
                    if GUARD_MARKER in line and "cannot be opened" in line), "")
    print(f"Missing weights: exit {result.returncode}, {elapsed:.2f} s")
    print(f"  {message or '(no band guard message)'}")
    failures = []
    if result.returncode == 0:
        failures.append("UC1 exited 0 without its SVM weights")
    if not message:
        failures.append("UC1 did not say its SVM weights cannot be opened")
    if output.exists():
        failures.append(f"UC1 created {output} without its SVM weights")
    return failures


def baselineLocationProblem(baseline: Path) -> str | None:
    """Why `baseline` may not hold a saved run, or None.

    A saved run lies outside the repository or under `build/`, never in the UC1
    build tree, where the output under test is written, and never in a folder
    that holds the repository.
    """
    folder = baseline.resolve()
    if folder == REPOSITORY_ROOT or folder in REPOSITORY_ROOT.parents:
        return f"{folder} holds the repository"
    if folder == BUILD_ROOT or BUILD_ROOT in folder.parents:
        return f"{folder} is in the UC1 build tree {BUILD_ROOT}"
    if REPOSITORY_ROOT in folder.parents and REPOSITORY_ROOT / "build" not in folder.parents:
        return f"{folder} is in the repository but not under build/"
    return None


def saveBaseline(output: Path, baseline: Path) -> list[str]:
    """Copy the six images into a new or empty `baseline`. Nothing is deleted."""
    if baseline.exists() and (not baseline.is_dir() or any(baseline.iterdir())):
        return [f"{baseline} already holds files. Save into a new folder; an old saved run "
                "is removed by the owner, not by this script"]
    baseline.mkdir(parents=True, exist_ok=True)
    for fileName in OUTPUTS:
        shutil.copyfile(output / fileName, baseline / fileName)
    print(f"Saved this run's images in {baseline}. After review, put these in check-uc1.py:")
    for name, files in (("RECORDED_SHA256", RECORDED_SHA256),
                        ("RECORDED_BASELINE_SHA256", KMEANS_OUTPUTS)):
        print(f"  {name}:")
        for fileName in files:
            digest = hashlib.sha256((baseline / fileName).read_bytes()).hexdigest()
            print(f'    "{fileName}": "{digest}",')
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE,
                        help="folder holding a saved run's kmeans.bmp and imageRGB.bmp on S-N-002-04")
    parser.add_argument("--save-baseline", action="store_true",
                        help="run on S-N-002-04 and save that run in --baseline instead of checking")
    parser.add_argument("--build", choices=sorted(BUILD_ROOT_RELATIVE_PATHS),
                        default=CURRENT_BUILD_NAME,
                        help="the staged UC1 to check: the working build or the opt_v2 candidate")
    parser.add_argument("--pool-gb", type=int, default=UC1_POOL_GB, metavar="GB",
                        help="the candidate's STRATUM_POOL_GB instead of SLIAFlow's, to force "
                             "a pool failure")
    arguments = parser.parse_args()
    useBuild(arguments.build, arguments.pool_gb)
    print(f"UC1 build: {BUILD_NAME} ({SOURCE_DIRECTORY})"
          + (f", {UC1_POOL_ENVIRONMENT_VARIABLE}={POOL_SIZE}" if POOL_SIZE is not None else ""))

    problem = baselineLocationProblem(arguments.baseline)
    if problem:
        print(f"ERROR: --baseline {arguments.baseline}: {problem}.")
        return 1
    if not EXECUTABLE.is_file():
        hint = " -Candidate opt_v2" if BUILD_NAME == CANDIDATE_BUILD_NAME else ""
        print(f"ERROR: {EXECUTABLE} is missing. Build it with "
              f"scripts\\development\\build-uc1.ps1{hint}.")
        return 1
    try:
        descriptor = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        print(f"ERROR: {LOCK_PATH} exists, so another UC1 run holds the build. Wait for it.")
        return 1
    try:
        os.write(descriptor, f"{os.getpid()}\n".encode("ascii"))
        os.close(descriptor)
        mappedFolder = BUILD_ROOT / "input" / MAPPED_CASE_NAME
        reflectance = writeMappedCube(CUBE_FOLDER, mappedFolder)
        output, failures = runMappedCube(mappedFolder, reflectance)
        if arguments.save_baseline:
            if not failures:
                failures += saveBaseline(output, arguments.baseline)
        else:
            if not failures:
                failures += compareWithRecordedRun(output, arguments.baseline)
                failures += checkPatchedPaths(output, reflectance)
                if BUILD_NAME == CANDIDATE_BUILD_NAME:
                    failures += checkKmeansClusters(output)
            failures += checkBandGuard()
            failures += checkShortRead(mappedFolder)
            failures += checkMissingWeights(mappedFolder)
            if BUILD_NAME == CANDIDATE_BUILD_NAME:
                failures += checkBoundaryCubes(mappedFolder)
    finally:
        LOCK_PATH.unlink(missing_ok=True)

    print()
    for failure in failures:
        print(f"FAIL: {failure}")
    print("PASS" if not failures else f"{len(failures)} check(s) failed")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
