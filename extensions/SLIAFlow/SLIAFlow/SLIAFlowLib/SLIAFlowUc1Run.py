"""Run the staged UC1 intermediate build on the configured cube, from inside Slicer.

Nothing here computes a classification. `stratum.opt.intermediate.exe` is the
vendored UC1 pipeline plus the documented patches `scripts/development/build-uc1.ps1`
applies (docs/development/uc1_changes.md). This module writes the cube UC1 is to
read (`SLIAFlowUc1Input`), starts the binary as a background `QProcess` with no
shell, waits for it, and reads back the five images it wrote. The checks
around the run are the ones `tools/simulators/stratum_sim/uc1_runner.py` learned
the hard way, restated here because a Slicer module cannot import that tooling:

- The binary is bound to its working directory. It opens the SVM model as the
  literal relative path `../../svm_model/*.bin` and writes `output/<case>/`
  relative to where it runs, so it must run from the staged
  `gpu_single_bsq/source`.
- Its output names are fixed and shared, so an existence check cannot tell this
  run's images from an earlier run's. Outputs are cleared before the run, and
  every file must be newer than a timestamp taken immediately before the
  process starts.
- `MAX_PATH_LENGTH` is 128. The stage writers print `Path too long` and carry on,
  and `data_loader.cpp` truncates the input paths without printing anything, so
  both are checked before the run and the marker is read off both streams.
- A short or missing model file is not a crash: `fread` returns less and the
  classifier runs on whatever was in the buffer. Model file sizes are checked.
- The check scripts use the same staged build, so the build is held with the
  same `.uc1-runner.lock` for the whole run. The lock records its owner, and
  UC1's program once it is started, each by process ID and creation time, so
  that `reclaimLock` can tell a lock left by a killed run from one in use.
- UC1 checks almost none of its GPU calls. Patch 0004 makes it print
  `Cuda Error` and exit 1 after one failed; the line fails the run on either
  stream, whatever the exit code. Out of GPU memory is the failure measured,
  so a cube over the size measured on the build in use (`UC1_SIZE_LIMIT`) is
  refused before anything starts, and so is a build that has no measured size.
  The build is known by `uc1-build-identity.txt`, which also holds the hashes
  of the staged executable and parameters.txt and the UUID of the GPU it was
  checked on: a staged file that differs is refused, and UC1 is started with
  that GPU alone visible (`CUDA_VISIBLE_DEVICES`).

The end of a run, the build lock and the processes it names are shared with
`SLIAFlowUc2Run` (`BuildRun`, `LockedBuild`, `reclaimLock`). The UC1 and UC2
processes outside Slicer (ADR-0008, tools/processing) run the same code, with a
process type that needs no Qt (SLIA-048, SLIA-049).
"""

import hashlib
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .SLIAFlowBmpReader import BmpFormatError, decodeUc1Bmp
from .SLIAFlowCalibratedCube import CalibratedCubeError
from .SLIAFlowUc1Input import (
    INPUT_DATA_FILE_NAME,
    INPUT_HEADER_FILE_NAME,
    UC1_MODEL_BAND_COUNT,
    assertUc1InputUnchanged,
    writeUc1Input,
)

try:
    from slicer.i18n import tr as _
except ImportError:  # Outside Slicer, messages stay in English.
    def _(text):
        return text

EXECUTABLE_NAME = "stratum.opt.intermediate.exe"
BUILD_ROOT_RELATIVE_PATH = Path("build") / "uc1" / "UC1"
SOURCE_RELATIVE_PATH = Path("gpu_single_bsq") / "source"
SVM_MODEL_DIRECTORY_NAME = "svm_model"
OUTPUT_DIRECTORY_NAME = "output"
RGB_DIRECTORY_NAME = "rgb"
CHANNEL_FILE_NAMES = ("red.txt", "green.txt", "blue.txt")
LOCK_FILE_NAME = ".uc1-runner.lock"
BUILD_SCRIPT_HINT = "scripts\\development\\build-uc1.ps1"

# The five images SLIAFlow shows, from the snprintf formats in
# functions_cuda.cu (pca, svm, knn, kmeans) and main.cu (imageRGB).
# CalibratedImage_BIP.bmp is written without row padding and is never read.
OUTPUT_FILE_NAMES = ("pca.bmp", "svm.bmp", "knn.bmp", "kmeans.bmp", "imageRGB.bmp")
LONGEST_OUTPUT_FILE_NAME = "CalibratedImage_BIP.bmp"
# The mapped cube SLIAFlow writes into the folder UC1 is given. A calibrated
# float32 cube needs no references (patch 0002).
INPUT_DIRECTORY_NAME = "input"
INPUT_FILE_NAMES = (INPUT_DATA_FILE_NAME, INPUT_HEADER_FILE_NAME)

# data_loader.hpp. snprintf into this many bytes keeps at most 127 characters.
MAX_PATH_LENGTH = 128
PATH_TOO_LONG_MARKER = "Path too long"

# SLIA-042. Patch 0004 prints this on stderr and exits 1 after a GPU error;
# UC1's own checkCudaError prints it on stdout. Either fails the run.
CUDA_ERROR_MARKER = "Cuda Error"

# Written by build-uc1.ps1 beside the staged tree after a full build: which
# build this is (patched source, definitions, target and GPU), as `build = `;
# the GPU it was checked on, as `device = ` and its nvidia-smi UUID; and the
# SHA-256 of each staged file a run depends on, under the file's name. The
# build ID stays the same across rebuilds of the same source; the file hashes
# do not, and they tie the identity to the files it was written beside.
BUILD_IDENTITY_FILE_NAME = "uc1-build-identity.txt"
BUILD_IDENTITY_KEY = "build"
BUILD_IDENTITY_DEVICE_KEY = "device"
PARAMETERS_FILE_NAME = "parameters.txt"
IDENTITY_FINGERPRINTED_FILE_NAMES = (EXECUTABLE_NAME, PARAMETERS_FILE_NAME)
MEASURE_SCRIPT_HINT = "scripts\\development\\measure-uc1.py"
# CUDA numbers GPUs in its own order, which need not be nvidia-smi's. UC1 is
# given only the GPU build-uc1.ps1 checked, by UUID, so the size measured on
# it is the size that applies.
CUDA_DEVICE_VARIABLE = "CUDA_VISIBLE_DEVICES"


