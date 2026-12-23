"""Run the staged UC2 blood-vessel enhancement on the configured cube, from inside Slicer.

Nothing here computes an enhancement. `uc2_bvmap.exe` is the vendored UC2
component plus the documented patches `scripts/development/build-uc2.ps1`
applies (docs/development/uc2_changes.md). This module starts it as a
background `QProcess` with no shell on the configured cube's folder, waits for
it, and reads back the one PNG it writes. The UC2 process outside Slicer
(SLIA-048, tools/processing) runs it with the same checks, through a process
type and a PNG decoder that need neither Qt nor VTK. The checks around the run are the
ones docs/development/uc2_local_build.md records:

- UC2 is given a folder, not a file. Patch 0001 makes it read
  `LCTF_Calibrated_Cube_Single.hdr` and `.dat` from that folder when the header
  is there, so the configured cube must have exactly those names.
- Patch 0002 reads three fixed band indices, which are 480, 540 and 710 nm only
  on the LCTF grid. A cube whose wavelengths at those indices differ is refused
  before UC2 starts, rather than enhanced on the wrong bands.
- The PNG lands in the process working directory, named after the folder, so
  it is removed before the run and must be newer than the run's start.
- UC2 exits 0 after several failures, so its error lines are read off both
  streams whatever the exit code.
- The staged build is held with `.uc2-runner.lock` for the whole run, as
  `check-uc2.py` does. The lock records its owner, and UC2's program once it
  is started, each by process ID and creation time, so that `reclaimLock`
  can tell a lock left by a killed run from one in use.

UC2 only reads the cube; nothing is written into its folder.
"""

import hashlib
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .SLIAFlowCalibratedCube import CalibratedCubeError, reloadCalibratedCube
from .SLIAFlowUc1Run import OwnedProcess, ProcessOutcome

try:
    from slicer.i18n import tr as _
except ImportError:  # Outside Slicer, messages stay in English.
    def _(text):
        return text

EXECUTABLE_NAME = "uc2_bvmap.exe"
# build-uc2.ps1 copies the MSYS2 runtime beside the binary; without it the
# process fails to start.
RUNTIME_DLL_NAME = "msys-2.0.dll"
BUILD_ROOT_RELATIVE_PATH = Path("build") / "uc2"
SOURCE_DIRECTORY_NAME = "source"
RUN_DIRECTORY_NAME = "run"
LOCK_FILE_NAME = ".uc2-runner.lock"
BUILD_SCRIPT_HINT = "scripts\\development\\build-uc2.ps1"

# The names patch 0001 looks for in the folder UC2 is given.
CALIBRATED_HEADER_NAME = "LCTF_Calibrated_Cube_Single.hdr"
CALIBRATED_DATA_NAME = "LCTF_Calibrated_Cube_Single.dat"
# png_writer.c writes "<output folder>/<folder name>-BVMap.png".
OUTPUT_FILE_SUFFIX = "-BVMap.png"

# Patch 0002's fixed band indices, in the order UC2 reads them, and the
# wavelengths its comments give them on the LCTF grid.
UC2_BANDS = ((4, 480.0), (16, 540.0), (50, 710.0))
WAVELENGTH_TOLERANCE_NM = 0.01
# The fixed visualisation parameters in main.c. UC2 takes no others.
UC2_PARAMETERS = (("high_in", "0.15"), ("high_out", "0.8"), ("gamma", "1"), ("bValue", "3"))

# params.h, for the folder and file paths; png_writer.c, for the output path.
MAX_PATH_LENGTH = 512
MAX_OUTPUT_PATH_LENGTH = 256

# Lines UC2 prints on a failure it does not always exit nonzero for.
ERROR_MARKERS = (
    "Usage:",
    "Error: Directory path is too long!",
    "Error: File path is too long!",
    "Error opening",
    "Error reading",
    "Failed to open file",
    "Unknown format.",
    "Failed to save the image.",
)

