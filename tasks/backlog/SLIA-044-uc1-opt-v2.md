---
id: SLIA-044
title: UC1 opt_v2 - verify compatibility before replacing the working build
status: backlog
branch:
priority: high
depends_on: SLIA-040
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0003, ADR-0004, ADR-0006]
---

# SLIA-044 - UC1 opt_v2 - verify compatibility before replacing the working build

## Goal

Evaluate IUMA's opt_v2 on this laptop alongside the working UC1 build.
Adopt it only after the existing path from a received HS cube through Capture,
UC1 and UC2 passes end to end and all five UC1 views are available. Keep the
working build and existing spectral mapping if the candidate is incompatible.

## Context

*Created on 2026-12-10* at the project owner's request, from the review of
2026-12-09 (`workspace/reports/UC1_y_AcquisitionApp_novedades_2026-12-09.md`,
gitignored) and the WP3 monthly meeting minutes of 2026-11-23.

- `GPU_optimization` has one new commit, **opt_v2** (225afb1, 2026-11-27). It
  is a large rewrite of the GPU version. The commit reports 4096 x 3000 x 93
  going from 2,822 ms to 655 ms on an RTX 4090. On the H100, 1,767 ms went to
  443 ms measured with majority voting still serial; with majority voting on
  OpenMP, `GUIDE.md` estimates about 340 ms, not measured. These are IUMA's and
  BSC's figures, not measured here. At the
  meeting BSC said the aim was under 1 s per image on GPU, so that the camera,
  not the processing, is the bottleneck. It goes into the WP4 deliverable
  (month 38, probably end of January 2027).
- The working build uses the vendored copy in
  `workspace/components/UC1_Brain_Tumor-GPU_optimization/` at 2e8b217.
- **None of the three patches applies** (`git apply --check` on opt_v2). The
  code around them changed (`main.cu`, `data_loader`, `functions.cu`,
  `functions_cuda.cu`). The three problems are still in opt_v2:
  - `0001-band-guard`: reading outside the cube when it has fewer bands than
    the model expects;
  - `0002-calibrated-float32-input`: SLIAFlow's calibrated float32 cube as
    input;
  - `0003-jacobi-equal-diagonal`: `a_ij / (a_jj - a_ii)` divides by zero when
    two diagonal elements are equal; the line is unchanged.
- **`kmeans.bmp` is gone.** opt_v2 writes only a binary dump (`.km.bin`),
  and only when the `STRATUM_DUMP` variable is set. SLIAFlow shows
  `kmeans.bmp` as one of its five outputs (`SLIAFlowUc1Run.OUTPUT_FILE_NAMES`),
  and `check-uc1.py`, `check-captures.py` and `measure-uc1.py` read it.
- **opt_v2 reserves a 30 GB GPU memory pool at start** (`gpu_pool.hpp`). This
  laptop's RTX 5050 has 8 GB. `STRATUM_POOL_GB` sets the size. Neither pool
  failure stops UC1: if the pool cannot be reserved it prints
  `[POOL] FATAL: cudaMalloc failed for pool` and carries on with no pool, and
  if the pool runs out during a run it prints `[POOL] FATAL: out of pool
  memory` and hands back a null pointer.
