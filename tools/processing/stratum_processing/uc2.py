"""The UC2 process: the blood-vessel enhancement outside Slicer (ADR-0008, SLIA-048).

It is a client of the distributor's UC2 port (18953), read with SLIAFlow's own
`HsCubeReader`, and the server of its own port (18956), which Slicer reads. For
each cube it receives it writes the cube to `build/uc2-process/received-from-app/`
under the names UC2 reads, runs `uc2_bvmap.exe` with SLIAFlow's own checks,
lock and timeout (`SLIAFlowUc2Run.Uc2Run`), started with `subprocess` instead
of Qt, and sends `finished` and the map, or `failed` and the reason. What it
shares with the UC1 process (the work root, the queue, the statuses, the
replay to a late Slicer, the stop and the command line) is in `worker.py`
(SLIA-049); this module is what is UC2's own: its build, its run, and its one
map, decoded with OpenCV.

Run it from tools/processing:

    ..\\..\\.venv\\Scripts\\python.exe -m stratum_processing.uc2

With `--reclaim-build-lock` it runs nothing: it deletes a build lock left by a
killed run, once `reclaimLock` finds that nothing can still use the build,
and exits 0; otherwise it says why the lock stays and exits 1.
run-separated-session.ps1 runs it, with `--lock-owner` naming the processes
it started, after it has had to kill the UC2 process.

Prototype software, not clinically validated. Nothing here imports `slicer`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy

from . import protocol, worker
from .child_process import PopenProcess
from .shared import REPOSITORY_ROOT, uc1Run, uc2Run
from .worker import READY_LINE, STDIN_STOP_LINE, WorkRootRefusedError

__all__ = ["READY_LINE", "STDIN_STOP_LINE", "Uc2Process", "Uc2Settings", "WorkRootRefusedError",
           "decodePngWithOpenCv", "main", "workRootRefusal"]

NAME = "UC2"
PREFIX = "[uc2]"


def workRootRefusal(workRoot) -> str | None:
    """Why the UC2 process may not write its cubes under `workRoot`, or None."""
    return worker.workRootRefusal(workRoot, NAME)


def decodePngWithOpenCv(data: bytes, fileName: str) -> numpy.ndarray:
    """Decode PNG bytes as `SLIAFlowUc2Run.decodeBvMap` wants: top row first, RGB, uint8."""
    buffer = numpy.frombuffer(bytes(data), dtype=numpy.uint8)
    image = cv2.imdecode(buffer, cv2.IMREAD_UNCHANGED) if buffer.size else None
    if image is None:
        raise uc2Run.Uc2RunError(f"{fileName} is not a PNG.")
    if image.dtype != numpy.uint8:
        raise uc2Run.Uc2RunError(f"{fileName} is not an 8-bit picture.")
    # OpenCV gives BGR or BGRA.
    if image.ndim == 3 and image.shape[2] in (3, 4):
        image = image[..., [2, 1, 0, 3][:image.shape[2]]]
    return numpy.ascontiguousarray(image)


@dataclass
class Uc2Settings(worker.WorkerSettings):
    distributorPort: int = protocol.UC2_PORT
    resultPort: int = protocol.UC2_RESULT_PORT
    buildRoot: Path = field(
        default_factory=lambda: REPOSITORY_ROOT / uc2Run.BUILD_ROOT_RELATIVE_PATH)
    workRoot: Path = field(default_factory=lambda: REPOSITORY_ROOT / "build" / "uc2-process")
    timeoutSec: float = uc2Run.RUN_TIMEOUT_SEC


class Uc2Process(worker.WorkerProcess):
    """Runs UC2 on each cube from the distributor and serves the maps, on threads of its own."""

    NAME = NAME
    STATUS_DEVICE = protocol.UC2_STATUS_DEVICE_NAME
    RESULT_DEVICE = protocol.UC2_RESULT_DEVICE_NAME
    RESULT_NOUN = "a map"
    RESULTS_NOUN = "maps"
    BUILD_SCRIPT = uc2Run.BUILD_SCRIPT_HINT
    BUILD_TYPE = uc2Run.Uc2Build
    REFUSALS = (uc2Run.Uc2RunError,)

    def __init__(self, settings: Uc2Settings | None = None, report=print,
                 processType=PopenProcess, decodePng=decodePngWithOpenCv,
                 *, onEvent=None) -> None:
        super().__init__(settings or Uc2Settings(), report, processType, onEvent=onEvent)
        self._decodePng = decodePng

    def _newRun(self, calibrated, onFinished):
        return uc2Run.Uc2Run(self._build, calibrated, onFinished,
                             timeoutSec=self.settings.timeoutSec,
                             processType=self._processType, decodePng=self._decodePng)

    def _reportResult(self, work: worker.Work, result, runId: str) -> None:
        # The hash of the bytes the map was decoded from, under the build lock.
        self._report(f"Map {self._build.outputPath(result.cube).name} of capture "
                     f"{work.captureId}, run {runId}: SHA-256 {result.outputSha256}.")

    def _outputs(self, result) -> dict:
        """Section 6: the map, pixels as decoded."""
        return {self._build.outputPath(result.cube).name: result.image}


def main(argv=None, processType=PopenProcess, run=worker.runCommandLine,
         module: str | None = None) -> int:
    """The UC2 process; `run` keeps it going, on the console or in a window (`uc2_app`)."""
    worker.prefixOutput(PREFIX)
    defaults = Uc2Settings()
    arguments = worker.parseArguments(argv, defaults, NAME, "UC2's blood-vessel enhancement",
                                      "build\\uc2", "build\\uc2-process", module)
    settings = Uc2Settings(
        distributorHost=arguments.distributor_host, distributorPort=arguments.distributor_port,
        listenHost=arguments.listen_host, resultPort=arguments.result_port,
        buildRoot=arguments.build_root, workRoot=arguments.work_root,
        timeoutSec=arguments.timeout)
    return run(arguments, Uc2Process, settings, uc1Run.reclaimLock, processType,
               f"UC2 build {settings.buildRoot}")


if __name__ == "__main__":
    raise SystemExit(main())