# UC2 reads three bands and wrote its map in about 0.3 s on 002-04, now
# S-N-002-04 (SLIA-021).
RUN_TIMEOUT_SEC = 30
# How long `cancel` waits for a program that has ended to have its map read
# and the lock released.
FINISH_WAIT_SEC = 10.0
PNG_COMPONENTS = 3
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class Uc2RunError(RuntimeError):
    """The UC2 run could not be started, completed or trusted."""


def uc2ParametersText() -> str:
    """The fixed bands and parameters UC2 runs with, for the operator and the nodes."""
    bands = ", ".join(f"{nanometres:g}" for _index, nanometres in UC2_BANDS)
    parameters = ", ".join(f"{name} {value}" for name, value in UC2_PARAMETERS)
    return _("bands {bands} nm; {parameters}").format(bands=bands, parameters=parameters)


def decodePngWithVtk(data: bytes, fileName: str) -> np.ndarray:
    """Decode PNG bytes with VTK, as Slicer does: (rows, columns, components) uint8, top row first.

    The bytes, not the file, are decoded, so they are the ones the caller
    hashed (SLIA-048).
    """
    import vtk
    from vtk.util import numpy_support

    data = bytes(data)
    if not data.startswith(PNG_SIGNATURE):
        raise Uc2RunError(_("{file} is not a PNG.").format(file=fileName))
    reader = vtk.vtkPNGReader()
    # VTK reads the buffer in Update; `data` stays referenced until then.
    reader.SetMemoryBuffer(data)
    reader.SetMemoryBufferLength(len(data))
    reader.Update()
    image = reader.GetOutput()
    if reader.GetErrorCode() != 0 or image is None or image.GetPointData().GetScalars() is None:
        raise Uc2RunError(_("{file} could not be decoded.").format(file=fileName))
    columns, rows, depth = image.GetDimensions()
    if image.GetScalarType() != vtk.VTK_UNSIGNED_CHAR or depth != 1:
        raise Uc2RunError(_("{file} is not an 8-bit picture.").format(file=fileName))
    components = image.GetNumberOfScalarComponents()
    pixels = numpy_support.vtk_to_numpy(image.GetPointData().GetScalars())
    # vtkPNGReader puts the file's top row at image row y = rows - 1.
    return np.ascontiguousarray(pixels.reshape(rows, columns, components)[::-1])


def checkBvMap(pixels, fileName: str, lines: int, samples: int) -> np.ndarray:
    """The decoded map as (lines, samples, 3) uint8 RGB, or Uc2RunError saying what it is instead."""
    pixels = np.asarray(pixels)
    if pixels.ndim == 2:
        pixels = pixels[..., np.newaxis]
    rows, columns, components = pixels.shape
    if (pixels.dtype != np.uint8 or components != PNG_COMPONENTS
            or (rows, columns) != (lines, samples)):
        raise Uc2RunError(_(
            "{file} is {columns} x {rows} with {components} channel(s), not the cube's "
            "{samples} x {lines} RGB."
        ).format(file=fileName, columns=columns, rows=rows, components=components,
                 samples=samples, lines=lines))
    return pixels


def decodeBvMap(data: bytes, fileName: str, lines: int, samples: int, decode=None) -> np.ndarray:
    """UC2's PNG bytes as (lines, samples, 3) uint8 RGB, top row first, or refuse them.

    `decode(data, fileName)` returns (rows, columns, components) uint8, top row
    first, in the file's channel order. VTK's by default; the UC2 process,
    which has no VTK, gives OpenCV's (SLIA-048). The checks are the same.
    """
    pixels = (decode or decodePngWithVtk)(data, fileName)
    return checkBvMap(pixels, fileName, lines, samples)


def readBvMapPng(path, lines: int, samples: int, decode=None) -> np.ndarray:
    """Read UC2's PNG as decodeBvMap does."""
    return decodeBvMap(Path(path).read_bytes(), Path(path).name, lines, samples, decode)