@dataclass(frozen=True)
class Uc1SizeLimit:
    """The largest cube, in lines x samples, measured to run on one UC1 build."""

    build: str
    maxPixels: int
    measured: str


# SLIA-042. Out of GPU memory UC1 fails, so a cube larger than this is refused
# before Capture freezes anything. It holds for the build it was measured on
# only: any other build is refused until it has a measured limit of its own.
UC1_SIZE_LIMIT = Uc1SizeLimit(
    build="5bbcb0d0c09a48ab",
    maxPixels=2300 * 2300,
    measured="2300 x 2300 ran and 2430 x 2430 ended in a GPU error on this laptop's "
             "RTX 5050 (8 GB), measure-uc1.py sizes, 2026-12-21; "
             "docs/development/uc1_performance.md",
)

# SLIA-027, decided by the project owner. A run on the 1080 x 1080 LCTF cube
# took 2.7 s at SLIA-033, including process start and CUDA setup.
RUN_TIMEOUT_SEC = 60
KILL_WAIT_MS = 5000
# How long `cancel` waits for a program that has ended to have its output read
# and the lock released (SLIA-048).
FINISH_WAIT_SEC = 10.0

# Byte sizes of the staged model for UC1_MODEL_BAND_COUNT bands and six binary
# classifiers (uc1_runner.MODEL_FILE_SIZES): float32 throughout, except
# label.bin, which holds four int32 class labels.
SVM_BINARY_CLASSIFIER_COUNT = 6
SVM_CLASS_COUNT = 4
MODEL_FILE_SIZES = {
    "w_vector.bin": UC1_MODEL_BAND_COUNT * SVM_BINARY_CLASSIFIER_COUNT * 4,
    "ProbA.bin": SVM_BINARY_CLASSIFIER_COUNT * 4,
    "ProbB.bin": SVM_BINARY_CLASSIFIER_COUNT * 4,
    "rho.bin": SVM_BINARY_CLASSIFIER_COUNT * 4,
    "label.bin": SVM_CLASS_COUNT * 4,
}

# QProcess enum values, mirrored so the logic can be driven by a stand-in.
PROCESS_NOT_RUNNING = 0
PROCESS_CRASH_EXIT = 1
PROCESS_FAILED_TO_START = 0

REPOSITORY_MARKER_FILE = "AGENTS.md"
REPOSITORY_MARKER_DIRECTORY = Path("extensions") / "SLIAFlow"


class Uc1RunError(RuntimeError):
    """The UC1 run could not be started, completed or trusted."""


def findRepositoryRoot(start) -> Path:
    """Find the repository from a file inside it.

    `slicer.app.applicationDirPath` is the Slicer build's `bin/Release`, not the
    repository, and the module runs both from `extensions/SLIAFlow/SLIAFlow` and
    from the copy under `build/SLIAFlow`. Both sit inside the repository, so
    its root is found by walking up from this module's own location.
    """
    path = Path(start).resolve()
    for candidate in (path, *path.parents):
        if (candidate / REPOSITORY_MARKER_FILE).is_file() and (
            candidate / REPOSITORY_MARKER_DIRECTORY
        ).is_dir():
            return candidate
    raise Uc1RunError(_(
        "No SLIAFlow repository contains {path}: no parent folder holds both {markerFile} and "
        "{markerDirectory}."
    ).format(path=path, markerFile=REPOSITORY_MARKER_FILE,
             markerDirectory=REPOSITORY_MARKER_DIRECTORY))


def assertUc1PathsFit(case) -> None:
    """Refuse a `Uc1Input` whose paths UC1 would truncate.

    They depend on the capture's ID, not on the build, so Capture checks them
    before freezing anything, and again before the run starts.
    """
    # UC1 builds each path as "<argument>/<file>" and "output/<case>/<file>".
    paths = [f"{case.folder}/{fileName}" for fileName in INPUT_FILE_NAMES]
    paths.append(f"{OUTPUT_DIRECTORY_NAME}/{case.name}/{LONGEST_OUTPUT_FILE_NAME}")
    for path in paths:
        if len(path) >= MAX_PATH_LENGTH:
            raise Uc1RunError(_(
                "The path {path} is {length} characters. UC1 keeps at most {limit} "
                "({bufferSize}-byte buffers) and would read or write a truncated path without "
                "failing. Move the repository, or give the cube's folder a shorter name."
            ).format(path=path, length=len(path), limit=MAX_PATH_LENGTH - 1,
                     bufferSize=MAX_PATH_LENGTH))


def assertUc1SizeFits(build, name: str, samples: int, lines: int) -> None:
    """Refuse a cube larger than UC1 was measured to run on the build in use.

    Like the paths, this is checked when Capture is pressed, before anything is
    frozen, and again before the run starts.
    """
    limit = UC1_SIZE_LIMIT
    identity = build.identity
    if identity is None:
        raise Uc1RunError(_(
            "The UC1 build in {root} has no {file}, so the largest cube it can run is not known. "
            "Build it with {script}."
        ).format(root=build.root, file=BUILD_IDENTITY_FILE_NAME, script=BUILD_SCRIPT_HINT))
    if identity != limit.build:
        raise Uc1RunError(_(
            "The UC1 build in {root} is build {identity}, but the largest cube UC1 runs was "
            "measured on build {measuredBuild} only. Measure this build with {measureScript} "
            "sizes and record its limit in UC1_SIZE_LIMIT before running it."
        ).format(root=build.root, identity=identity, measuredBuild=limit.build,
                 measureScript=MEASURE_SCRIPT_HINT))
    pixels = samples * lines
    if pixels > limit.maxPixels:
        raise Uc1RunError(_(
            "Cube {case} is {lines} lines x {samples} samples ({pixels} pixels). UC1 was "
            "measured to run up to {limit} pixels on this build ({measured}); a larger cube "
            "ends in a GPU error."
        ).format(case=name, lines=lines, samples=samples, pixels=f"{pixels:,}",
                 limit=f"{limit.maxPixels:,}", measured=limit.measured))


