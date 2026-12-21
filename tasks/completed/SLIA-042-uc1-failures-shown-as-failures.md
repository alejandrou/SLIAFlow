---
id: SLIA-042
title: UC1 failures shown as failures - a GPU error ends the run, and cubes over the measured size are refused
status: completed
branch: feature/SLIA-042-uc1-failures-shown-as-failures
priority: high
depends_on: SLIA-040
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0004, ADR-0006]
---

# SLIA-042 - UC1 failures shown as failures - a GPU error ends the run, and cubes over the measured size are refused

## Goal

A UC1 run that fails on the GPU ends as a failure, with the reason on the
panel, instead of exiting normally with blank or single-colour images that
SLIAFlow shows as a result. A cube larger than UC1 was measured to handle on
this laptop is refused before Capture freezes anything, saying why.

## Context

*Created on 2026-10-09* at the project owner's request ("Do all"), from the
project audit of 2026-10-09 (`workspace/audits/`, gitignored) and the review of
it.

- UC1 checks almost none of its GPU calls. Out of GPU memory, it exits 0 and
  writes images (`docs/development/uc1_performance.md`, size limit). On this
  laptop 2300 x 2300 (5.3 million pixels) ran and 2430 x 2430 failed in each
  of four runs; 2700 x 2700 failed too. The `SLIA-034` review kept this as a
  documented limitation.
- In the staged `functions_cuda.cu` all 39 `checkCudaError(__LINE__)` calls are
  commented out. `checkCudaError` (line 1662) prints `Cuda Error: ...` and
  returns -1. The only call to `cudaGetLastError` in UC1's source is inside it,
  so nothing clears CUDA's last error during a run: one check at the end sees
  any earlier failure. `main.cu` ends without a return statement, so UC1 exits
  0 whatever happened.
- SLIAFlow accepts outputs that exist, were written by this run, are valid BMPs
  and have the cube's size (`SLIAFlowUc1Run.collectOutputs`). It fails a run on
  a start failure, a timeout, a crash, a nonzero exit or `Path too long` in
  UC1's output (`_processFailure`). Blank images of the right size pass.
- IUMA's 16 captures are 1.2 to 1.4 million pixels. The camera's full frame,
  4096 x 2160, is 8.8 million.
- `build-uc1.ps1` builds for compute capability 12.0 only (`sm_120` and PTX
  `compute_120`, line 127). It prints the GPU's `compute_cap` (line 341) but
  does not compare it. On an older GPU it builds without complaint, and UC1's
  kernels cannot run there.
- `ADR-0004` decision 3 allows UC1 changes as versioned patches applied at
  staging and documented in `uc1_changes.md`. `ADR-0006` decision 3: a capture
  that cannot run is listed, and says why.

Specification of 2026-12-20, from `main` at `9933417`:

- `checkCudaError` prints on **stdout**, not stderr. A build without patch 0004
  that printed it would exit 0, so SLIAFlow looks for the line on both streams.
- `_processFailure` tests the exit code before `Path too long`. A nonzero exit
  already fails a run, and its reason holds only the last stderr line.
- The INTERMEDIATE build writes `pca`, `svm`, `knn` and `kmeans` inside
  `computingClassification`, so after a GPU error they exist and are fresh.
  Only the exit code and the error line can fail such a run.
- **A received cube over the limit cannot arrive today.** SLIAFlow refuses an
  OpenIGTLink message body over 1 GiB (`SLIAFlowReceivedCube.MAX_BODY_BYTES`).
  At 109 float32 bands that is at most 2.46 million pixels, under the UC1
  limit. The refusal for a received cube is still made, because the reception
  limit may change, and it is covered by an automated test only.
- `measure-uc1.py` already counts a nonzero exit as a failure. What it lacks is
  telling a failure with an error from a silent one.

