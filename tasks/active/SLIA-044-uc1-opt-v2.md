---
id: SLIA-044
title: UC1 opt_v2 - verify compatibility before replacing the working build
status: active
branch: feature/SLIA-044-uc1-opt-v2
priority: high
depends_on: SLIA-040
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0003, ADR-0004, ADR-0006]
---

# SLIA-044 - UC1 opt_v2 - verify compatibility before replacing the working build

## Goal

Build and evaluate IUMA's opt_v2 (225afb1) on this laptop, with local
compatibility patches where needed, alongside the working UC1 build.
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
  in an isolated syntax test (C2059, C3031, exit 2). The local trial can use
  the upstream `MV_SERIAL` switch to isolate that build issue, or a portable
  implementation of the same integer reduction.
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

- Stage 225afb1 separately from the active build. Before applying patches,
  check its source and model files against a SHA-256 manifest made from
  that commit. Reject missing, extra or changed files. Build the candidate
  and run it explicitly from the trial directory so the current executable,
  model, parameters and baseline remain available.
- Keep any UC1 changes as versioned patches applied to the trial at staging.
  Record their purpose, order and verification in `uc1_changes.md`.

### 2. Preserve the current input contract

- Keep SLIAFlow's existing 109-to-93 spectral mapping and calibrated float32
  input. Port the existing protections in patches 0001-0003 where still
  needed: band and weights checks, calibrated float32 input, and Jacobi with
  equal diagonals. Retain the independent tests for each protection.
- Check the fixed KNN window at the input boundary with cubes shaped
  14 × N, N × 14 and at the supported boundary. If the candidate cannot
  process a shape safely, refuse it before Capture with the size and reason.
  Exercise both disk and received inputs. Keep the existing band mapping.
- Limit SLIAFlow changes to the minimum needed in staging, launch, input and
  output handling, and presentation. If that cannot preserve the complete
  flow, keep the current build in use and record the blocker.

### 3. Build on this laptop

- Build the candidate with nvcc and MSVC for `sm_120`, including
  `-DPOOL_FIX`. First try the upstream `MV_SERIAL` switch for majority
  voting. A local portable parallel reduction is allowed if needed for the
  trial. Check that the serial and parallel versions give the same vote
  counts and final labels from the same KNN labels and K-means assignments.
  Record the timing and selected variant. Record the toolchain and flags in
  `uc1_local_build.md`.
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
  already treats `Path too long`. The three scripts also count this marker as
  a failure even if UC1 exits 0 and writes BMPs. Both cases are tested: a `STRATUM_POOL_GB`
  larger than the GPU for the first, and one too small for the cube for the
  second.
- Coordinate patch numbering and capacity tests with `SLIA-042`. If its
  CUDA error patch is already in use, forward-port it and verify the failure
  path on opt_v2. Use a reproducible failure for the candidate and record
  the measured limit. The current build's 2430 × 2430 case is a reference.

### 4. `kmeans.bmp`

Keep `kmeans.bmp` in the output selector with the short caption
“Clústeres sin clase”. Restore it with a local output-only patch or convert
the current run's `.km.bin` cluster labels outside UC1. Specify the dimensions,
orientation and palette. If using the dump, test missing and truncated
files and measure the cost of `STRATUM_DUMP`. If the view cannot be produced,
keep the current UC1 build as the default.

### 5. PCA precision

Build FP32 and FP64 trial variants and compare them on `S-N-002-04` with
the same settings otherwise. Record the maps, independent PCA check,
runtime and VRAM for both. Record the owner's choice before any promotion.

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
- Model changes, retraining and algorithm redesign. Local patches are
  limited to the compatibility, failure handling and output work above.

## Files allowed

Confirmed at specification, 2026-12-10.

UC1 staging, patches and checks:

- `scripts/development/build-uc1.ps1`
- `scripts/development/uc1-patches/opt_v2/source-manifest.sha256` (new)
- `scripts/development/uc1-patches/opt_v2/0001-band-guard.patch` (new)
- `scripts/development/uc1-patches/opt_v2/0002-calibrated-float32-input.patch` (new)
- `scripts/development/uc1-patches/opt_v2/0003-jacobi-equal-diagonal.patch` (new)
- `scripts/development/uc1-patches/opt_v2/0004-kmeans-bmp.patch` (new)
- `scripts/development/uc1-patches/opt_v2/0005-msvc-portability.patch` (new,
  only if the MSVC build needs it; see plan step 3)