- **Release and intermediate binaries.** `GUIDE.md` builds the release with
  `-DPOOL_FIX` (keeps the pool's free list sorted so it can be reused). The
  release binary writes the final `imageRGB.bmp`. The `intermediate` target
  (`-DPROFILE_MODE -DINTERMEDIATE_OUTPUT`) adds the intermediate BMPs, and
  SLIAFlow runs that target today (`stratum.opt.intermediate.exe`).
- `STRATUM_DUMP` also turns on KNN diagnostics: it copies the neighbour table
  to the host, hashes it and writes `.knn.bin`, as well as `.km.bin`.
- **Where the staged source comes from is not checked.** `build-uc1.ps1` does
  not name a commit. Its SHA-256 assertion rebuilds the reference from the
  same vendored copy it staged, so it proves only that the staged tree is that
  copy plus the patches, not that the copy is a given commit.
- **The build changes.** `HySimeFilter/` is removed. OpenMP and new defines
  come in: `-DOPTIMIZE_KMEANS=0 -DKMEANS_SHARED=0 -DKMEANS_BPP
  -DKMEANS_BPP_SHARED -DCOD_MERGED`, plus `-lcublas`. The Makefile's gcc
  options (`-fopenmp`, `-march=native`) need review for Windows. The installed
  MSVC 14.44 rejects opt_v2's OpenMP array-section reduction with `/openmp`
  in an isolated syntax test (C2059, C3031, exit 2). A compatible build or
  supported Windows build recipe is needed from IUMA/BSC.
  `build-uc1.ps1` builds today with `-DOPTIMIZE_KMEANS=1 -DPCA_PD=1`.
- **PCA is FP32 by default** (`OPT=2`, `-DPCA_PD=0`); today SLIAFlow builds
  FP64. BSC said at the meeting that removing PCA does not lower accuracy. Its
  PCA and majority-voting batch tests run until the end of January, so UC1 may
  change again before the EU review (proposed for 2027-02-26).
- The KNN search uses a fixed window of 15. The program still reads line 11
  of `parameters.txt`.
- The SVM model and the `pca/svm/knn/imageRGB.bmp` names are unchanged.
  `GPU_optimization` does not start from UC1's new `main`, whose retrained
  models (ESS/ACO, 5 folds) are CPU only.
- `ADR-0004` decision 3 documents the existing patch mechanism.
  `SLIA-042` uses 2430 x 2430 to provoke a failure in the current build.
  Any compatible candidate needs its own verified capacity and failure behaviour.

## Requirements

### 1. Stage opt_v2

- Stage the IUMA/BSC Windows-compatible candidate separately from the active
  build. Record its commit or release ID. When staging source, check its
  source and model files against a SHA-256 manifest tied to that commit.
  A file that differs, is missing or is extra stops staging the candidate.

### 2. Preserve the current input contract

- Keep SLIAFlow's existing 109-to-93 spectral mapping and calibrated float32
  input path. Check that the candidate accepts the mapped input and handles
  the cases covered by patches 0001-0003. IUMA/BSC owns any UC1 changes
  required for that compatibility.
- Limit SLIAFlow changes to the minimum needed in staging, launch, input and
  output handling, and presentation. If that cannot preserve the complete
  flow, keep the current build in use and record the blocker.

### 3. Build on this laptop

- Use the Windows binary or build recipe supported by IUMA/BSC for this GPU.
  Record the toolchain and flags in `uc1_local_build.md`.
- The candidate needs the outputs of the `intermediate` target for the
  existing views. Record the binary SLIAFlow uses and measure its wall time
  separately from Capture's total time.
- `STRATUM_POOL_GB` is set to a measured value that fits 8 GB with Slicer open
  and the largest capture UC1 runs today, with the free VRAM margin written
  down. The value is defined in one place: SLIAFlow's runner and the three
  scripts (`check-uc1.py`, `check-captures.py`, `measure-uc1.py`) all read
  it from there, and a test checks they agree.
- If building from source, record the expected warnings for that build.

### 3b. Pool failures end the run

- If the pool cannot be reserved, or runs out during a run, the run fails with
  a visible error, and no output of that run is shown or published.
  `SLIAFlowUc1Run` treats `[POOL] FATAL` in UC1's output as a failure, as it
  already treats `Path too long`. Both cases are tested: a `STRATUM_POOL_GB`
  larger than the GPU for the first, and one too small for the cube for the
  second.
- Coordinate the candidate's capacity and process failure handling with
  `SLIA-042`. Any changes to error handling inside UC1 belong to IUMA/BSC.

### 4. `kmeans.bmp`

Keep `kmeans.bmp` in the output selector. Show a short caption when selected,
with the Spanish wording “Clústeres sin clase”. The candidate must supply
the current run's BMP or a documented cluster-label output that SLIAFlow can
render as a BMP, preserving dimensions and orientation. If conversion uses
`.km.bin`, test missing and truncated dumps and measure the cost of
`STRATUM_DUMP`. If the view cannot be produced, keep the current UC1 build.

### 5. PCA precision

Record the PCA precision supplied or supported by IUMA/BSC. Compare its
outputs on `S-N-002-04` with the current build.

### 6. Outputs compared and the baseline recorded

- Before the old binary is replaced, its outputs on `S-N-002-04` are kept as
  the comparison reference, with its five-run spread, as `SLIA-034` measured
  it.
- Both versions run five times on the same data. Compare differences in
  `kmeans.bmp` and `imageRGB.bmp` with the old build's run-to-run spread
  (`uc1_performance.md`, Trials).
- For the class maps (`svm.bmp`, `knn.bmp`, `imageRGB.bmp`), the comparison gives an
  old-class-by-new-class table of pixel counts: which classes gain or lose
  pixels, and how many. Other outputs give the share of pixels that differ.
  A difference is written down, not hidden.
- The checks of the calibrated image and of PCA keep their independent oracle
  (`uc_oracles.py`); they are not replaced by opt_v2's own output. If FP32 PCA
  is chosen and needs a wider tolerance, the new tolerance is measured and
  written down.
- The owner approves the differences. Only then do `check-uc1.py`'s recorded
  hashes become opt_v2's, with the date and commit.
- `check-captures.py` runs all 16 IUMA captures.
- `measure-uc1.py` times the binary SLIAFlow runs on its own, separately from
  Capture's total time, as `SLIA-034` did. `uc1_performance.md` gets the new
  figures beside the old ones.

### 7. The whole flow

- The built application, with the stand-in for IUMA's app sending a recorded
  capture on 18946, receives the cube, and Capture runs UC1 opt_v2 and UC2 and
  shows the results. No code change in UC2 is expected.

### 8. Documents

`uc1_changes.md`, `uc1_local_build.md`, `uc1_performance.md`,
`capture_compatibility.md` and the module README, where they name the commit,
the build, the outputs or the times.

## Out of scope

- UC1's `main`: its retrained models, the CPU pipeline, the probability planes.
  Using the retrained models on the GPU is a question for BSC first.
- The `GPU_AMD_APU` and `CPU_optimization` branches.
- `SLIA-042`'s error exit and size limit.
- Any change to IUMA's Acquisition App or to UC2.
- Changes to UC1 algorithm source, model or algorithm settings by SLIAFlow.

## Files allowed

Proposed; confirmed at specification.

- `scripts/development/build-uc1.ps1`
- `scripts/development/check-uc1.py`
- `scripts/development/check-captures.py`
- `scripts/development/measure-uc1.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowUc1Run.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowWidget.py` (K-means caption)
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowTest.py`
- `scripts/development/uc1-patches/` candidate source and model hash manifest (new, if staging source)
- `extensions/SLIAFlow/README.md`
- `docs/development/uc1_changes.md`, `uc1_local_build.md`,
  `uc1_performance.md`, `capture_compatibility.md`

## Relevant skills and references

- Slicer skill for the module change and its tests.
- The clone of IUMA's UC1 at
  `C:\Users\AlejandroHerrera\Desktop\projects\UC1_git_sin_modificar\stratum-refsUC1_Brain_Tumor`
  (read only), commit 225afb1 and its Makefile.
- `docs/development/uc1_changes.md` (how a patch is added),
  `uc1_local_build.md`, `uc1_performance.md`, `SLIA-034` (how timings were
  measured).

## Implementation plan

To be written at specification.

## Acceptance criteria

To be written at specification. At least:

1. The supported Windows candidate is verified and staged separately.
   When staging source, `build-uc1.ps1` refuses a copy that differs from the
   candidate's manifest.
2. UC1 runs on this laptop, with Slicer open, with the chosen
   `STRATUM_POOL_GB` on the largest of the 16 captures. The runner and the
   three scripts use the same value.
3. A pool that cannot be reserved, and a pool that runs out, each end the run
   with a visible error and no output shown.
4. Each output on `S-N-002-04` is compared with today's, over five runs, with
   the class table for the class maps. The result is written in
   `uc1_changes.md` and approved by the owner, and only then does
   `check-uc1.py` pass with the new recorded hashes.
5. `check-captures.py` passes 16 of 16.
6. All five views remain available, including the current run's `kmeans.bmp`
   with its short caption.
7. The built application shows the whole flow from a cube received on 18946,
   using the existing spectral mapping. If the candidate fails acceptance,
   the working build remains in use.

## Test plan

To be written at specification. Proposed:

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | Stage the supported candidate and check the existing build remains available; test a changed source file if staging source | scripted |
| 2 | `measure-uc1.py` on the largest capture with Slicer open; a test that the pool size has one source | scripted, automated |
| 3 | `SLIAFlowTest` tests on `[POOL] FATAL` output; `measure-uc1.py` with a pool too large and too small | automated, scripted |
| 4 | `check-uc1.py`, five runs per version, and the owner's approval | scripted, manual |
| 5 | `check-captures.py` | scripted |
| 6 | `SLIAFlowTest` checks the five outputs and the K-means caption; test conversion failures if applicable | automated |
| 7 | Manual step 1 | manual |

## Manual verification

To be written at specification: the built application, the stand-in sending
`S-N-002-04` on 18946, Capture, and the five views
with UC2's map.

## Risks

- An incompatible candidate may require a new release from IUMA/BSC.
  Stage it separately so the working flow remains available during evaluation.
- `STRATUM_POOL_GB` too small fails a run that would fit; too large fails on
  this laptop. It is measured, not guessed.
- BSC may release another UC1 version before the end of January. The port
  makes the next one easier, but it may have to be repeated.
- FP32 PCA can change the classification on some pixels. Requirement 5 measures
  it.

## Documentation impact

Requirement 8.

## Completion evidence

## Review findings

## Human approval