Decisions taken at specification (within the card's scope, no ADR needed):

1. **The build is recognised by an identity file written by `build-uc1.ps1`.**
   The file is `build/uc1/UC1/uc1-build-identity.txt`. After a full build whose
   SHA-256 source assertion passed, the script writes these lines:
   `build = <16 hex>`, `source = <SHA-256 of the patched source tree>`,
   `defines = ...`, `target = sm_120` and `gpu = <name>, <memory.total>`.
   `build` is the first 16 hex characters of the SHA-256 of the other four
   lines. The patched source tree is the reference tree, hashed file by file in
   name order. The script deletes the file when it starts staging, so a failed
   build or `-SkipBuild` leaves none. The binary's own hash is not used: MSVC
   and nvcc builds are not byte-reproducible, so every rebuild would need a new
   measurement.
2. **The limit is a constant, not a key in `config/local.example.json`.** It
   holds the identity it was measured on, the GPU included. The constant is
   `UC1_SIZE_LIMIT` in `SLIAFlowUc1Run.py`, beside `MAX_PATH_LENGTH`, with the
   pixels, the build identity and a sentence on where it was measured. A build
   whose identity differs, or that has no identity file, is refused, and the
   message says how to measure and record a limit for it. A config key would let
   a limit be typed in without a measurement.
3. **`ADR-0006` gets no note.** Decision 2 bars shape assumptions. The limit is
   a capacity refusal, which decision 3 covers: the capture stays listed and
   says why. `capture_compatibility.md` records it.
4. **`build-uc1.ps1` only refuses.** It reads the first GPU's `compute_cap`
   before cleaning or staging anything. If that is lower than the target (12.0),
   or cannot be read, the script stops. A GPU at or above the target builds as
   today. A higher one runs the PTX, and the recorded hashes are this GPU's
   (`uc1_changes.md`). Taking the target from the GPU would be building for
   another GPU, which is out of scope.
5. **The new limit is measured on the build with patch 0004.** The identity
   changes with the patch, so 2300 x 2300 and 2430 x 2430 are run again on the
   new build (acceptance criterion 1). The constant records that build. If
   2300 x 2300 no longer runs, the task stops and reports to the owner.

## Requirements

### 1. UC1 exits with an error when a GPU call failed (patch 0004)

- After `computingClassification` returns, and before `imageRGB.bmp` is
  written, UC1 waits for the GPU (`cudaDeviceSynchronize`), keeps the status
  that returns, and reads CUDA's last error (`cudaGetLastError`). On either
  error, the synchronisation's first, it prints
  `Cuda Error: <cudaGetErrorString>` on stderr and returns 1. (Review,
  2026-12-21: the first version discarded the synchronisation's status.)
- A run without a CUDA error is unchanged: no output differs, and
  `check-uc1.py` passes with the hashes recorded on 2026-10-07.
- Documented in `uc1_changes.md` as patches 0001-0003 are: what, why, the
  command run and what came out.
- Check at specification: whether a run that succeeds today leaves a harmless
  CUDA error behind that would now fail it (`check-uc1.py`, and
  `check-captures.py` on all 16 captures). *Checked during implementation:
  both run on the patched build before anything else is changed. A failure
  there stops the task for the owner.*

### 2. SLIAFlow reads UC1's error line

- `Cuda Error` in UC1's output, on either stream, fails the run whatever its
  exit code. It is checked before the exit code, so the reason is the GPU error
  with UC1's line, not "exited with code 1". The previous result stays, marked
  as previous.

### 3. Cubes over the measured size are refused

- A cube whose lines x samples exceed the largest size measured to run on this
  laptop, 2300 x 2300 (5,290,000 pixels), is refused before Capture freezes,
  saves or starts anything. The reason names the cube's size, the limit and
  where it was measured. The same holds for a cube received from the app, and
  `check-captures.py`'s Cube step reports it.
- The limit is one named constant beside `MAX_PATH_LENGTH` in
  `SLIAFlowUc1Run.py`, with its source.
- **The limit and the failure check belong to a UC1 build, not to SLIAFlow.**
  2300 x 2300 was measured on the working build. The parked trial of opt_v2
  (`SLIA-044`, its branch) ran out of memory at 2160 x 2160 with a 4 GB pool, so
  this limit would let through cubes that build cannot run. The constant names the
  build it was measured on, and any other build is refused until it has a measured
  limit of its own. How a build is recognised: decision 1 above.
- The check is also made in `Uc1Build.assertRunnable`, as the path check is, so
  a run started by any other route is refused too.
- Review, 2026-12-21. The identity file is a file beside the build, so it
  also records the SHA-256 of each binary built and of `parameters.txt`, and
  the UUID of the GPU checked; none of these is in the build ID, which a
  rebuild of the same source keeps. `assertRunnable` refuses a run whose
  `stratum.opt.intermediate.exe` or `parameters.txt` differs from the record,
  or whose identity names no GPU: like a missing executable, a refused run,
  with the cube still shown. `check-captures.py` refuses the same in its UC1
  step, and `measure-uc1.py` before measuring.
- Review, 2026-12-21. SLIAFlow, `check-captures.py` and `measure-uc1.py` start
  UC1 with `CUDA_VISIBLE_DEVICES` set to that UUID, so the GPU checked and
  measured is the one that runs it, whatever CUDA's own device order.
  `measure-uc1.py` reads that GPU's memory alone, records the identity in its
  results and prints it in `report`, and fails a run that printed `Cuda Error`
  whatever its exit code, in `sizes` and in `run`, as SLIAFlow does.

### 4. The UC1 build stops on a GPU it cannot target

- `build-uc1.ps1` compares the GPU's `compute_cap` with its target and stops,
  with a message saying both and what to change, when the GPU's is lower
  (decision 4 above). It also stops when the GPU's UUID cannot be read.

### 5. Documents

`uc1_changes.md` (patch 0004), `uc1_performance.md` (the size limit now ends
with an error), `capture_compatibility.md` (failure table: over the supported
size; `Cuda Error`), the module README (the refusal and the failure), and
`uc1_local_build.md` (the GPU check and the identity file).

## Out of scope

- Checking every CUDA call, cuBLAS status and kernel launch one by one. A later
  card can do that; requirement 1 already catches the measured failure.
- Raising the limit: `PCA_PD=0`, tiling, cropping or binning a cube. Each
  changes UC1's outputs and is the owner's or the partners' decision.
- Building for another GPU.
- Any change to UC1's outputs on a run that succeeds.
- Raising the 1 GiB reception limit for a received cube.
- A size limit for UC2: nothing has measured one.
- The standalone Python runner `tools/simulators/stratum_sim/uc1_runner.py`:
  not in Files allowed. It is not pinned to the build's GPU and does not check
  the identity; it is not a product path.

## Files allowed

Confirmed at specification on 2026-12-20.

- `scripts/development/uc1-patches/0004-cuda-error-exit.patch` (new)
- `scripts/development/build-uc1.ps1`
- `scripts/development/measure-uc1.py` (its size ladder tells a failure with an
  error from a silent one)
- `scripts/development/check-captures.py` (the Cube step calls the size check;
  the UC1 step also fails a run that exits 0 after a `Cuda Error` line, as
  SLIAFlow does)
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowUc1Run.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowLogic.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowWidget.py` (added at
  specification: a received cube is refused before freezing, in
  `_onCaptureClicked`)
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowTest.py`
- `extensions/SLIAFlow/README.md`
- `docs/development/uc1_changes.md`, `uc1_performance.md`, `uc1_local_build.md`,
  `capture_compatibility.md`
- `tasks/active/SLIA-042-uc1-failures-shown-as-failures.md` (this card)

Not changed, though written to by the checks: `build/` (gitignored, rebuilt by
`build-uc1.ps1`).

## Relevant skills and references

- Slicer skill for the module change and its tests.
- `docs/development/uc1_performance.md` (size limit), `uc1_changes.md` (how a
  patch is added), `SLIA-034` (how the size ladder was measured).
- `docs/development/testing_strategy.md` (which runs are needed when).

## Implementation plan

1. **Patch 0004.** In a scratch copy of the staged source, add the check to
   `main.cu` after the `Time simulation` line, before the output section. Make
   the LF patch with `git diff --no-index` against the vendored file, with paths
   as in 0001-0003. Then run `build-uc1.ps1 -Clean`, `check-uc1.py` and
   `check-captures.py`. Stop here if any of them fails.
2. **Identity file and GPU check in `build-uc1.ps1`.** Query the GPU with
   `--format=csv,noheader,nounits` and parse the first line. Stop before
   cleaning if `compute_cap` is unreadable or lower than the target. Delete
   `uc1-build-identity.txt` after the check and before staging. Write it after
   the source assertion passes, unless `-SkipBuild` was given. Print the
   identity.
3. **Measure** with `measure-uc1.py sizes --repeat 3 2300x2300 2430x2430` on the
   new build. Record the `build` line in `UC1_SIZE_LIMIT`.
4. **`SLIAFlowUc1Run.py`.**
   - Add `CUDA_ERROR_MARKER = "Cuda Error"`. `_processFailure` checks it on both
     streams before the exit code, with the first such line in the reason.
   - Add `BUILD_IDENTITY_FILE_NAME`, `Uc1SizeLimit` and `UC1_SIZE_LIMIT`, plus
     `Uc1Build.identity` (the `build` line, or None).
   - Add `assertUc1SizeFits(build, name, samples, lines)`. It raises
     `Uc1RunError` when the build has no identity, has another identity, or the
     cube's pixels exceed the limit. `assertRunnable` calls it.
5. **`SLIAFlowLogic.py`.**
   - `loadConfiguredUc1Input` calls `assertUc1SizeFits` after the path check,
     so Capture refuses before freezing, as for a path.
   - A new `assertReceivedCubeFitsUc1(node)` reads the received node's
     dimensions without copying the array.
6. **`SLIAFlowWidget.py`.** In `_onCaptureClicked`, with the app as cube
   source and a received cube present, call it before freezing. A refusal
   shows the reason as for an on-disk cube.
7. **`check-captures.py`.** The Cube step calls `assertUc1SizeFits` with the
   staged build.
8. **`measure-uc1.py`.** Each size run records `failure`: `error` (nonzero exit
   with a `Cuda Error` line), `silent` (exit 0, wrong outputs) or none. The
   printed line and the `report` table name it. Update the module docstring.
9. **Tests** (red first, see the test plan), then the documents.

## Acceptance criteria

1. On 2430 x 2430 (`measure-uc1.py sizes 2430x2430`) UC1 exits 1 with a
   `Cuda Error` line; 2300 x 2300 still runs and its SVM map is the tiled
   baseline.
2. `check-uc1.py` passes with the recorded hashes, and `check-captures.py`
   passes 16 of 16.
3. A run whose output holds `Cuda Error` fails, with that line in the reason
   and the previous result kept as previous, whatever its exit code.
4. Capture refuses a cube over the limit before freezing, with its size, the
   limit and where it was measured; a received cube is refused the same way;
   `check-captures.py` reports it as a Cube failure.
5. `build-uc1.ps1` stops with its message when the GPU is below the target.
6. The limit used is the one measured on the build in use. A build without one is
   refused, saying so.
7. (Review) A run whose staged executable or `parameters.txt` is not the one the
   identity records, or whose identity names no GPU, is refused before it
   starts, saying which file and how to rebuild; the cube is still shown.
   `check-captures.py` fails it in the UC1 step. A rebuild of the same source
   keeps the build ID.
8. (Review) UC1 is started with only the identity's GPU visible, by SLIAFlow,
   `check-captures.py` and `measure-uc1.py`. `measure-uc1.py sizes` and `run`
   count a run that printed `Cuda Error` as failed whatever its exit code, and
   its size results name the build and GPU.

## Test plan

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `measure-uc1.py sizes --repeat 3 2300x2300 2430x2430` on the build with patch 0004: 2300 runs (SVM map within 0.1 % of the tiled baseline) and 2430 exits 1 with `Cuda Error` each time | scripted |
| 2 | `check-uc1.py` (exit 0, recorded hashes); `check-captures.py` (16 of 16) | scripted |
| 3 | `SLIAFlowTest.test_uc1RunFailsOnExitCodeCrashOrPathTooLong`, extended: `Cuda Error: out of memory` on stderr with exit 1, and on stdout with exit 0. Both fail, with the line in the reason | automated |
| 3 | `SLIAFlowTest.test_cudaErrorEndsCaptureAndKeepsPreviousResult` (new): a successful capture, then one whose UC1 prints `Cuda Error` and exits 0. The capture fails, the reason is on the status line, the previous outputs are still shown and marked as previous | automated |
| 4 | `SLIAFlowTest.test_cubeOverTheUc1SizeLimitIsRefusedBeforeFreezing` (new): the limit is lowered below the fixture cube. Capture on disk is refused, with nothing frozen, saved or started. The reason holds the cube's size, the limit and where it was measured. The same holds for a received float32 cube | automated |
| 4 | `SLIAFlowTest.test_uc1PreRunChecksRefuseBeforeStarting`, extended: `Uc1Run.start` refuses a case over the limit and takes no lock | automated |
| 4 | `check-captures.py`'s `checkCapture` on `S-N-002-04`, run from a Python one-liner with `UC1_SIZE_LIMIT` patched below 1080 x 1080 (no file changed): the Cube step fails with the reason, and UC1 and UC2 are not run | scripted |
| 5 | `build-uc1.ps1 -SkipBuild` with a scratch folder first on PATH holding `nvidia-smi.cmd`, which reports compute capability 8.6. The script exits 1 before cleaning or staging, naming 8.6 and 12.0. Once more with output that cannot be parsed | scripted |
| 6 | `SLIAFlowTest.test_uc1SizeLimitBelongsToTheMeasuredBuild` (new): the fixture build with no identity file, then with another identity. Capture is refused and names the build and how to measure it. With the measured identity the same cube runs | automated |
| 6 | `build-uc1.ps1 -Clean` writes `uc1-build-identity.txt`, and `-SkipBuild` leaves none | scripted |
| 7 | `SLIAFlowTest.test_uc1PreRunChecksRefuseBeforeStarting`, extended: a replaced executable, a changed `parameters.txt` and an identity without a device are each refused with no process and no lock left; with the defects undone `assertRunnable` passes | automated |
| 7 | `SLIAFlowTest.test_uc1FilesUnlikeTheirIdentityRefuseTheRunAndShowTheCube` (new): either file changed after the identity was written; Capture shows the cube, refuses the run naming the file, the identity file and `build-uc1.ps1`, and starts no process | automated |
| 7 | `check-captures.py`'s `checkCapture` on `S-N-002-04` with a byte appended to the staged `parameters.txt`, restored afterwards: UC1 fails with the reason. Two clean builds: the same build ID, other binary hashes | scripted |
| 8 | `SLIAFlowTest.test_uc1RunUsesProgramArgumentAndWorkingDirectory`, extended: the process gets `CUDA_VISIBLE_DEVICES` = the identity's device on top of Slicer's environment | automated |
| 8 | A scratch script runs `measure-uc1.py`'s `sizes` and `run` with `runUc1` replaced by a run that exits 0 with `Cuda Error: out of memory` and images that pass their checks: `sizes` records `failed: true`, `GPU error`; `run` exits 1; both pinned the GPU | scripted |
| 8 | UC1 run by hand on `S-N-002-04` with `CUDA_VISIBLE_DEVICES` set to the laptop's UUID and to a UUID no GPU has | scripted |
| 8 | `build-uc1.ps1 -Variant gpucheck -SkipBuild` with a stand-in `nvidia-smi.cmd` printing a line without a UUID | scripted |

Tests to add or change, and how each one will be shown to fail first:

- `_makeFixtureRepository` writes an identity file with
  `UC1_SIZE_LIMIT.build`, so the existing tests keep a runnable build.
- The new and extended automated tests are written and run with `-Test`
  against the current module before it changes. The size and identity tests
  then fail because the constant and the check do not exist. The `Cuda Error`
  test with exit 0 fails because the run succeeds. The failure messages are
  recorded in *Completion evidence*.
- Before the task is reported implemented: `run-python-quality.ps1`, then
  `run-slicer-tests.ps1` (headless, full) and `run-slicer-tests.ps1 -Headful`
  (full), and `run-fast-checks.ps1`.

## Manual verification

The project owner, in the built application (`build-sliaflow.ps1`, then
`SlicerWithSLIAFlow.exe`), after `build-uc1.ps1 -Clean`:

| # | Step | Expected |
| --- | --- | --- |
| 1 | Cube on disk, Recorded capture `S-N-002-04`, start the camera, press Capture | UC1 and UC2 run as before; Tumour Delineation shows the five outputs |
| 2 | Choose `S-N-002-01` (1080 x 1301), press Capture | Runs as before |
| 3 | Delete `build\uc1\UC1\uc1-build-identity.txt`, press Capture | Refused before LiveView freezes. The status names the missing identity file and `build-uc1.ps1`. No snapshot is saved, and the previous result stays |
| 4 | Run `build-uc1.ps1 -Clean` again, press Capture | Runs as in step 1 |
| 5 | Optional. In the Python console, point the module at a cube over the limit, then press Capture. Prepare the cube by copying `input\S-N-002-04\S-N-002-04\LCTF_Calibrated_Cube_Single.hdr` to `build\manual-SLIA-042\`, setting `lines = 2430` and `samples = 2430`, and making a data file of the matching size with `fsutil file createnew` (2430 x 2430 x 109 x 4 bytes). It is never read: the refusal comes first. Set it with `slicer.modules.sliaflow.widgetRepresentation().self().logic.calibratedCubeHeader = r"C:\stratum\build\manual-SLIA-042\LCTF_Calibrated_Cube_Single.hdr"` | Refused before LiveView freezes, with 2430 x 2430, the 5,290,000-pixel limit and where it was measured |
| 6 | Optional. Append an empty line to `build\uc1\UC1\gpu_single_bsq\source\parameters.txt`, press Capture, then run `build-uc1.ps1 -Clean` | The cube is shown, UC1 is refused before it starts, and the status names `parameters.txt`, `uc1-build-identity.txt` and `build-uc1.ps1`. After the rebuild Capture runs as in step 1 |

A cube over the limit sent by the stand-in for IUMA's app (proposed in the
backlog card) is not a manual step. It would be over the 1 GiB reception limit
and refused at reception (Context), so it could not reach Capture.

## Risks

- A harmless CUDA error left by a run that succeeds today would now fail it.
  Requirement 1's check finds it before anything else is built on the patch.
- `cudaGetLastError` catches the failure only if nothing in UC1, cuBLAS
  included, cleared the error first; since the review, the status
  `cudaDeviceSynchronize` returns is checked too. Acceptance criterion 1 is the
  evidence. If 2430 x 2430 still exits 0, the task stops and reports to the
  owner.
- An identity written before 2026-12-21 has no file hashes and no device, so
  a build made before the review is refused until it is rebuilt.
- If the recorded GPU is not present (another machine, a card swapped), UC1
  exits 1 without images but with a misleading line from its cube loader,
  `cannot allocate ... bytes of host memory for the cube`, which SLIAFlow
  shows as the last error output. Rebuilding records the GPU present.
- The limit is this laptop's. More GPU memory used by the desktop lowers it,
  and another GPU moves it (`uc1_performance.md`).
- A patch changes the staged tree; the reference-tree check of `build-uc1.ps1`
  includes it, as for 0001-0003.
- Every rebuild after a change to a patch, a define, the target or the GPU
  changes the identity, so Capture refuses until the limit is measured again.
  This is intended (requirement 3), and the refusal says what to do.

## Documentation impact

Requirement 5.

## Completion evidence

Implemented on 2026-12-20, on `feature/SLIA-042-uc1-failures-shown-as-failures`
from `main` at `9933417`, and changed on 2026-12-21 after review (*Review
findings*; its evidence is under *Review changes, 2026-12-21* below). Nothing
committed. The evidence from 2026-12-20 is for build `c141095c128e8aa6`; the
build in use is now `5bbcb0d0c09a48ab`.

### Red first

The new and extended tests, run with `run-slicer-tests.ps1 -Test ...` against
the module before it changed: `Ran 5 tests`, `FAILED (failures=3, errors=5)`,
exit 1.

```text
ERROR test_cubeOverTheUc1SizeLimitIsRefusedBeforeFreezing (on disk, received):
  AttributeError: module 'SLIAFlowLib.SLIAFlowUc1Run' has no attribute 'Uc1SizeLimit'
ERROR test_uc1PreRunChecksRefuseBeforeStarting (cube over the measured size):
  AttributeError: ... no attribute 'Uc1SizeLimit'
ERROR test_uc1PreRunChecksRefuseBeforeStarting (build without an identity):
  FileNotFoundError: ...\build\uc1\UC1\uc1-build-identity.txt
ERROR test_uc1SizeLimitBelongsToTheMeasuredBuild:
  AttributeError: ... no attribute 'UC1_SIZE_LIMIT'
FAIL test_cudaErrorEndsCaptureAndKeepsPreviousResult:
  'Cuda Error: out of memory' not found in "Done: UC1 results for recorded cube S-N-002-04 are shown. ..."
FAIL test_uc1RunFailsOnExitCodeCrashOrPathTooLong (GPU error, exit 1):
  'gpu error' not found in 'uc1 exited with code 1 on cube s-n-002-04. last error output: cuda error: out of memory'
FAIL test_uc1RunFailsOnExitCodeCrashOrPathTooLong (GPU error on stdout, exit 0):
  AssertionError: True is not false
```

The "build without an identity" subtest failed on its own fixture: the old
module had no constant, so no identity file was written to remove. It shows
the subtest cannot pass without the change, not the refusal itself; that is
shown by `test_uc1SizeLimitBelongsToTheMeasuredBuild`.

### Acceptance criteria

1. `measure-uc1.py sizes --repeat 3 2300x2300 2430x2430` on build
   `c141095c128e8aa6`, exit 0: 2300 x 2300 exit 0 three times, SVM map 0.0000 %
   from the tiled baseline (37 to 55 s); 2430 x 2430 exit 1 three times, each
   with `Cuda Error: an illegal memory access was encountered`; `report` shows
   `fails (GPU error)`. One earlier single run of 2430 x 2430 ended the same.
   Run again on 2026-12-21 with the laptop less busy, exit 0, same results:
   2300 x 2300 in 44.4, 15.3 and 15.9 s (the first with 1.3 GB of RAM free),
   2430 x 2430 exit 1 with the same line three times. This run overwrote
   `build/uc1/trials/results/sizes-2300x2300-2430x2430-x3.json`; the
   2026-12-20 figures are kept in `uc1_performance.md`.
2. `check-uc1.py`, exit 0: the four deterministic images identical to the
   hashes recorded on 2026-10-07, `kmeans` 0.0075 % and `imageRGB` 0.0011 % from
   the saved run. `check-captures.py`, exit 0, 16 of 16 every step, run twice:
   after the patch alone, and with the final code (UC1 3.5 to 5.5 s, UC2 0.5 to
   0.9 s). Run a third time on 2026-12-21, final code, laptop less busy: exit
   0, 16 of 16 (UC1 2.0 to 2.7 s, UC2 0.2 to 0.5 s).
3. `test_uc1RunFailsOnExitCodeCrashOrPathTooLong` (GPU error with exit 1 and
   on stdout with exit 0) and `test_cudaErrorEndsCaptureAndKeepsPreviousResult`
   pass.
4. `test_cubeOverTheUc1SizeLimitIsRefusedBeforeFreezing` (on disk and
   received) and the extended `test_uc1PreRunChecksRefuseBeforeStarting` pass.
   `check-captures.py`'s `checkCapture` on `S-N-002-04` with the limit patched
   to 1,166,399 pixels: `Cube | FAIL: Cube S-N-002-04 is 1080 lines x 1080
   samples (1,166,400 pixels). UC1 was measured to run up to 1,166,399 pixels on
   this build (...); a larger cube ends in a GPU error.`, UC1, oracles and UC2
   `not run`.
5. `build-uc1.ps1 -Variant gpucheck -SkipBuild` with a stand-in
   `nvidia-smi.cmd` first on PATH: compute capability 8.6, exit 1, `NVIDIA Fake
   Older GPU has compute capability 8.6, below the 12.0 this script builds UC1
   for (sm_120) ... Nothing was staged or built.`; `No devices were found`,
   exit 1, `The GPU's compute capability could not be read`. The variant folder
   was never created.
6. `test_uc1SizeLimitBelongsToTheMeasuredBuild` passes. `build-uc1.ps1 -Clean`
   wrote `build = c141095c128e8aa6` twice, on two clean builds; a variant
   built in full had an identity and lost it after `-SkipBuild` (`None written`).

### Required checks

| Check | Command | Result |
| --- | --- | --- |
| Static analysis | `run-python-quality.ps1` | passed, 32 files, exit 0 |
| Headless, full | `run-slicer-tests.ps1` | `Ran 170 tests`, `OK (skipped=18)`, exit 0, 81 s |
| Headful, full | `run-slicer-tests.ps1 -Headful` | `Ran 170 tests`, `OK (skipped=1)` (`test_headlessPresentationFallback`, no-main-window only), exit 0, 136 s |
| Fast checks | `run-fast-checks.ps1` | Python quality and 73 simulator tests passed, exit 0 |
| Whitespace | `git diff --check` | clean |
| UC1 build | `build-uc1.ps1 -Clean` | exit 0, four patches, expected warnings only, source assertion passed |

Not run: `run-slicer-tests.ps1 -Target Build -Headful`, which follows
`build-sliaflow.ps1` before manual verification. Manual verification: not done,
it is the owner's.

### Review changes, 2026-12-21

Red first. The changed tests, run with `-Test` against the module before it
changed: `Ran 3 tests`, `FAILED (failures=5)`, exit 1.

```text
FAIL test_uc1PreRunChecksRefuseBeforeStarting (replaced executable):
  AssertionError: Uc1RunError not raised
FAIL test_uc1PreRunChecksRefuseBeforeStarting (changed parameters, identity without a device):
  'parameters.txt' / 'GPU' not found in '...\.uc1-runner.lock exists, so another UC1 run holds ...'
FAIL test_uc1RunUsesProgramArgumentAndWorkingDirectory:
  unexpectedly None : UC1 was not pinned to the build's GPU
FAIL test_uc1SizeLimitBelongsToTheMeasuredBuild (the measured build, executable replaced since):
  True is not false : Running UC1 on recorded cube S-N-002-04 (simulated acquisition)...
```

Two subtests failed on the lock the "replaced executable" run left behind:
the old module started that run. The last scenario then moved to its own test,
`test_uc1FilesUnlikeTheirIdentityRefuseTheRunAndShowTheCube` (below).

What was run, in order, with the results:

| Check | Result |
| --- | --- |
| `build-uc1.ps1 -Clean`, revised patch 0004 | exit 0, 74 s, four patches, expected warnings only, source assertion passed; release 962,048 bytes, intermediate 1,427,456 bytes; `build = 5bbcb0d0c09a48ab`, `device = GPU-cc884359-6151-9aec-33bd-bbe888dcd110`, the two binaries' and `parameters.txt`'s hashes |
| `check-uc1.py` | PASS, exit 0: four deterministic images identical to the recorded hashes; `kmeans` 0.0078 %, `imageRGB` 0.0011 %; band guard, short read, missing weights as before |
| `measure-uc1.py sizes --repeat 3 2300x2300 2430x2430` | exit 0; prints `build 5bbcb0d0c09a48ab, GPU GPU-cc88...`; 2300 x 2300 exit 0 three times, SVM 0.0000 % (34.7, 17.7, 13.9 s, the first with 1.7 GB RAM free); 2430 x 2430 exit 1 three times, `Cuda Error: an illegal memory access was encountered`, `fails (GPU error)`. `UC1_SIZE_LIMIT` moved to `5bbcb0d0c09a48ab`, 2026-12-21 |
| Scratch script, `measure-uc1.py` `sizes` and `run` with a stand-in run: exit 0, `Cuda Error: out of memory`, images that pass | `sizes`: `failed True`, `failure GPU error`, record names build `5bbcb0d0c09a48ab`; `run`: `ERROR: the run failed: Cuda Error: out of memory`, exit 1; both ran with `CUDA_VISIBLE_DEVICES` the identity's UUID, overriding a `--env CUDA_VISIBLE_DEVICES=0`; lock released |
| UC1 by hand on `S-N-002-04`, `CUDA_VISIBLE_DEVICES` = the laptop's UUID / a UUID no GPU has | exit 0, `Time simulation ---> 1919.614 ms` / exit 1, no images, `Error: cannot allocate 433900800 bytes of host memory for the cube` |
| `build-uc1.ps1 -Variant gpucheck -SkipBuild`, stand-in `nvidia-smi.cmd` | 8.6 with a UUID: exit 1, below 12.0, nothing staged; a line without a UUID and `No devices were found`: exit 1, `The GPU's compute capability and UUID could not be read`; no variant folder |
| Second `build-uc1.ps1 -Clean` | exit 0; the same `build`, `source`, `device` and `parameters.txt` lines; both binary hashes changed (`stratum.opt.intermediate.exe` `463e0633...` to `b5467802...`) |
| `measure-uc1.py report` | exit 0; the new size table is headed with its command, time, build and GPU; older records say `not recorded`. It first failed on records from before SLIA-042 whose `build` key is a variant name (`opt_v2`); the new key is `uc1Build`, and the one result file written before the rename was edited to match |
| `check-captures.py` `checkCapture` on `S-N-002-04`, a byte appended to the staged `parameters.txt` and restored afterwards (hash `b76ea023818302de` again) | first with the check in the Cube step: `Cube FAIL: parameters.txt ... is not the file uc1-build-identity.txt was written for ...`; after the move to the UC1 step: `Cube PASS`, `UC1 FAIL` (same reason), oracles not run, UC2 PASS |
| Headless, full, first run | `Ran 170 tests`, `FAILED (failures=1)`: `test_cubeIsShownEvenWhenUc1IsRefused`. The file check was in `assertUc1SizeFits`, which also runs when Capture is pressed, so a deleted executable refused the capture and the cube was not shown. The check moved to `assertRunnable` |
| The five affected tests with `-Test` | `Ran 5 tests`, OK, exit 0 |
| `run-python-quality.ps1` | passed, exit 0 |
| Headless, full | `Ran 171 tests`, `OK (skipped=18)`, exit 0, 43 s |
| Headful, full | `Ran 171 tests`, `OK (skipped=1)`, exit 0, 80 s |
| `check-captures.py`, final code | exit 0, 16 of 16 every step, UC1 2.0 to 2.8 s, UC2 0.2 to 0.3 s, oracle results as on 2026-12-20 |
| `run-fast-checks.ps1` | Python quality and simulator tests passed, exit 0 |
| `git diff --check` | clean |

Not run, as before: `run-slicer-tests.ps1 -Target Build -Headful`, and manual
verification.

### Files

Created: `scripts/development/uc1-patches/0004-cuda-error-exit.patch` (LF).
Modified: `build-uc1.ps1`, `measure-uc1.py`, `check-captures.py`,
`SLIAFlowUc1Run.py`, `SLIAFlowLogic.py`, `SLIAFlowWidget.py`,
`SLIAFlowTest.py`, the module README, `uc1_changes.md`, `uc1_performance.md`,
`uc1_local_build.md`, `capture_compatibility.md`, this card (moved from
backlog).

### Per-capture result, 2026-12-20, final code

| Capture | Lines x samples | Cube | UC1 | UC1 oracles | UC2 | UC1 s | UC2 s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| S-N-002-01 | 1080 x 1301 | PASS | PASS | PASS (99.99% of pca.bmp exact) | PASS | 5.5 | 0.9 |
| S-N-002-02 | 1080 x 1301 | PASS | PASS | PASS (99.99% of pca.bmp exact) | PASS | 4.3 | 0.8 |
| S-N-002-03 | 1080 x 1301 | PASS | PASS | PASS (99.98% of pca.bmp exact) | PASS | 4.1 | 0.8 |
| S-N-002-04 | 1080 x 1080 | PASS | PASS | PASS (99.97% of pca.bmp exact) | PASS | 3.6 | 0.6 |
| S-N-003-01 | 1080 x 1080 | PASS | PASS | PASS (99.97% of pca.bmp exact) | PASS | 3.5 | 0.6 |
| S-N-003-02 | 1080 x 1301 | PASS | PASS | PASS (99.98% of pca.bmp exact) | PASS | 4.5 | 0.7 |
| S-N-003-03 | 1080 x 1301 | PASS | PASS | PASS (99.99% of pca.bmp exact) | PASS | 4.4 | 0.6 |
| S-N-005-01 | 1080 x 1301 | PASS | PASS | PASS (99.98% of pca.bmp exact) | PASS | 4.2 | 0.7 |
| S-N-005-02 | 1080 x 1301 | PASS | PASS | PASS (99.99% of pca.bmp exact) | PASS | 4.1 | 0.7 |
| S-N-005-03 | 1080 x 1301 | PASS | PASS | PASS (100.00% of pca.bmp exact) | PASS | 4.3 | 0.7 |
| S-N-006-01 | 1080 x 1301 | PASS | PASS | PASS (99.99% of pca.bmp exact) | PASS | 4.5 | 0.7 |
| S-N-006-02 | 1080 x 1301 | PASS | PASS | PASS (99.99% of pca.bmp exact) | PASS | 4.4 | 0.7 |
| S-N-006-03 | 1080 x 1301 | PASS | PASS | PASS (99.94% of pca.bmp exact) | PASS | 4.2 | 0.8 |
| S-N-007-01 | 1080 x 1301 | PASS | PASS | PASS (99.99% of pca.bmp exact) | PASS | 4.5 | 0.7 |
| S-N-007-02 | 1080 x 1301 | PASS | PASS | PASS (99.99% of pca.bmp exact) | PASS | 4.4 | 0.6 |
| S-N-007-03 | 1080 x 1301 | PASS | PASS | PASS (99.99% of pca.bmp exact) | PASS | 4.6 | 0.5 |

### Observations

- The laptop was busy on 2026-12-20: 3.5 to 8 GB RAM free, 0.75 to 2 GB of GPU
  memory used by other programs. UC1 was two to three times slower than in
  October on every size. At 2300 x 2300 it took up to 55 s against SLIAFlow's
  60 s timeout; a timeout is a reported failure, not a blank result. Not
  changed here.
- Re-run on 2026-12-21 with the laptop less busy: 2300 x 2300 took 15 to 16 s
  with about 7 GB of RAM free, as in October, but 44 s on a run that started
  with 1.3 GB free. Captures took 2.0 to 2.7 s in UC1. Low free RAM, not GPU
  load, is the most likely cause of the slow runs (not traced). The timeout
  risk remains only for a cube near the limit on a laptop short of RAM.
- A received cube over the limit cannot arrive while the 1 GiB message limit
  holds; its refusal is tested with the limit lowered.

### Per-capture result, 2026-12-21, final code, laptop less busy

`check-captures.py`, exit 0, 16 of 16 every step. Oracle results identical to
2026-12-20.

| Capture | Lines x samples | UC1 s | UC2 s |
| --- | --- | --- | --- |
| S-N-002-01 | 1080 x 1301 | 2.5 | 0.5 |
| S-N-002-02 | 1080 x 1301 | 2.3 | 0.3 |
| S-N-002-03 | 1080 x 1301 | 2.3 | 0.2 |
| S-N-002-04 | 1080 x 1080 | 2.1 | 0.2 |
| S-N-003-01 | 1080 x 1080 | 2.0 | 0.2 |
| S-N-003-02 | 1080 x 1301 | 2.7 | 0.2 |
| S-N-003-03 | 1080 x 1301 | 2.6 | 0.2 |
| S-N-005-01 | 1080 x 1301 | 2.5 | 0.2 |
| S-N-005-02 | 1080 x 1301 | 2.4 | 0.2 |
| S-N-005-03 | 1080 x 1301 | 2.5 | 0.2 |
| S-N-006-01 | 1080 x 1301 | 2.7 | 0.3 |
| S-N-006-02 | 1080 x 1301 | 2.6 | 0.2 |
| S-N-006-03 | 1080 x 1301 | 2.5 | 0.2 |
| S-N-007-01 | 1080 x 1301 | 2.6 | 0.2 |
| S-N-007-02 | 1080 x 1301 | 2.6 | 0.2 |
| S-N-007-03 | 1080 x 1301 | 2.6 | 0.2 |

## Review findings

Review of the staged, unstaged and untracked changes against `main`,
2026-12-21, as pasted by the owner. The reviewer ran `git diff HEAD --check`,
five focused headless tests and `run-fast-checks.ps1` (all exit 0) and kept
the task active. Each finding was checked against the code before it was
changed:

1. **P2, the size ladder could count a reported GPU failure as a pass.**
   Confirmed: `sizes` and `run` recorded `cudaError` but failed only on the exit
   code, a timeout or the images. Fixed: both fail on the line.
2. **P2, a stale identity file could apply the measured limit to another
   executable.** Confirmed: the identity described the reference source, not
   the staged files. Fixed: the identity records the binaries' and
   `parameters.txt`'s SHA-256, outside the build ID; `assertRunnable`,
   `check-captures.py` and `measure-uc1.py` refuse a mismatch; the size results
   record the identity.
3. **P2, the GPU checked at build time could differ from the GPU UC1 uses.**
   Confirmed by inspection (one GPU here). Fixed: the build records the
   checked GPU's UUID, and every UC1 start sets `CUDA_VISIBLE_DEVICES` to it;
   `measure-uc1.py` samples that GPU's memory.
4. **P3, patch 0004 discarded the synchronisation status.** Confirmed. In
   practice `cudaGetLastError` most likely returned the same error (the 2430 x
   2430 failure was caught), but it relied on that. Fixed: the status is kept
   and reported first.

The reviewer also noted that the patch is untracked and must be included in
the commit. Not a code change; it stands for the commit.

Found while fixing, not changed (outside the findings): `git apply` writes
patched files with CRLF (`.gitattributes` `text=auto`), so the comment in
`build-uc1.ps1` that they stay byte for byte what the patch describes is not
accurate (`uc1_changes.md`).

## Human approval

*Approved by the project owner on 2026-12-21, after the review findings were
fixed: "commit push move the task to done and prepare it to pr".* The owner
added that the hardware is the laptop the project has, and that measuring on
limited hardware is useful to see how UC1 behaves there, so the 2300 x 2300
limit and the slow runs with little free RAM are findings about this laptop,
not failures of the task.

Not done before completion: the manual verification in the built application
(*Manual verification*), and `run-slicer-tests.ps1 -Target Build -Headful`,
which goes with it. The review fixes were not reviewed again. Every automated
check in *Review changes, 2026-12-21* passed on the final code.