- `scripts/development/check-uc1.py`
- `scripts/development/check-captures.py`
- `scripts/development/measure-uc1.py`

The existing `0001`-`0003` patches in `scripts/development/uc1-patches/` are
not changed: the working build keeps them. `build-uc1.ps1` reads only the
top folder's `*.patch`, so the `opt_v2/` subfolder never reaches it.

Module:

- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowUc1Run.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowLogic.py` (selected
  build and the size check before Capture)
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowWidget.py` (K-means caption,
  and the received cube's size check before Capture freezes anything; added
  at implementation, within requirement 2: the received path had no check
  before freezing other than that a cube exists)
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowTest.py`
- `extensions/SLIAFlow/README.md`

Documents and card:

- `docs/development/uc1_changes.md`, `uc1_local_build.md`,
  `uc1_performance.md`, `capture_compatibility.md`
- this card

Outside the repository's tracked files, and not source: the vendored candidate
`workspace/components/UC1_Brain_Tumor-opt_v2/` (gitignored, written once by
`git archive` from the read-only clone) and everything under `build/uc1/`.

## Relevant skills and references

- Slicer skill for the module change and its tests (`QProcess` environment,
  i18n strings).
- The clone of IUMA's UC1 at
  `C:\Users\AlejandroHerrera\Desktop\projects\UC1_git_sin_modificar\stratum-refsUC1_Brain_Tumor`
  (read only), commit 225afb1: `gpu_single_bsq/source/Makefile`,
  `ablation_support.hpp`, `gpu_pool.hpp`, `GUIDE.md`.
- `docs/development/uc1_changes.md` (how a patch is added),
  `uc1_local_build.md`, `uc1_performance.md`, `SLIA-034` (how timings were
  measured), `docs/development/testing_strategy.md`.

## Implementation plan

Decisions taken at specification, within the requirements:

- **D1. Where the candidate comes from.** `git archive 225afb1
  gpu_single_bsq/source svm_model` from the read-only clone, extracted once to
  `workspace/components/UC1_Brain_Tumor-opt_v2/`. The clone is never written
  to; the vendored copy is never written to after extraction.
- **D2. Manifest.** `uc1-patches/opt_v2/source-manifest.sha256` lists each
  file of those two trees at 225afb1 with its SHA-256, computed from the
  commit's blobs (`git cat-file`), not from the extracted copy. Its header
  names the commit. `build-uc1.ps1 -Candidate opt_v2` refuses a missing,
  extra or changed file before any patch is applied.
- **D3. Separate trees.** The candidate is staged in `build/uc1/opt_v2/`, its
  variants in `build/uc1/variants/<name>/`. `build/uc1/UC1/`, its binaries,
  model, parameters and saved baseline are never touched by a candidate
  build. The binaries keep their names (`stratum.opt.exe`,
  `stratum.opt.intermediate.exe`) so the runner and scripts launch them the
  same way.
- **D4. Selecting the build.** SLIAFlow keeps running `build/uc1/UC1/` by
  default. The environment variable `SLIAFLOW_UC1_BUILD=opt_v2`, read at each
  Capture, selects `build/uc1/opt_v2/`; unset or `current` selects the working
  build; any other value refuses Capture and names the allowed values. The
  panel's UC1 message names the build that ran. No new widget: an environment
  variable disappears with the shell, so a trial cannot stay selected by
  accident. Promoting opt_v2 to the default is a one-line change made only
  after the owner's approvals (requirement 6 and 5).
- **D5. Pool size, one place.** `UC1_POOL_GB` in `SLIAFlowUc1Run.py`. The
  runner puts `STRATUM_POOL_GB` in the `QProcess` environment for the
  candidate; the three scripts import the constant from `SLIAFlowLib`. A test
  reads the three scripts and fails if one defines its own value.
- **D6. Pool failures.** `[POOL] FATAL` on either stream fails the run in the
  runner, after the exit-code checks and beside `Path too long`, for any
  build, and in the three scripts even with exit 0 and BMPs written.
- **D7. Smallest cube.** opt_v2's KNN v4 reads a fixed 15 x 15 window
  (`startY = max(0, min(nrows - 15, ...))`), so a side under 15 reads outside
  the image. `Uc1Build.minimumSide` is 15 for the candidate and none for the
  working build (its behaviour is unchanged). Capture refuses a smaller cube
  before freezing anything, from disk (`loadConfiguredUc1Input`) and from
  the app (the received-cube path), with the size, the limit and the reason,
  and `assertRunnable` repeats the check.
- **D8. `kmeans.bmp`.** Output-only patch `0004`: the working build's
  `writeKmeansBMP` (same dimensions, row order and palette as today's file),
  called at the same point under `INTERMEDIATE_OUTPUT`, reading opt_v2's
  `int8_t` labels. No `STRATUM_DUMP`, so no dump cost and no dump-file
  failure modes.
- **D9. PCA.** The trial candidate is FP64 (`-DPCA_PD=1`), as the working
  build is, so the first comparison isolates the rewrite. FP32
  (`-DPCA_PD=0`, upstream's default) is the variant `optv2-fp32`. The owner
  chooses before promotion.
- **D10. Majority voting.** `-DMV_SERIAL` first. A portable parallel reduction
  is added only if the serial version is the bottleneck, and then its vote
  counts and labels are compared with the serial version's on the same input.

Steps:

1. Extract 225afb1 (D1), write the manifest (D2).
2. Port patches 0001-0003 onto 225afb1, then write 0004 (D8). Each one is
   checked with `git apply --check` against a fresh copy.
3. `build-uc1.ps1 -Candidate opt_v2`: manifest check, staging into
   `build/uc1/opt_v2/`, patches from `uc1-patches/opt_v2/`, then nvcc + MSVC
   for `sm_120` with opt_v2's source list (no `HySimeFilter/`), its defines,
   `-DPOOL_FIX -DMV_SERIAL -DPCA_PD=1`, `-lcublas`, and `/openmp` for the
   host. `-march=native`, `-ldl` and `-lgomp` have no MSVC equivalent and are
   dropped, as recorded in `uc1_local_build.md`. If MSVC still rejects
   opt_v2's host code, `0005-msvc-portability.patch` makes the smallest
   change that builds, behaviour unchanged. The expected warnings of each
   candidate binary are recorded and enforced like the working build's.
   `-Variant` works with `-Candidate`.
4. Module: D4, D5, D6, D7, and the K-means caption. Tests first, each seen
   failing against the current code.
5. Scripts: `--build {current,opt_v2}` in `check-uc1.py` and
   `check-captures.py`; pool size from D5 and the pool marker (D6) in all
   three; in `measure-uc1.py` a `compare` subcommand that runs both builds
   five times on the same mapped cube and writes the class tables
   (requirement 6).
6. Measure: pool high-water mark (`alloc_peak_gib`) and free VRAM with Slicer
   open on the largest capture (1080 x 1301), choose `UC1_POOL_GB`; force
   both pool failures; FP32 against FP64; five runs of each build on
   `S-N-002-04`; times of the binary alone.
7. Stop for the owner: the comparison and the PCA choice. Only after the
   approvals: record the new hashes in `check-uc1.py`, run `check-captures.py`
   on all 16 with the candidate, and promote (D4).
8. Documents.

## Acceptance criteria

1. The extracted 225afb1 source and model match the manifest, and a changed,
   missing or extra file is refused before patching. The candidate patches
   apply, both candidate binaries build in `build/uc1/opt_v2/` with only their
   recorded warnings, and `build/uc1/UC1/` is byte-identical before and after
   a candidate build.
2. The candidate runs on this laptop, with Slicer open, with `UC1_POOL_GB` on
   the largest of the 16 captures, with the free VRAM margin recorded. The
   runner and the three scripts take the pool size from one constant.
3. A pool that cannot be reserved, and a pool that runs out, each end the run
   with a visible error and no output shown, in SLIAFlow and in the three
   scripts, including when UC1 exits 0 and writes BMPs.
4. Each output on `S-N-002-04` is compared with the working build's over five
   runs per build, with the class table for `svm.bmp`, `knn.bmp` and
   `imageRGB.bmp` and the share of differing pixels for the others, written in
   `uc1_changes.md`. After the owner approves the differences,
   `check-uc1.py --build opt_v2` passes with the new recorded hashes.
5. `check-captures.py --build opt_v2` passes 16 of 16.
6. All five views remain available with the candidate, including the current
   run's `kmeans.bmp`, and the K-means view carries the caption
   “Clústeres sin clase”.
7. The built application, with the stand-in sending a recorded capture on
   18946, runs Capture with the candidate selected and shows the five views
   and UC2's map; with the working build selected it still does. If the
   candidate fails acceptance, the working build stays the default.
8. The band, missing-weights, short float32 input and equal-diagonal checks
   pass on the candidate. A cube with a side under 15 is refused before
   Capture with its size and the reason, from disk and from the app, and a
   15-pixel side runs.
9. FP32 and FP64 builds and the majority-voting variant used have their
   outputs, independent PCA check, runtime and VRAM recorded side by side, and
   the owner's PCA choice is recorded before promotion.

## Test plan

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `build-uc1.ps1 -Candidate opt_v2 -Clean`; the same with `-CandidateSource` pointing at a scratch copy with one changed, one missing and one extra file (each refused); SHA-256 of `build/uc1/UC1/` before and after | scripted |
| 2 | `measure-uc1.py` on S-N-002-01 (1080 x 1301) with Slicer open, reading `alloc_peak_gib` and `nvidia-smi` free memory; `SLIAFlowTest.test_uc1PoolSizeHasOneSource` | scripted, automated |
| 3 | `SLIAFlowTest.test_uc1PoolFatalFailsRun` and `test_uc1PoolFatalWithExitZeroAndOutputs`; run `check-uc1.py`, `check-captures.py` and `measure-uc1.py` with `--build opt_v2 --pool-gb 64` for reservation failure and `--pool-gb 1` for exhaustion | automated, scripted |
| 4 | `measure-uc1.py run` (five runs per build), using `--baseline wb-20261210` for the candidates, then `report`, the owner's approval and `check-uc1.py --build opt_v2` | scripted, manual |
| 5 | `check-captures.py --build opt_v2` | scripted |
| 6 | `SLIAFlowTest.test_uc1KmeansCaption`; `check-uc1.py --build opt_v2` checks `kmeans.bmp` is written, 1080 x 1080, with K-means' cluster count | automated, scripted |
| 7 | Manual steps 1-3 | manual |
| 8 | `check-uc1.py --build opt_v2` (band guard, missing weights, short read, PCA oracle on the equal-band cube; 14 x N, N x 14 and 15 x N cubes); `SLIAFlowTest.test_uc1CandidateRefusesNarrowCubeFromDisk` and `..._FromApp` | scripted, automated |
| 9 | `build-uc1.ps1 -Candidate opt_v2 -Variant optv2-fp32` with the FP32 defines in `uc1_local_build.md`; `measure-uc1.py run` for each candidate against the same working trial. Compare FP32 and FP64 and record the results in `uc1_performance.md` | scripted |

Tests to add or change, and how each one will be shown to fail first:

- `test_uc1PoolFatalFailsRun`, `test_uc1PoolFatalWithExitZeroAndOutputs`: a
  stand-in process exits 0, writes valid BMPs and prints `[POOL] FATAL`;
  today's runner reports success.
- `test_uc1PoolSizeHasOneSource`: fails until the constant exists and the
  scripts import it.
- `test_uc1BuildSelection`: `SLIAFLOW_UC1_BUILD` unset, `current`, `opt_v2`
  and an unknown value; today there is no selection, so the candidate value
  still runs `build/uc1/UC1/` and the unknown value is not refused.
- `test_uc1CandidateEnvironmentHasPoolSize`: the candidate's process gets
  `STRATUM_POOL_GB`; fails today (no environment set).
- `test_uc1CandidateRefusesNarrowCubeFromDisk` / `..._FromApp`: 14 x 20 and
  20 x 14 cubes with the candidate selected are refused before Capture,
  15 x 20 is accepted; today all are accepted.
- `test_uc1KmeansCaption`: the result panel caption for `kmeans.bmp` includes
  “Clústeres sin clase”; fails today.
- Scripts: each new check in `check-uc1.py` is run once against a build
  without the patch it covers (as `uc1_changes.md` records for 0001-0003), or
  for the pool marker against a run made to fail.

## Manual verification

| # | Action | Expected observation | Result |
| --- | --- | --- | --- |
| 1 | Start the built application from PowerShell with `$env:SLIAFLOW_UC1_BUILD = "opt_v2"`. Start the stand-in sending `S-N-002-04` on 18946 and wait for the cube. Press Capture. | The UC1 message names opt_v2 and the time. The five outputs can be selected; `kmeans.bmp` shows coloured clusters with “Clústeres sin clase” in its caption. UC2's map appears. | |
| 2 | Close the application. Start it again without the variable (or with `current`), receive the same cube and press Capture. | The UC1 message names the working build; the five outputs and UC2's map appear as before this task. | |
| 3 | With the candidate selected, have the stand-in send a cube 14 pixels high, or set one on disk, and press Capture. | Capture is refused before anything freezes, naming the size, the 15-pixel minimum and the reason. | |

## Risks

- The candidate may need additional upstream work if the local changes
  cannot preserve the complete flow. Keep the trial available separately
  and record any unmet acceptance criteria.
- MSVC may need more than `MV_SERIAL` (`omp_set_max_active_levels` is
  OpenMP 3.0; MSVC's `/openmp` is 2.0). Patch 0005 is then a build-only
  change, and if it cannot be kept behaviour-neutral it is a blocker.
- `STRATUM_POOL_GB` too small fails a run that would fit; too large fails on
  this laptop. It is measured, not guessed.
- BSC may release another UC1 version before the end of January. The port
  makes the next one easier, but it may have to be repeated.
- FP32 PCA can change the classification on some pixels. Requirement 5 measures
  it.
- `docs/` is gitignored until `SLIA-043`, so this task's document changes
  stay in the working tree and cannot be committed with the branch until then.
- The caption is in Spanish, as the owner wrote it, inside an otherwise English
  user interface marked for translation.

## Documentation impact

Requirement 8: `uc1_changes.md` (the candidate's patches and the comparison),
`uc1_local_build.md` (toolchain, flags, expected warnings, pool size),
`uc1_performance.md` (new times beside the old), `capture_compatibility.md`
(the 16 captures on the candidate, the 15-pixel minimum) and the module README
(`SLIAFLOW_UC1_BUILD`).

## Completion evidence

Implementation and automated checks, 2026-12-10, branch
`feature/SLIA-044-uc1-opt-v2`, on this laptop (RTX 5050 Laptop, 8151 MiB;
nvcc 12.9; MSVC 14.44). Nothing committed. Manual verification and the
owner's decisions are still open (end of this section).

### Acceptance criteria

| AC | State | Evidence |
| --- | --- | --- |
| 1 | met | Manifest of 31 files from commit 225afb1's blobs. `build-uc1.ps1 -Candidate opt_v2 -Clean` built both binaries with only `#177-D` and `#550-D`; the staged tree matched its reference tree; `build/uc1/UC1/` was hash-identical before and after. `-CandidateSource` scratch copies with `main.cu` changed, `main.cu` removed and `extra.cu` added: each refused (`CHANGED`, `MISSING`, `EXTRA`, "nothing was staged or patched"), exit 1, `build/uc1/opt_v2/` hash-identical before and after. No `0005` patch was needed |
| 2 | met (FP32, with caveat) | First with `SlicerWithSLIAFlow.exe` at its start screen (FP64): 1301 x 1080 peaked at 5767 MiB with a 4 GiB pool (2384 MiB free); pool high-water marks 2.03 GiB at 1080 x 1080 and 2.45 GiB at 1301 x 1080. Then with the SLIAFlow module open (log: `Switch to module: "SLIAFlow"`), FP32 staged: 1301 x 1080, the largest recorded capture's size, peaked at 5460 MiB of 8151 (about 2.7 GiB free). `test_uc1PoolSizeHasOneSource` passed. Caveat: the host had only 2.4-2.6 GB of RAM free, and no Capture was running in the open module |
| 3 | met for the runner, `check-uc1.py` and `measure-uc1.py`; `check-captures.py` by shared code only | The runner tests cover both markers in fake processes, and `test_uc1PoolFatalThenTimeoutNamesThePool` covers a pool line followed by the timeout. `check-uc1.py --build opt_v2 --pool-gb 64` and `--pool-gb 1` both returned exit 1 (FP64). `measure-uc1.py sizes --build opt_v2 --pool-gb 1 1080x1080` (FP32) recorded the pool line and returned exit 1; the FP32 ladder's 2160 x 2160 failure also returned exit 1. Not run directly: `check-captures.py` with a forced pool failure |
| 4 | differences measured, owner approval pending | Five runs per build on `S-N-002-04`. Across all pairs with the working trial, `imageRGB.bmp` differs by 6–25 pixels in FP64 and 8–24 in FP32 out of 1,166,400. Across the five indexed pairs, total changes range from 11–25 in FP64 and 8–21 in FP32. SVM and KNN are identical. The comparison and directional counts are in `uc1_changes.md`. The reference hashes remain those of the working build |
| 5 | met (FP64 and FP32) | `check-captures.py --build opt_v2`: 16 of 16 PASS on FP64 (UC1 2.1-2.8 s), then 16 of 16 PASS on the staged FP32 build from the corrected patches (UC1 1.3-1.7 s), `build/captures/compatibility-opt_v2.md` |
| 6 | met (automated); manual step 1 open | `test_uc1KmeansCaption` passes headful. `check-uc1.py --build opt_v2`: `kmeans.bmp` written, 1080 x 1080, 24 clusters |
| 7 | **not done** | Manual steps 1-3 are the owner's. The working build stays the default |
| 8 | met | `check-uc1.py --build opt_v2` PASS: band guard, missing weights, short float32 read refused; PCA oracle 99.9709 %, at most 1 grey level; 15 x 20 and 20 x 15 crops write six of six images. `test_uc1CandidateRefusesNarrowCubeFromDisk` and `..._FromApp` pass (14 x 20 and 20 x 14 refused, 15 x 20 and 20 x 15 run) |
| 9 | owner chose FP32 for the next round (2026-12-10); adoption pending | FP64 against FP32 on `S-N-002-04`: PCA oracle 99.9709 % against 99.9712 % (both at most 1 grey level), `pca` 0 against 267 differing pixels, identical SVM and KNN, median process time 2.15 s against 1.72 s, pool peak 2.03 GiB against 1.22 GiB. Both use `MV_SERIAL`. Serial and parallel equivalence remains unverified |