# ----------------------------------------------------------------------
# Processes, by ID and creation time (Windows)
#
# A process ID can be given to another process once its owner has ended, so a
# process is named by its ID and its creation time together (SLIA-048).
# ----------------------------------------------------------------------

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def _kernel32():
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    return kernel32


def runningProcessCreationTime(processId) -> int | None:
    """The creation time of the running process of this ID (FILETIME ticks), or None.

    None when no process of the ID runs, or when it cannot be asked; always
    None outside Windows.
    """
    if os.name != "nt" or not processId:
        return None
    import ctypes

    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(processId))
    if not handle:
        return None
    try:
        code = ctypes.c_uint32()
        if not kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
            return None
        if code.value != _STILL_ACTIVE:
            return None
        times = [ctypes.c_uint64() for _index in range(4)]
        if not kernel32.GetProcessTimes(ctypes.c_void_p(handle),
                                        *(ctypes.byref(value) for value in times)):
            return None
        return times[0].value
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def processRuns(processId, creationTime) -> bool:
    """Whether the process of this ID and creation time still runs."""
    current = runningProcessCreationTime(processId)
    return current is not None and current == int(creationTime)


def runningProcessesOf(executable) -> list:
    """The IDs of the running processes started from this program file (Windows)."""
    if os.name != "nt":
        return []
    import ctypes

    kernel32 = _kernel32()
    target = os.path.normcase(os.path.abspath(str(executable)))
    capacity = 4096
    while True:
        ids = (ctypes.c_uint32 * capacity)()
        written = ctypes.c_uint32()
        if not kernel32.K32EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(written)):
            raise OSError(ctypes.get_last_error(), "The running processes could not be listed.")
        if written.value < ctypes.sizeof(ids):
            break
        capacity *= 2
    found = []
    for processId in ids[:written.value // ctypes.sizeof(ctypes.c_uint32)]:
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, processId)
        if not handle:
            continue
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            size = ctypes.c_uint32(len(buffer))
            code = ctypes.c_uint32()
            if (kernel32.QueryFullProcessImageNameW(ctypes.c_void_p(handle), 0, buffer,
                                                    ctypes.byref(size))
                    and kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
                    and code.value == _STILL_ACTIVE
                    and os.path.normcase(buffer.value) == target):
                found.append(int(processId))
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    return found


def _lockRecord(**fields) -> bytes:
    return "".join(f"{key}={value}\n" for key, value in fields.items()).encode("ascii")


def readLockRecord(path) -> dict:
    """The lock's fields, as written by `LockedBuild`. A lock of another writer has fewer."""
    record = {}
    for line in Path(path).read_text(encoding="ascii", errors="replace").splitlines():
        key, separator, value = line.partition("=")
        if separator:
            record[key.strip()] = value.strip()
    return record


