"""The UC1 process: the tumour classification outside Slicer (ADR-0008, SLIA-049).

It is a client of the distributor's UC1 port (18952), read with SLIAFlow's own
`HsCubeReader`, and the server of its own port (18954), which Slicer reads. For
each cube it receives it:

1. writes it to `build/uc1-process/received-from-app/` (`SLIAFlowWorkCube`),
   never in `input/`; a raw uint16 cube, or one whose wavelengths are not
   known, is refused with SLIAFlow's reason;
2. describes UC1's input from it as SLIAFlow does for a received cube
   (`SLIAFlowUc1Input.describeUc1Input`): a cube off IUMA's LCTF grid is
   refused;
3. runs `stratum.opt.intermediate.exe` with SLIAFlow's own `Uc1Run`, started
   with `subprocess` instead of Qt. Under the build lock it writes the cube
   mapped onto the model's 93 bands to `build/uc1/UC1/input/received-from-app/`,
   refuses a cube over the size measured on the build, fails on a `Cuda Error`
   line, a timeout, a crash or a nonzero exit, and reads the five images,
   each one once;
4. sends `finished` and the five images, `pca.bmp`, `svm.bmp`, `knn.bmp`,
   `kmeans.bmp` and `imageRGB.bmp` in that order, or `failed` and the reason,
   with the cube's capture ID, the work ID and its own run ID (contract
   sections 6 to 8). It prints each image's SHA-256;
5. deletes the cube it wrote in its work root. The mapped cube stays until the
   next run, as after an in-Slicer run.

What it shares with the UC2 process (the work root, the queue, the statuses,
the replay to a late Slicer, the stop and the command line) is in `worker.py`.

Run it from tools/processing:

    ..\\..\\.venv\\Scripts\\python.exe -m stratum_processing.uc1

With `--reclaim-build-lock` it runs nothing: it deletes a build lock left by a
killed run, once `reclaimLock` finds that nothing can still use the build,
and exits 0; otherwise it says why the lock stays and exits 1.
run-separated-session.ps1 runs it, with `--lock-owner` naming the processes
it started, after it has had to kill the UC1 process.

Prototype software, not clinically validated. Nothing here imports `slicer`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import protocol, worker
from .child_process import PopenProcess
from .shared import REPOSITORY_ROOT, uc1Input, uc1Run, workCube

NAME = "UC1"
PREFIX = "[uc1]"


def workRootRefusal(workRoot) -> str | None:
    """Why the UC1 process may not write its cubes under `workRoot`, or None."""
    return worker.workRootRefusal(workRoot, NAME)


@dataclass
class Uc1Settings(worker.WorkerSettings):
    distributorPort: int = protocol.UC1_PORT
    resultPort: int = protocol.UC1_RESULT_PORT
    buildRoot: Path = field(
        default_factory=lambda: REPOSITORY_ROOT / uc1Run.BUILD_ROOT_RELATIVE_PATH)
    workRoot: Path = field(default_factory=lambda: REPOSITORY_ROOT / "build" / "uc1-process")
    timeoutSec: float = uc1Run.RUN_TIMEOUT_SEC


class Uc1Process(worker.WorkerProcess):
    """Runs UC1 on each cube from the distributor and serves its five images, on threads."""

    NAME = NAME
    STATUS_DEVICE = protocol.UC1_STATUS_DEVICE_NAME
    RESULT_DEVICE = protocol.UC1_RESULT_DEVICE_NAME
    RESULT_NOUN = "a result"
    RESULTS_NOUN = "results"
    BUILD_SCRIPT = uc1Run.BUILD_SCRIPT_HINT
    BUILD_TYPE = uc1Run.Uc1Build
    # A cube off the LCTF grid is refused when UC1's input is described; the
    # build, the size and the paths when the run starts.
    REFUSALS = (uc1Run.Uc1RunError, workCube.CalibratedCubeError)

    def __init__(self, settings: Uc1Settings | None = None, report=print,
                 processType=PopenProcess, *, onEvent=None) -> None:
        super().__init__(settings or Uc1Settings(), report, processType, onEvent=onEvent)

    def _newRun(self, calibrated, onFinished):
        case = uc1Input.describeUc1Input(calibrated, self._build.inputDirectory)
        return uc1Run.Uc1Run(self._build, case, onFinished, timeoutSec=self.settings.timeoutSec,
                             processType=self._processType)

    def _reportResult(self, work: worker.Work, result, runId: str) -> None:
        # The hashes of the bytes each image was decoded from, under the build lock.
        for fileName in uc1Run.OUTPUT_FILE_NAMES:
            self._report(f"{fileName} of capture {work.captureId}, run {runId}: SHA-256 "
                         f"{result.outputSha256[fileName]}.")

    def _outputs(self, result) -> dict:
        """Section 6: the five images, in the contract's order, pixels as decoded."""
        return {fileName: result.outputs[fileName] for fileName in uc1Run.OUTPUT_FILE_NAMES}


def main(argv=None, processType=PopenProcess, run=worker.runCommandLine,
         module: str | None = None) -> int:
    """The UC1 process; `run` keeps it going, on the console or in a window (`uc1_app`)."""
    worker.prefixOutput(PREFIX)
    defaults = Uc1Settings()
    arguments = worker.parseArguments(argv, defaults, NAME, "UC1's tumour classification",
                                      "build\\uc1\\UC1", "build\\uc1-process", module)
    settings = Uc1Settings(
        distributorHost=arguments.distributor_host, distributorPort=arguments.distributor_port,
        listenHost=arguments.listen_host, resultPort=arguments.result_port,
        buildRoot=arguments.build_root, workRoot=arguments.work_root,
        timeoutSec=arguments.timeout)
    return run(arguments, Uc1Process, settings, uc1Run.reclaimLock, processType,
               f"UC1 build {settings.buildRoot}")


if __name__ == "__main__":
    raise SystemExit(main())