### Commands and results

| Command | Result |
| --- | --- |
| `build-uc1.ps1 -Candidate opt_v2 -Clean` | OK, expected warnings only; release 1,197,056 B, intermediate 857,088 B |
| `build-uc1.ps1 -Candidate opt_v2 -Variant optv2-fp32 -Defines "... -DPCA_PD=0 ..." -Clean` | OK |
| `build-uc1.ps1 -Candidate opt_v2 -Clean` after the owner's choice (FP32 defines) and the fixes to 0002 and 0004 | OK, expected warnings only; release 1,179,648 B, intermediate 846,848 B |
| `check-uc1.py --build opt_v2` on the build staged before the 0004 fix (FP64) | FAIL as intended: "kmeans.bmp on boundary-15x20 declares 954 bytes in its header and holds 1014", exit 1 |
| `check-uc1.py --build opt_v2` / `--build current` after the fixes | PASS / PASS (candidate `pca.bmp` = recorded FP32 hash, oracle 99.9712 %) |
| `check-captures.py --build opt_v2` (FP32) | 16 of 16 PASS, UC1 1.3-1.7 s |
| `measure-uc1.py sizes --build opt_v2 14x20 1080x1080` | refused before running, exit 1 |
| `measure-uc1.py run lockcheck --build opt_v2` with `build/uc1/trials/.measure-uc1.lock` present | refused, exit 1, no trial folder |
| `measure-uc1.py sizes --build opt_v2 --pool-gb 1 1080x1080` (FP32) | pool line recorded, UC1 killed at 900 s, exit 1 |
| `measure-uc1.py sizes --build opt_v2 1301x1080 1500x1500 1620x1620 2160x2160 2300x2300`, SLIAFlow module open (FP32) | first three run (SVM identical to the tiled baseline); 2160 x 2160 `[POOL] FATAL: out of pool memory (need 1735609152, bump=3471206776, cap=4294967296)`, killed at 900 s, exit 1 |
| `run-slicer-tests.ps1 -Test uc1,Uc1,eceived,apture,doneStatus` after the fixes | 67 tests, OK (skipped=2), exit 0 |
| `run-slicer-tests.ps1` (full, headless, source) after the fixes | 174 tests, OK (skipped=19), exit 0 |
| `run-slicer-tests.ps1 -Headful` (full, source) after the fixes | 174 tests, OK (skipped=1), exit 0 |
| `build-sliaflow.ps1` after the fixes | exit 0, "The build tree matches the working tree." |
| `run-slicer-tests.ps1 -Target Build -Headful` after the fixes | first run: 1 failure, `test_appLiveViewFromTheStandInReachesTheLivePane` ("No LiveView frame from the stand-in reached the live pane"); that test alone then passed, and a second full run gave 174 tests, OK (skipped=1), exit 0 |
| `run-python-quality.ps1` after the fixes | passed, exit 0 |
| `build-uc1.ps1 -Candidate opt_v2 -CandidateSource <scratch copy>` x 3 | each refused, exit 1 |
| `check-uc1.py --build current` | PASS |
| `check-uc1.py --build opt_v2` | PASS |
| `check-uc1.py --build opt_v2 --pool-gb 64` / `--pool-gb 1` | FAIL as intended (pool marker), exit 1 |
| `check-captures.py --build opt_v2` | 16 of 16 PASS |
| `measure-uc1.py run wb-20261210 --build current` / `run optv2-fp64 --build opt_v2 --baseline wb-20261210` / `run optv2-fp32 ... --binary <variant>` / `run baseline --build current` | median process time 2.91 / 2.15 / 1.72 / 2.98 s |
| `measure-uc1.py sizes --build opt_v2 1080x1080 ... 2160x2160` | 1080, 1301 x 1080, 1400, 1500 run (SVM identical to the tiled baseline); 1620 x 1620 fails, `[POOL] FATAL: out of pool memory (need 1952559552, bump=2949825976, cap=4294967296)`, UC1 exit 0 |
| `run-slicer-tests.ps1 -Test uc1,Uc1,eceived,apture` | 65 tests, OK (skipped=2), exit 0 |
| `run-slicer-tests.ps1` (full, headless, source) | 172 tests, OK (skipped=19), exit 0 |
| `run-slicer-tests.ps1 -Headful` (full, source) | 172 tests, OK (skipped=1: `test_headlessPresentationFallback`, headless only), exit 0 |
| `build-sliaflow.ps1` | exit 0, "The build tree matches the working tree." |
| `run-slicer-tests.ps1 -Target Build -Headful` | 172 tests, OK (skipped=1), exit 0 |
| `run-python-quality.ps1` | passed, exit 0 |