class LockedBuild:
    """A staged build that one run at a time holds, through a lock file in its root.

    The lock records its owner (this process) and, once started, the
    algorithm's program, each by process ID and creation time. A subclass
    gives `LOCK_FILE_NAME`, `PROGRAM_NAME`, `executablePath` and the errors it
    refuses with.
    """

    LOCK_FILE_NAME = ""
    # The algorithm, as messages name it: "UC1", "UC2".
    PROGRAM_NAME = ""

    def __init__(self, root) -> None:
        self.root = Path(root)
        # What the lock this object holds says of its owner.
        self._lockOwner: dict = {}

    @property
    def lockPath(self) -> Path:
        return self.root / self.LOCK_FILE_NAME

    @property
    def executablePath(self) -> Path:
        raise NotImplementedError

    def lockHeldError(self) -> Exception:
        """The refusal when another run holds the lock."""
        raise NotImplementedError

    def lockWriteError(self, error) -> Exception:
        """The refusal when the lock could not be written."""
        raise NotImplementedError

    def acquireLock(self) -> None:
        """Hold the staged build for this run, or refuse. Never takes over a lock."""
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(self.lockPath, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as error:
            raise self.lockHeldError() from error
        try:
            try:
                created = runningProcessCreationTime(os.getpid())
                self._lockOwner = {"owner": os.getpid(), "ownerCreated": created or ""}
                os.write(descriptor, _lockRecord(**self._lockOwner))
            finally:
                os.close(descriptor)
        except OSError as error:
            # The file exists but this run never became its holder: the caller
            # sets its lock as held only once acquireLock returns, so nothing
            # would release it and every later run would refuse against a lock
            # no run is behind. Remove what this call created before refusing.
            # This is not the stale-lock case, which `reclaimLock` handles: here
            # the holder is known and is this process.
            self.releaseLock()
            raise self.lockWriteError(error) from error

    def recordProgram(self, processId) -> None:
        """Add the program, once started, to the lock this object holds. Never creates it."""
        created = runningProcessCreationTime(processId)
        try:
            with open(self.lockPath, "r+b") as stream:
                stream.truncate()
                stream.write(_lockRecord(**self._lockOwner, program=int(processId),
                                         programCreated=created or ""))
        except OSError:
            logging.exception("SLIAFlow: %s's process could not be added to %s",
                              self.PROGRAM_NAME, self.lockPath)

    def stampLock(self) -> float:
        """Stamp the held lock now and return the time as the freshness reference.

        Same clock and same volume as the outputs.
        """
        os.utime(self.lockPath, None)
        return self.lockPath.stat().st_mtime

    def releaseLock(self) -> None:
        try:
            self.lockPath.unlink()
        except OSError:
            pass


def reclaimLock(build: LockedBuild, owners=None) -> tuple:
    """Delete a lock left by a killed run, once nothing can still use the build: (done, why).

    The lock is deleted only when all of these hold:

    - `LockedBuild` wrote it, so it names its owner by process ID and creation
      time; one written by a check script, or outside Windows, is left;
    - with `owners`, a list of process IDs, its owner is one of them;
    - neither its owner nor the program recorded in it runs. A program
      recorded without its creation time counts as running if any process
      has its ID;
    - no process runs from the build's executable, which also covers a
      program its owner was starting when it was killed, and never recorded;
    - the lock has not changed since it was read.

    True also when there is no lock.
    """
    path = build.lockPath
    try:
        before = path.read_bytes()
    except FileNotFoundError:
        return True, f"{path} does not exist: there is nothing to reclaim."
    except OSError as error:
        return False, f"{path} could not be read: {error}"
    record = readLockRecord(path)
    keep = f"Delete it by hand once no {build.executablePath.name} runs."
    owner, ownerCreated = record.get("owner", ""), record.get("ownerCreated", "")
    if os.name != "nt" or not owner.isdigit() or not ownerCreated.isdigit():
        return False, (f"{path} does not name the process that holds it and when that process "
                       f"started, so it is left. {keep}")
    if owners is not None and int(owner) not in {int(value) for value in owners}:
        return False, f"{path} is held by process {owner}, which is not one of {list(owners)}."
    if processRuns(owner, ownerCreated):
        return False, f"Process {owner}, which holds {path}, still runs."
    program, programCreated = record.get("program", ""), record.get("programCreated", "")
    if program.isdigit():
        if programCreated.isdigit():
            programRuns = processRuns(program, programCreated)
        else:
            programRuns = runningProcessCreationTime(program) is not None
        if programRuns:
            return False, (f"{build.PROGRAM_NAME}'s program, process {program}, may still run, "
                           f"so {path} stays.")
    try:
        running = runningProcessesOf(build.executablePath)
    except OSError as error:
        return False, f"The running processes could not be listed ({error}), so {path} stays."
    if running:
        return False, (f"{build.executablePath} still runs (process "
                       f"{', '.join(map(str, running))}), so {path} stays.")
    try:
        if path.read_bytes() != before:
            return False, f"{path} changed while it was checked; it is left."
        path.unlink()
    except FileNotFoundError:
        return True, f"{path} was deleted meanwhile."
    except OSError as error:
        return False, f"{path} could not be deleted: {error}"
    return True, (f"{path} was left by process {owner}, which has ended, and no "
                  f"{build.PROGRAM_NAME} runs: it is deleted.")


class Uc1Build(LockedBuild):
    """The staged UC1 tree, laid out the way the binary's relative paths require."""

    LOCK_FILE_NAME = LOCK_FILE_NAME
    PROGRAM_NAME = "UC1"

    @classmethod
    def forRepository(cls, repositoryRoot) -> "Uc1Build":
        return cls(Path(repositoryRoot) / BUILD_ROOT_RELATIVE_PATH)

    @property
    def sourceDirectory(self) -> Path:
        return self.root / SOURCE_RELATIVE_PATH

    @property
    def svmModelDirectory(self) -> Path:
        return self.root / SVM_MODEL_DIRECTORY_NAME

    @property
    def executablePath(self) -> Path:
        return self.sourceDirectory / EXECUTABLE_NAME

    @property
    def outputDirectory(self) -> Path:
        return self.sourceDirectory / OUTPUT_DIRECTORY_NAME

    @property
    def rgbOutputDirectory(self) -> Path:
        return self.outputDirectory / RGB_DIRECTORY_NAME

    @property
    def inputDirectory(self) -> Path:
        """Where the cube UC1 reads is written, one folder per cube (gitignored)."""
        return self.root / INPUT_DIRECTORY_NAME

    def caseOutputDirectory(self, caseName: str) -> Path:
        return self.outputDirectory / caseName

    @property
    def identityPath(self) -> Path:
        return self.root / BUILD_IDENTITY_FILE_NAME

    @property
    def parametersPath(self) -> Path:
        return self.sourceDirectory / PARAMETERS_FILE_NAME

    def identityFields(self) -> dict | None:
        """Every `key = value` line of the identity file, or None without one."""
        try:
            text = self.identityPath.read_text(encoding="ascii", errors="replace")
        except OSError:
            return None
        fields = {}
        for line in text.splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip() and value.strip():
                fields.setdefault(key.strip(), value.strip())
        return fields

    @property
    def identity(self) -> str | None:
        """The build's `build = ` line, as build-uc1.ps1 wrote it, or None without one."""
        return (self.identityFields() or {}).get(BUILD_IDENTITY_KEY)

    @property
    def device(self) -> str | None:
        """The UUID of the GPU build-uc1.ps1 checked this build on, or None."""
        return (self.identityFields() or {}).get(BUILD_IDENTITY_DEVICE_KEY)

    def assertMatchesIdentity(self) -> None:
        """Refuse a build whose staged files are not the ones its identity was written for.

        The identity is a file beside the build. A rebuilt or copied executable,
        or a changed parameters.txt, would otherwise carry the measured build's
        name, and its size limit, without being that build.
        """
        fields = self.identityFields() or {}
        for fileName in IDENTITY_FINGERPRINTED_FILE_NAMES:
            path = self.sourceDirectory / fileName
            recorded = fields.get(fileName)
            try:
                actual = _sha256(path)
            except OSError:
                actual = None
            if recorded is None or actual != recorded.lower():
                raise Uc1RunError(_(
                    "{file} in {directory} is not the file {identityFile} was written for: it is "
                    "missing or has changed since the build, or the identity predates this check. "
                    "The size measured for build {build} does not apply to it. Rebuild with "
                    "{script}."
                ).format(file=fileName, directory=self.sourceDirectory,
                         identityFile=BUILD_IDENTITY_FILE_NAME,
                         build=fields.get(BUILD_IDENTITY_KEY), script=BUILD_SCRIPT_HINT))
        if not fields.get(BUILD_IDENTITY_DEVICE_KEY):
            raise Uc1RunError(_(
                "{identityFile} in {root} does not name the GPU the build was checked on, so UC1 "
                "cannot be kept to it. Rebuild with {script}."
            ).format(identityFile=BUILD_IDENTITY_FILE_NAME, root=self.root,
                     script=BUILD_SCRIPT_HINT))

    def processEnvironment(self) -> dict:
        """The variables UC1 is started with on top of the caller's: its GPU only."""
        return {CUDA_DEVICE_VARIABLE: self.device}

    def assertRunnable(self, case) -> None:
        """Name what is missing or unsafe before anything is started.

        `case` is the `Uc1Input` of the run: the configured cube and the folder
        its mapped copy is written to.
        """
        # The cube was described when Capture was pressed, not now. Re-read it
        # here, the last moment before the lock is taken, so a cube that was
        # edited or truncated since is refused instead of run on.
        try:
            assertUc1InputUnchanged(case)
        except (CalibratedCubeError, OSError) as error:
            raise Uc1RunError(str(error)) from error
        if not self.executablePath.is_file():
            raise Uc1RunError(_("{executable} is not in {directory}. Build it with {script}.").format(
                executable=EXECUTABLE_NAME, directory=self.sourceDirectory, script=BUILD_SCRIPT_HINT
            ))
        if not self.svmModelDirectory.is_dir():
            raise Uc1RunError(_(
                "{model} is not in {root}. UC1 opens it as ../../{model} from {directory}. "
                "Re-stage the build with {script}."
            ).format(model=SVM_MODEL_DIRECTORY_NAME, root=self.root,
                     directory=self.sourceDirectory, script=BUILD_SCRIPT_HINT))
        for fileName, expectedSize in MODEL_FILE_SIZES.items():
            path = self.svmModelDirectory / fileName
            actualSize = path.stat().st_size if path.is_file() else None
            if actualSize != expectedSize:
                if actualSize is None:
                    found = _("missing")
                else:
                    found = _("{size} bytes").format(size=actualSize)
                raise Uc1RunError(_(
                    "The SVM model file {file} is {found}, but must be {expected} bytes for "
                    "{bands} bands. UC1 would classify against uninitialised weights. Re-stage "
                    "the build with {script}."
                ).format(file=fileName, found=found, expected=expectedSize,
                         bands=UC1_MODEL_BAND_COUNT, script=BUILD_SCRIPT_HINT))
        if case.bands != UC1_MODEL_BAND_COUNT:
            raise Uc1RunError(_(
                "Cube {case} is mapped to {bands} bands, but the staged SVM model is sized for "
                "{modelBands}."
            ).format(case=case.name, bands=case.bands, modelBands=UC1_MODEL_BAND_COUNT))
        assertUc1PathsFit(case)
        assertUc1SizeFits(self, case.name, case.samples, case.lines)
        # Here, not when Capture is pressed: like a missing executable, a
        # changed one is a build problem, and the cube is still shown.
        self.assertMatchesIdentity()

    def lockHeldError(self) -> Exception:
        return Uc1RunError(_(
            "{lock} exists, so another UC1 run holds {root}. Wait for it to finish. If no UC1 "
            "run is active, delete {lockName} and press Capture again."
        ).format(lock=self.lockPath, root=self.root, lockName=LOCK_FILE_NAME))

    def lockWriteError(self, error) -> Exception:
        return Uc1RunError(_(
            "The UC1 build lock {lock} could not be written: {error}"
        ).format(lock=self.lockPath, error=error))

    def prepareOutputs(self, case) -> None:
        """Remove this case's previous outputs and the shared channel files."""
        caseOutput = self.caseOutputDirectory(case.name)
        if caseOutput.is_dir():
            shutil.rmtree(caseOutput)
        for fileName in CHANNEL_FILE_NAMES:
            try:
                (self.rgbOutputDirectory / fileName).unlink()
            except FileNotFoundError:
                pass
        self.rgbOutputDirectory.mkdir(parents=True, exist_ok=True)

    def prepareInput(self, case) -> None:
        """Write the mapped cube UC1 is given, or refuse the run saying why."""
        try:
            writeUc1Input(case)
        except CalibratedCubeError as error:
            raise Uc1RunError(str(error)) from error


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as reader:
        for block in iter(lambda: reader.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def collectOutputs(build: Uc1Build, case, runStartTime: float, hashes: dict | None = None) -> dict:
    """Read all five outputs of one run, or refuse the run as a whole.

    Returned in OUTPUT_FILE_NAMES order as (lines, samples, 3) uint8 RGB arrays,
    top row first. Each file is read once; with `hashes`, the SHA-256 of the
    bytes decoded, upper case, is put in it under the file's name (SLIA-049).
    Called with the build lock held, so no other run replaces a file in between.
    """
    outputs = {}
    outputDirectory = build.caseOutputDirectory(case.name)
    for fileName in OUTPUT_FILE_NAMES:
        path = outputDirectory / fileName
        if not path.is_file():
            raise Uc1RunError(_("UC1 did not write {file} for cube {case} ({path}).").format(
                file=fileName, case=case.name, path=path
            ))
        modifiedTime = path.stat().st_mtime
        if modifiedTime < runStartTime:
            raise Uc1RunError(_(
                "{file} for cube {case} was last written {seconds} s before this run "
                "started, so it belongs to an earlier run."
            ).format(file=fileName, case=case.name, seconds=f"{runStartTime - modifiedTime:.1f}"))
        try:
            data = path.read_bytes()
            outputs[fileName] = decodeUc1Bmp(data, case.samples, case.lines)
        except (BmpFormatError, OSError) as error:
            # The reader's own detail names header fields and byte counts; it
            # is kept as written, inside a translated sentence.
            raise Uc1RunError(_("{file} for cube {case} is not a valid UC1 image: {error}").format(
                file=fileName, case=case.name, error=error
            )) from error
        if hashes is not None:
            hashes[fileName] = hashlib.sha256(data).hexdigest().upper()
    return outputs


def _toText(raw) -> str:
    """PythonQt returns a QByteArray or bytes, depending on the version."""
    if isinstance(raw, str):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
    elif hasattr(raw, "data"):
        data = bytes(raw.data())
    else:
        data = bytes(raw)
    return data.decode("utf-8", "replace")


@dataclass(frozen=True)
class ProcessOutcome:
    exitCode: int | None
    crashed: bool
    timedOut: bool
    failedToStart: bool
    stdout: str
    stderr: str


class OwnedProcess:
    """One child process that this object starts, times out and always ends.

    `onFinished` is called once, with a ProcessOutcome, when the process exits,
    fails to start or times out. `kill` ends it without calling `onFinished`.
    `logLabel` names the process in the log lines its output is copied to.
    """

    FINISHED_SIGNAL = "finished(int,QProcess::ExitStatus)"
    ERROR_SIGNAL = "errorOccurred(QProcess::ProcessError)"
    STDOUT_SIGNAL = "readyReadStandardOutput()"
    STDERR_SIGNAL = "readyReadStandardError()"

    def __init__(self, onFinished, *, processFactory=None, timeoutSec=RUN_TIMEOUT_SEC,
                 logLabel="uc1") -> None:
        self._onFinished = onFinished
        self._processFactory = processFactory
        self._timeoutSec = float(timeoutSec)
        self._logLabel = logLabel
        self._process = None
        self._timer = None
        self._slots = {}
        self._stdout = ""
        self._stderr = ""

    @property
    def running(self) -> bool:
        return self._process is not None

    def start(self, program: str, arguments, workingDirectory: str, environment=None) -> None:
        """Start `program`. `environment` holds variables set on top of Slicer's own."""
        import qt

        if self._process is not None:
            raise Uc1RunError(_("This process is already running."))
        factory = self._processFactory if self._processFactory is not None else qt.QProcess
        process = factory()
        self._process = process
        self._stdout = ""
        self._stderr = ""
        # Bound methods are held so the same objects can be disconnected.
        self._slots = {
            self.FINISHED_SIGNAL: self._onProcessFinished,
            self.ERROR_SIGNAL: self._onProcessError,
            self.STDOUT_SIGNAL: self._readStdout,
            self.STDERR_SIGNAL: self._readStderr,
        }
        for signal, slot in self._slots.items():
            process.connect(signal, slot)
        process.setWorkingDirectory(workingDirectory)
        if environment:
            processEnvironment = qt.QProcessEnvironment.systemEnvironment()
            for name, value in environment.items():
                processEnvironment.insert(name, value)
            process.setProcessEnvironment(processEnvironment)

        timer = qt.QTimer()
        timer.setSingleShot(True)
        timer.connect("timeout()", self._onTimeout)
        self._timer = timer
        timer.start(max(1, int(self._timeoutSec * 1000.0)))

        logging.info("SLIAFlow: starting %s %s in %s", program, " ".join(arguments), workingDirectory)
        process.start(program, list(arguments))

    def kill(self) -> None:
        self._end(kill=True)

    def _readStdout(self) -> None:
        if self._process is not None:
            self._stdout += self._logged(_toText(self._process.readAllStandardOutput()),
                                         self._logLabel)

    def _readStderr(self) -> None:
        if self._process is not None:
            self._stderr += self._logged(_toText(self._process.readAllStandardError()),
                                         f"{self._logLabel}!")

    @staticmethod
    def _logged(text: str, label: str) -> str:
        for line in text.splitlines():
            if line.strip():
                logging.info("SLIAFlow [%s] %s", label, line.rstrip())
        return text

    def _onProcessFinished(self, exitCode, exitStatus) -> None:
        if self._process is None:
            return
        crashed = int(exitStatus) == PROCESS_CRASH_EXIT
        self._complete(exitCode=None if crashed else int(exitCode), crashed=crashed)

    def _onProcessError(self, error) -> None:
        # A process that never started produces no finished signal. Every other
        # error is followed by finished, which reports it.
        if self._process is not None and int(error) == PROCESS_FAILED_TO_START:
            self._complete(exitCode=None, failedToStart=True)

    def _onTimeout(self) -> None:
        if self._process is not None:
            self._complete(exitCode=None, timedOut=True, kill=True)

    def _complete(self, *, exitCode, crashed=False, timedOut=False, failedToStart=False,
                  kill=False) -> None:
        self._end(kill=kill)
        outcome = ProcessOutcome(exitCode, crashed, timedOut, failedToStart, self._stdout, self._stderr)
        self._onFinished(outcome)

    def _end(self, *, kill: bool) -> None:
        """Stop the timer, drain and disconnect, and kill if asked. Idempotent."""
        timer, self._timer = self._timer, None
        if timer is not None:
            timer.stop()
            try:
                timer.disconnect("timeout()", self._onTimeout)
            except Exception:
                pass
        process = self._process
        if process is None:
            return
        self._readStdout()
        self._readStderr()
        self._process = None
        for signal, slot in self._slots.items():
            try:
                process.disconnect(signal, slot)
            except Exception:
                pass
        self._slots = {}
        if kill and int(process.state()) != PROCESS_NOT_RUNNING:
            process.kill()
            process.waitForFinished(KILL_WAIT_MS)
        process.deleteLater()


@dataclass(frozen=True)
class Uc1RunResult:
    success: bool
    case: object
    message: str
    outputs: dict | None
    exitCode: int | None
    stdout: str
    stderr: str
    elapsedSec: float
    # The SHA-256 of each image's bytes as decoded, upper case, by file name.
    outputSha256: dict | None = None


class BuildRun:
    """One run of a staged build: checks, lock, program and output, ended once (SLIA-048).

    `start` raises the build's error when the run is refused, and nothing is
    left behind. Otherwise `onFinished` is called exactly once with the run's
    result, unless `cancel` ends the run first. The lock is released before
    `onFinished` is called, and on `cancel` once the program has ended: if
    `cancel` cannot confirm that, the lock stays and `lockKept` says so.

    Whichever of `cancel` and the program's end comes first takes the run's
    end. If the program has ended and its output is being read when `cancel`
    is called, `cancel` waits until the lock is released (FINISH_WAIT_SEC at
    most, or `lockKept` is set), and `onFinished` is still called.

    `processType` starts the program: `OwnedProcess`, a Qt process, inside
    Slicer; the processes of ADR-0008 give one without Qt. It is called as
    `OwnedProcess` is and has its `start`, `kill` and `running`. One that has
    `processId` has the program recorded in the build lock, for `reclaimLock`.

    A subclass says how one run is checked, prepared, started and read:
    `_assertRunnable`, `_prepare`, `_command`, `_collect` and `_result`, with
    its messages.
    """

    LOG_LABEL = ""

    def __init__(self, build: LockedBuild, onFinished, *, processFactory=None, timeoutSec,
                 processType=None) -> None:
        self.build = build
        self._onFinished = onFinished
        self._processFactory = processFactory
        self._timeoutSec = timeoutSec
        self._processType = processType or OwnedProcess
        self._process = None
        self._lockHeld = False
        self._runStartTime = None
        self._startedAt = None
        # Whichever of `cancel` and the program's end takes the process first
        # handles the run's end. Taking it and marking the end as handled are
        # one step, under this lock.
        self._handoff = threading.Lock()
        self._finishing = False
        self._finishingThread = None
        # Set once the program's end, taken by the callback, released the lock.
        self._finished = threading.Event()
        self.lockKept = False

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.running

    # --- What a subclass gives ---------------------------------------------

    def _assertRunnable(self) -> None:
        raise NotImplementedError

    def _prepare(self) -> None:
        """Under the lock, before the program starts."""

    def _beforeStart(self) -> None:
        """Just before the program is started."""

    def _command(self) -> tuple:
        """(program, arguments, working directory, environment or None)."""
        raise NotImplementedError

    def _preparationError(self, error) -> Exception:
        raise NotImplementedError

    def _processFailure(self, outcome: ProcessOutcome) -> str | None:
        raise NotImplementedError

    def _collect(self, elapsed: float) -> tuple:
        """(payload, message) once the program ended well: payload None if refused."""
        raise NotImplementedError

    def _uncheckedMessage(self, error) -> str:
        raise NotImplementedError

    def _result(self, payload, message: str, outcome: ProcessOutcome, elapsed: float):
        raise NotImplementedError

    # --- The run -----------------------------------------------------------

    def start(self) -> None:
        self._assertRunnable()
        self.build.acquireLock()
        self._lockHeld = True
        try:
            self._prepare()
            self._runStartTime = self.build.stampLock()
            self._startedAt = time.monotonic()
            self._process = self._processType(
                self._onProcessFinished,
                processFactory=self._processFactory,
                timeoutSec=self._timeoutSec,
                logLabel=self.LOG_LABEL,
            )
            self._beforeStart()
            program, arguments, workingDirectory, environment = self._command()
            self._process.start(program, arguments, workingDirectory, environment=environment)
            # Under the hand-off lock, and only while the program's end has not
            # been taken: that end releases the lock.
            programId = getattr(self._process, "processId", None)
            if programId:
                with self._handoff:
                    if self._process is not None:
                        self.build.recordProgram(programId)
        except OSError as error:
            self._abandon()
            raise self._preparationError(error) from error
        except Exception:
            self._abandon()
            raise

    def cancel(self) -> None:
        """End the run: kill and wait, then release the lock; or wait for an end in hand."""
        self._abandon()

    def _takeProcess(self, finishing: bool = False):
        """Take the program, once. With `finishing`, its end is handled by this thread."""
        with self._handoff:
            process, self._process = self._process, None
            if process is not None and finishing:
                self._finishing = True
                self._finishingThread = threading.get_ident()
        return process

    def _abandon(self) -> None:
        process = self._takeProcess()
        if process is None:
            if self._finishing:
                self._awaitFinish()
            elif not self.lockKept:
                # No program was started, or the run is over: nothing uses the build.
                self._releaseLock()
            return
        process.kill()
        if process.running:
            # The program may still use the build: the lock is not released.
            self.lockKept = True
            logging.error("SLIAFlow: %s did not end when it was stopped; %s stays",
                          self.build.PROGRAM_NAME, self.build.lockPath)
            return
        self._releaseLock()

    def _awaitFinish(self) -> None:
        """Wait for the program's end, being handled, to read the output and release the lock."""
        if self._finishingThread == threading.get_ident():
            # Called from that end itself: waiting here would never end.
            return
        if not self._finished.wait(FINISH_WAIT_SEC):
            self.lockKept = True
            logging.error("SLIAFlow: %s's output was still being read when the run was stopped; "
                          "%s may stay", self.build.PROGRAM_NAME, self.build.lockPath)

    def _releaseLock(self) -> None:
        if self._lockHeld:
            self._lockHeld = False
            self.build.releaseLock()

    def _onProcessFinished(self, outcome: ProcessOutcome) -> None:
        if self._takeProcess(finishing=True) is None:
            return
        elapsed = time.monotonic() - (self._startedAt or time.monotonic())
        payload = None
        try:
            message = self._processFailure(outcome)
            if message is None:
                payload, message = self._collect(elapsed)
        except Exception as error:
            # Validating the output reads the filesystem, so it can fail in
            # ways the checks do not turn into a refusal: a denied output
            # folder, a volume that went away, a disc error. This is the last
            # point at which the run can be reported. An exception raised out
            # of the process-finished callback reaches Qt's signal dispatch,
            # which drops it, so onFinished would never run and the module
            # would stay in its capturing state with LiveView frozen for the
            # rest of the session. Report it as a failed run instead.
            logging.exception("SLIAFlow: the %s output could not be validated",
                              self.build.PROGRAM_NAME)
            payload = None
            message = self._uncheckedMessage(error)
        finally:
            self._releaseLock()
            self._finished.set()
        self._onFinished(self._result(payload, message, outcome, elapsed))


class Uc1Run(BuildRun):
    """One UC1 run on the configured cube: input, checks, lock, process and outputs.

    As `BuildRun`. The mapped cube UC1 reads is written under the lock, and the
    five images are read and checked together: `onFinished` gets all five, or
    none and the reason.
    """

    STAGE_RUNNING = "running"
    STAGE_VALIDATING = "validating"
    LOG_LABEL = "uc1"

    def __init__(self, build: Uc1Build, case, onFinished, *, processFactory=None,
                 timeoutSec=RUN_TIMEOUT_SEC, onStage=None, processType=None) -> None:
        super().__init__(build, onFinished, processFactory=processFactory,
                         timeoutSec=timeoutSec, processType=processType)
        self.case = case
        self._onStage = onStage

    def _stage(self, stage: str) -> None:
        if self._onStage is not None:
            self._onStage(stage)

    def _assertRunnable(self) -> None:
        self.build.assertRunnable(self.case)

    def _prepare(self) -> None:
        self.build.prepareOutputs(self.case)
        # Written under the lock, so two runs never write one folder at once.
        self.build.prepareInput(self.case)

    def _beforeStart(self) -> None:
        self._stage(self.STAGE_RUNNING)

    def _command(self) -> tuple:
        return (str(self.build.executablePath), [str(self.case.folder)],
                str(self.build.sourceDirectory), self.build.processEnvironment())

    def _preparationError(self, error) -> Exception:
        return Uc1RunError(_("The UC1 run on cube {case} could not be prepared: {error}").format(
            case=self.case.name, error=error
        ))

    def _collect(self, elapsed: float) -> tuple:
        self._stage(self.STAGE_VALIDATING)
        hashes = {}
        try:
            outputs = collectOutputs(self.build, self.case, self._runStartTime, hashes)
        except Uc1RunError as error:
            return None, str(error)
        return (outputs, hashes), _("UC1 finished on cube {case} in {seconds} s.").format(
            case=self.case.name, seconds=f"{elapsed:.1f}"
        )

    def _uncheckedMessage(self, error) -> str:
        return _(
            "UC1 finished on cube {case}, but its outputs could not be checked: "
            "{error}"
        ).format(case=self.case.name, error=error)

    def _result(self, payload, message: str, outcome: ProcessOutcome, elapsed: float):
        outputs, hashes = payload if payload is not None else (None, None)
        return Uc1RunResult(
            success=outputs is not None,
            case=self.case,
            message=message,
            outputs=outputs,
            exitCode=outcome.exitCode,
            stdout=outcome.stdout,
            stderr=outcome.stderr,
            elapsedSec=elapsed,
            outputSha256=hashes,
        )

    def _processFailure(self, outcome: ProcessOutcome) -> str | None:
        name = self.case.name
        if outcome.failedToStart:
            return _(
                "UC1 could not be started for cube {case}. Check that {executable} exists "
                "and runs; build it with {script}."
            ).format(case=name, executable=self.build.executablePath, script=BUILD_SCRIPT_HINT)
        if outcome.timedOut:
            return _("UC1 timed out after {seconds} s on cube {case} and was stopped.").format(
                seconds=f"{self._timeoutSec:g}", case=name
            )
        if outcome.crashed:
            return _("UC1 crashed on cube {case}. {lastError}").format(
                case=name, lastError=self._lastErrorLine(outcome)
            ).strip()
        cudaError = self._cudaErrorLine(outcome)
        if cudaError is not None:
            # Before the exit code: the images it wrote before the error exist
            # and are fresh, and a build without patch 0004 exits 0 after one.
            return _(
                "UC1 reported a GPU error on cube {case}, so its images cannot be trusted: {line}"
            ).format(case=name, line=cudaError)
        if outcome.exitCode != 0:
            return _("UC1 exited with code {code} on cube {case}. {lastError}").format(
                code=outcome.exitCode, case=name, lastError=self._lastErrorLine(outcome)
            ).strip()
        if PATH_TOO_LONG_MARKER in outcome.stdout or PATH_TOO_LONG_MARKER in outcome.stderr:
            return _(
                "UC1 reported '{marker}' on cube {case} and continued with a truncated "
                "path, so its outputs cannot be trusted. Paths are limited to {limit} characters."
            ).format(marker=PATH_TOO_LONG_MARKER, case=name, limit=MAX_PATH_LENGTH - 1)
        return None

    @staticmethod
    def _cudaErrorLine(outcome: ProcessOutcome) -> str | None:
        """UC1's first `Cuda Error` line, on stderr or stdout, or None."""
        for text in (outcome.stderr, outcome.stdout):
            for line in text.splitlines():
                if CUDA_ERROR_MARKER in line:
                    return line.strip()
        return None

    @staticmethod
    def _lastErrorLine(outcome: ProcessOutcome) -> str:
        lines = [line.strip() for line in outcome.stderr.splitlines() if line.strip()]
        return _("Last error output: {line}").format(line=lines[-1]) if lines else ""