# ----------------------------------------------------------------------
# Processes, by ID and creation time (Windows)
#
# A process ID can be given to another process once its owner has ended, so a
# process is named by its ID and its creation time together.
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
    """The lock's fields, as written by `Uc2Build`. A lock of another writer has fewer."""
    record = {}
    for line in Path(path).read_text(encoding="ascii", errors="replace").splitlines():
        key, separator, value = line.partition("=")
        if separator:
            record[key.strip()] = value.strip()
    return record


class Uc2Build:
    """The staged UC2 tree: the binary, its runtime, and the folder it writes into."""

    def __init__(self, root) -> None:
        self.root = Path(root)
        # What the lock this object holds says of its owner.
        self._lockOwner: dict = {}

    @classmethod
    def forRepository(cls, repositoryRoot) -> "Uc2Build":
        return cls(Path(repositoryRoot) / BUILD_ROOT_RELATIVE_PATH)

    @property
    def sourceDirectory(self) -> Path:
        return self.root / SOURCE_DIRECTORY_NAME

    @property
    def executablePath(self) -> Path:
        return self.sourceDirectory / EXECUTABLE_NAME

    @property
    def runDirectory(self) -> Path:
        return self.root / RUN_DIRECTORY_NAME

    @property
    def lockPath(self) -> Path:
        return self.root / LOCK_FILE_NAME

    def outputPath(self, cube) -> Path:
        return self.runDirectory / self.outputFileName(cube)

    @classmethod
    def outputFileName(cls, cube) -> str:
        """The map's name: UC2 names it after the folder it is given.

        That is the cube's folder as found on disk, which differs from the
        capture's ID when the capture's folder links to one of another name.
        """
        return f"{Path(cls.argument(cube)).name}{OUTPUT_FILE_SUFFIX}"

    @staticmethod
    def argument(cube) -> str:
        """The folder UC2 is given, with forward slashes as `check-uc2.py` gives it."""
        return cube.headerPath.parent.as_posix()

    def assertRunnable(self, cube) -> None:
        """Name what is missing or unsafe before anything is started."""
        # The cube was described when Capture was pressed. Describe it again
        # now, so a cube edited or truncated since is refused, not run on.
        try:
            current = reloadCalibratedCube(cube)
        except (CalibratedCubeError, OSError) as error:
            raise Uc2RunError(str(error)) from error
        if current != cube:
            raise Uc2RunError(_(
                "{file} changed on disk after Capture was pressed. Press Capture again."
            ).format(file=cube.headerPath.name))
        if cube.headerPath.name != CALIBRATED_HEADER_NAME or cube.dataPath.name != CALIBRATED_DATA_NAME:
            raise Uc2RunError(_(
                "The blood-vessel enhancement reads {header} and {data} from the cube's folder, "
                "but the configured cube is {actualHeader} and {actualData}."
            ).format(header=CALIBRATED_HEADER_NAME, data=CALIBRATED_DATA_NAME,
                     actualHeader=cube.headerPath.name, actualData=cube.dataPath.name))
        for index, nanometres in UC2_BANDS:
            actual = cube.wavelengths[index] if index < len(cube.wavelengths) else None
            if actual is None or abs(actual - nanometres) > WAVELENGTH_TOLERANCE_NM:
                raise Uc2RunError(_(
                    "The blood-vessel enhancement reads band {index} as {expected:g} nm, but "
                    "band {index} of cube {cube} is {actual}. It is not run on other bands."
                ).format(index=index, expected=nanometres, cube=cube.name,
                         actual=_("missing") if actual is None else f"{actual:g} nm"))
        if not self.executablePath.is_file():
            raise Uc2RunError(_("{executable} is not in {directory}. Build it with {script}.").format(
                executable=EXECUTABLE_NAME, directory=self.sourceDirectory, script=BUILD_SCRIPT_HINT
            ))
        if not (self.sourceDirectory / RUNTIME_DLL_NAME).is_file():
            raise Uc2RunError(_(
                "{dll} is not beside {executable} in {directory}, so it cannot start. Rebuild "
                "with {script}."
            ).format(dll=RUNTIME_DLL_NAME, executable=EXECUTABLE_NAME,
                     directory=self.sourceDirectory, script=BUILD_SCRIPT_HINT))
        inputPath = f"{self.argument(cube)}/{CALIBRATED_HEADER_NAME}"
        outputPath = f"./{self.outputFileName(cube)}"
        for path, limit in ((inputPath, MAX_PATH_LENGTH), (outputPath, MAX_OUTPUT_PATH_LENGTH)):
            if len(path) >= limit:
                raise Uc2RunError(_(
                    "The path {path} is {length} characters; the blood-vessel enhancement keeps "
                    "at most {limit}. Move the repository, or give the cube's folder a shorter "
                    "name."
                ).format(path=path, length=len(path), limit=limit - 1))

    def acquireLock(self) -> None:
        """Hold the staged build for this run, or refuse. Never takes over a lock."""
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(self.lockPath, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as error:
            raise Uc2RunError(_(
                "{lock} exists, so another blood-vessel enhancement run holds {root}. Wait for it "
                "to finish. If none is running, delete {lockName} and press Capture again."
            ).format(lock=self.lockPath, root=self.root, lockName=LOCK_FILE_NAME)) from error
        try:
            try:
                created = runningProcessCreationTime(os.getpid())
                self._lockOwner = {"owner": os.getpid(), "ownerCreated": created or ""}
                os.write(descriptor, _lockRecord(**self._lockOwner))
            finally:
                os.close(descriptor)
        except OSError as error:
            # This call created the file and nothing else will release it.
            self.releaseLock()
            raise Uc2RunError(_("The UC2 build lock {lock} could not be written: {error}").format(
                lock=self.lockPath, error=error)) from error

    def recordProgram(self, processId) -> None:
        """Add UC2's program, once started, to the lock this object holds. Never creates it."""
        created = runningProcessCreationTime(processId)
        try:
            with open(self.lockPath, "r+b") as stream:
                stream.truncate()
                stream.write(_lockRecord(**self._lockOwner, program=int(processId),
                                         programCreated=created or ""))
        except OSError:
            logging.exception("SLIAFlow: UC2's process could not be added to %s", self.lockPath)

    def stampLock(self) -> float:
        """Stamp the held lock now and return the time as the freshness reference."""
        os.utime(self.lockPath, None)
        return self.lockPath.stat().st_mtime

    def releaseLock(self) -> None:
        try:
            self.lockPath.unlink()
        except OSError:
            pass

    def prepareOutput(self, cube) -> None:
        """Remove this cube's previous map, so only this run's can be read."""
        self.runDirectory.mkdir(parents=True, exist_ok=True)
        try:
            self.outputPath(cube).unlink()
        except FileNotFoundError:
            pass


def reclaimLock(build: Uc2Build, owners=None) -> tuple:
    """Delete a lock left by a killed run, once nothing can still use the build: (done, why).

    The lock is deleted only when all of these hold:

    - `Uc2Build` wrote it, so it names its owner by process ID and creation
      time; one written by a check script, or outside Windows, is left;
    - with `owners`, a list of process IDs, its owner is one of them;
    - neither its owner nor UC2's program recorded in it runs. A program
      recorded without its creation time counts as running if any process
      has its ID;
    - no process runs from the build's `uc2_bvmap.exe`, which also covers a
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
    keep = f"Delete it by hand once no {EXECUTABLE_NAME} runs."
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
            return False, f"UC2's program, process {program}, may still run, so {path} stays."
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
    return True, (f"{path} was left by process {owner}, which has ended, and no UC2 runs: "
                  "it is deleted.")


def collectOutput(build: Uc2Build, cube, runStartTime: float, decode=None) -> tuple:
    """(pixels, SHA-256) of the map of one run, or Uc2RunError. `decode` is as for decodeBvMap.

    The file is read once: the hash is that of the bytes decoded. Called with
    the build lock held, so no other run replaces the file in between.
    """
    path = build.outputPath(cube)
    if not path.is_file():
        raise Uc2RunError(_("UC2 did not write {file} for cube {cube} ({path}).").format(
            file=path.name, cube=cube.name, path=path))
    modifiedTime = path.stat().st_mtime
    if modifiedTime < runStartTime:
        raise Uc2RunError(_(
            "{file} for cube {cube} was last written {seconds} s before this run started, so it "
            "belongs to an earlier run."
        ).format(file=path.name, cube=cube.name, seconds=f"{runStartTime - modifiedTime:.1f}"))
    try:
        data = path.read_bytes()
    except OSError as error:
        raise Uc2RunError(_("{file} for cube {cube} could not be read: {error}").format(
            file=path.name, cube=cube.name, error=error)) from error
    digest = hashlib.sha256(data).hexdigest().upper()
    return decodeBvMap(data, path.name, cube.lines, cube.samples, decode), digest


@dataclass(frozen=True)
class Uc2RunResult:
    success: bool
    cube: object
    message: str
    image: np.ndarray | None
    exitCode: int | None
    stdout: str
    stderr: str
    elapsedSec: float
    # The SHA-256 of the PNG bytes the map was decoded from, upper case.
    outputSha256: str | None = None


class Uc2Run:
    """One UC2 run on the configured cube: checks, lock, process and output.

    `start` raises Uc2RunError when the run is refused, and nothing is left
    behind. Otherwise `onFinished` is called exactly once with a Uc2RunResult,
    unless `cancel` ends the run first. The lock is released before
    `onFinished` is called, and on `cancel` once the program has ended: if
    `cancel` cannot confirm that, the lock stays and `lockKept` says so.

    Whichever of `cancel` and the program's end comes first takes the run's
    end. If the program has ended and its map is being read when `cancel` is
    called, `cancel` waits until the lock is released (FINISH_WAIT_SEC at
    most, or `lockKept` is set), and `onFinished` is still called.

    `processType` starts the program: `OwnedProcess`, a Qt process, inside
    Slicer; the UC2 process gives one without Qt (SLIA-048). It is called as
    `OwnedProcess` is and has its `start`, `kill` and `running`. `decodePng`
    is as for readBvMapPng.
    """

    def __init__(self, build: Uc2Build, cube, onFinished, *, processFactory=None,
                 timeoutSec=RUN_TIMEOUT_SEC, processType=OwnedProcess, decodePng=None) -> None:
        self.build = build
        self.cube = cube
        self._onFinished = onFinished
        self._processFactory = processFactory
        self._timeoutSec = timeoutSec
        self._processType = processType
        self._decodePng = decodePng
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

    def start(self) -> None:
        self.build.assertRunnable(self.cube)
        self.build.acquireLock()
        self._lockHeld = True
        try:
            self.build.prepareOutput(self.cube)
            self._runStartTime = self.build.stampLock()
            self._startedAt = time.monotonic()
            self._process = self._processType(
                self._onProcessFinished,
                processFactory=self._processFactory,
                timeoutSec=self._timeoutSec,
                logLabel="uc2",
            )
            self._process.start(
                str(self.build.executablePath),
                [self.build.argument(self.cube)],
                str(self.build.runDirectory),
            )
            # A process type that knows the program's ID (not Qt's here) has
            # it recorded in the lock, for reclaimLock.
            # Under the hand-off lock, and only while the program's end has not
            # been taken: that end releases the lock.
            programId = getattr(self._process, "processId", None)
            if programId:
                with self._handoff:
                    if self._process is not None:
                        self.build.recordProgram(programId)
        except OSError as error:
            self._abandon()
            raise Uc2RunError(_("The UC2 run on cube {cube} could not be prepared: {error}").format(
                cube=self.cube.name, error=error)) from error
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
            logging.error("SLIAFlow: UC2 did not end when it was stopped; %s stays",
                          self.build.lockPath)
            return
        self._releaseLock()

    def _awaitFinish(self) -> None:
        """Wait for the program's end, being handled, to read the map and release the lock."""
        if self._finishingThread == threading.get_ident():
            # Called from that end itself: waiting here would never end.
            return
        if not self._finished.wait(FINISH_WAIT_SEC):
            self.lockKept = True
            logging.error("SLIAFlow: UC2's map was still being read when the run was stopped; "
                          "%s may stay", self.build.lockPath)

    def _releaseLock(self) -> None:
        if self._lockHeld:
            self._lockHeld = False
            self.build.releaseLock()

    def _onProcessFinished(self, outcome: ProcessOutcome) -> None:
        if self._takeProcess(finishing=True) is None:
            return
        elapsed = time.monotonic() - (self._startedAt or time.monotonic())
        image = None
        digest = None
        try:
            message = self._processFailure(outcome)
            if message is None:
                try:
                    image, digest = collectOutput(self.build, self.cube, self._runStartTime,
                                                  self._decodePng)
                    message = _("UC2 finished on cube {cube} in {seconds} s.").format(
                        cube=self.cube.name, seconds=f"{elapsed:.1f}")
                except Uc2RunError as error:
                    message = str(error)
        except Exception as error:
            # As in Uc1Run: an exception out of this callback is dropped by Qt,
            # and the capture would never end. Report it as a failed run.
            logging.exception("SLIAFlow: the UC2 output of cube %s could not be validated",
                              self.cube.name)
            image = None
            digest = None
            message = _("UC2 finished on cube {cube}, but its output could not be checked: "
                        "{error}").format(cube=self.cube.name, error=error)
        finally:
            self._releaseLock()
            self._finished.set()
        self._onFinished(Uc2RunResult(
            success=image is not None,
            cube=self.cube,
            message=message,
            image=image,
            exitCode=outcome.exitCode,
            stdout=outcome.stdout,
            stderr=outcome.stderr,
            elapsedSec=elapsed,
            outputSha256=digest if image is not None else None,
        ))

    def _processFailure(self, outcome: ProcessOutcome) -> str | None:
        name = self.cube.name
        if outcome.failedToStart:
            return _(
                "UC2 could not be started for cube {cube}. Check that {executable} and {dll} "
                "exist; build them with {script}."
            ).format(cube=name, executable=self.build.executablePath, dll=RUNTIME_DLL_NAME,
                     script=BUILD_SCRIPT_HINT)
        if outcome.timedOut:
            return _("UC2 timed out after {seconds} s on cube {cube} and was stopped.").format(
                seconds=f"{self._timeoutSec:g}", cube=name)
        if outcome.crashed:
            return _("UC2 crashed on cube {cube}.").format(cube=name)
        markerLine = self._errorLine(outcome)
        if outcome.exitCode != 0:
            return _("UC2 exited with code {code} on cube {cube}. {line}").format(
                code=outcome.exitCode, cube=name, line=markerLine or "").strip()
        if markerLine:
            return _(
                "UC2 reported '{line}' on cube {cube} and exited 0, so its output cannot be "
                "trusted."
            ).format(line=markerLine, cube=name)
        return None

    @staticmethod
    def _errorLine(outcome: ProcessOutcome) -> str:
        """The first line on either stream carrying one of UC2's error messages."""
        for line in (outcome.stdout + "\n" + outcome.stderr).splitlines():
            if any(marker in line for marker in ERROR_MARKERS):
                return line.strip()
        return ""