New tests seen failing against the code before the change:

- `test_uc1BuildSelection`: `AttributeError: ... has no attribute 'selectedUc1BuildName'`.
- `test_uc1CandidateEnvironmentHasPoolSize`: `AttributeError: ... has no attribute 'UC1_POOL_ENVIRONMENT_VARIABLE'`.
- `test_uc1PoolFatalWithExitZeroAndOutputs`: `TypeError: Uc1Build.forRepository() takes 2 positional arguments but 3 were given`.
- `test_uc1PoolFatalFailsRun`: the marker on the working build was reported as a success.
- `test_uc1PoolSizeHasOneSource`: "check-uc1.py does not import UC1_POOL_GB from SLIAFlowUc1Run", and the same for the other two scripts.
- `test_uc1CandidateRefusesNarrowCubeFromDisk` / `..._FromApp`: 14 x 20 accepted ("True is not false : Running UC1 on recorded cube S-N-002-04..."), and 15 x 20 ran `build/uc1/UC1/`'s binary instead of the candidate's.
- `test_doneStatusNamesUc1Build` (review fixes): with the build suffix removed from the Done status, both subtests failed ("'UC1 build: current.' not found in "Done: UC1 results for recorded cube S-N-002-04 are shown...""); the widget was then restored from a copy (same SHA-256).
- `test_uc1PoolFatalThenTimeoutNamesThePool` (review fixes): "'[POOL] FATAL' not found in 'UC1 timed out after 0.05 s on cube S-N-002-04 and was stopped.'"

### Deviations from the plan, faults found, and checks not run

- **No `measure-uc1.py compare` subcommand** (plan step 5). `run --build
  opt_v2 --baseline <trial>` already runs five times on the same mapped cube.
  `run` now also stores an old-class-by-new-class table per pair of runs, and
  `report` prints it. That covers requirement 6 without a second way to run
  trials.
- **`check-uc1.py` working-folder fault**, found and fixed. `runUc1`'s default
  `cwd` was bound when the function was defined, so the first candidate check
  ran opt_v2 inside `build/uc1/UC1/gpu_single_bsq/source/` and wrote to its
  gitignored `output/`. It is now resolved at each call. Recorded in
  `uc1_changes.md`.
- **`measure-uc1.py sizes` without a `baseline` trial** marked every size as
  failed: the first candidate ladder stopped at 1080 x 1080 for that reason.
  `sizes` now refuses to start, naming the command that makes the trial. Not
  covered by an automated test; it is a script guard.
- `test_uc1KmeansCaption` was **not** seen failing before the change: it is
  headful only, and the fail-first runs were headless.
- `check-uc1.py`'s cluster-count and 15-pixel crop checks were not run against
  a build without patch 0004. Without 0004, `kmeans.bmp` is not written, so
  the mapped-cube check would already fail on the missing file.
- compute-sanitizer was not run on a 14 x N cube. The out-of-bounds read is
  taken from the KNN source (`startY = max(0, min(nrows - 15, ...))`), not
  observed.
- opt_v2's per-step timers do not wait for the GPU, so the FP32 variant's SVM
  step reads 0.4 ms. Only process time and `Time simulation` are compared
  (`uc1_performance.md`).
- Today's working-build times (2.91 s) are slower than SLIA-034's (1.99 s) on
  the same binary, probably because of the machine's state (1.5-2.4 GB of RAM
  free). Only rows from the same day are compared.
- `docs/` is gitignored until SLIA-043, so the four documents changed here are
  not visible to Git.
- **Review fixes, 2026-12-10.** The patch 0002 copy check was not seen
  failing: a failed host-to-device copy could not be provoked on this
  machine. Its effect is limited to the added `if`, and the build and every
  check passed after it.
- **The staged candidate is now FP32** (owner's choice for the next round).
  `check-uc1.py` holds the candidate's `pca.bmp` to the FP32 hash recorded
  from five of five runs of trial `optv2-fp32` (2026-12-10), plus the PCA
  oracle. The other three hashes are the working build's. The working build's
  hashes are unchanged.
- **New finding: FP32 does not exit after its pool runs out.** Seen twice
  (1 GiB pool on 1080 x 1080; 4 GiB pool on 2160 x 2160): `[POOL] FATAL`, then
  a busy CPU core until the 900 s kill. In Capture the 60 s timeout ends it,
  and the message now gives the pool line. Not changed: SLIAFlow does not stop
  UC1 as soon as the line appears, so LiveView stays frozen for the 60 s.
  Stopping it early would change the generic process runner and was left as
  a follow-up.
- `measure-uc1.py sizes` result files of a candidate now carry the build's
  name (`sizes-opt_v2-...json`) and the binary's SHA-256, so a ladder on one
  build no longer replaces another's results.
- The first headful run on the built application had one failure in a
  LiveView stand-in test unrelated to these changes (see the table). It
  passed alone and in the next full run. Recorded as intermittent, not
  investigated.

### Adoption decision and remaining evidence

Keep `current` as the default. FP32 is now the staged candidate (owner's
choice, 2026-12-10). It passed all 16 captures, `check-uc1.py`, and runs up to
1620 x 1620 with the SLIAFlow module open and a 4 GiB pool; it fails between
1620 x 1620 and 2160 x 2160, and then does not exit. SLIA-034 processed cubes
up to 2300 x 2300 on the working build on this laptop.

The owner accepted the differences for continued technical evaluation, not
for adoption (AC4), and chose FP32 for the next round (AC9). Approval to
adopt, and the observations for manual steps 1-3 (AC7), are pending. The
review findings below have been addressed, and the checks above were rerun
on the staged FP32 build.

## Review findings

- The float32 upload in patch 0002 discards the CUDA copy status. A failed
  upload can reach classification. Check that status at the boundary before
  accepting outputs from the candidate.
  - **Addressed 2026-12-10:** 0002 checks the status of `timed_h2d` and
    returns failure with the CUDA error, so UC1 exits with failure. Not seen
    failing (see Deviations).
- `measure-uc1.py` uses separate build locks with shared trial paths. It can
  replace another invocation's files. `sizes` also launches candidates below
  the 15-pixel minimum and exits 0 on a recorded failure. The latter two
  behaviors were confirmed with mocked runs.
  - **Addressed 2026-12-10:** every invocation first holds
    `build/uc1/trials/.measure-uc1.lock`, then the build's lock, before it
    writes any trial path. `sizes --build opt_v2` refuses a side under 15
    before running. `sizes` exits 1 when a size failed, after writing its
    results. Each was checked directly (Commands and results).
- The success log names `opt_v2`, while the status shown after Capture only
  names the cube and snapshot. Manual step 1 expects the build to be visible.
  - **Addressed 2026-12-10:** the Done status ends with `UC1 build: <name>.`
    for either build (`test_doneStatusNamesUc1Build`, seen failing first).
- Patch 0004 writes padded rows and omits the padding from the `bfSize`
  field. The staged 15 x 20 file declares 954 bytes and occupies 1014.
  - **Addressed 2026-12-10:** 0004 counts the padded row. `check-uc1.py`
    checks `kmeans.bmp`'s declared size in both crops; it failed on the old
    build and passes on the new one.

## Human approval
