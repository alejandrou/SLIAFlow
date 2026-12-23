---
id: SLIA-049
title: UC1 as a separate process, with its five images received and shown in Slicer
status: completed
branch: feature/SLIA-049-uc1-separate-process
priority: high
depends_on: SLIA-048, SLIA-042
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0003, ADR-0004, ADR-0006, ADR-0008]
---

# SLIA-049 - UC1 as a separate process, with its five images received and shown in Slicer

## Goal

A cube sent by the app's stand-in reaches a UC1 process outside Slicer, which
classifies it on the GPU and sends back its five images. Slicer shows them in
Tumour Delineation. With this card, the whole stream runs as in the project.

## Context

*Created on 2026-12-17* at the project owner's request; fourth of the eight
cards listed in `SLIA-046`. *Specified on 2026-12-23* under `Start the next
task`, after `SLIA-048` was merged (`4591044`). It was the only high-priority
backlog card with its dependencies done; `SLIA-050`, `SLIA-051` and `SLIA-052`
wait for it.

- It repeats for UC1 what `SLIA-048` built for UC2: the process, the status
  messages, the reception and the capture ID rule. What is new is below.
- UC1 writes five images that count as one result: `pca.bmp`, `svm.bmp`,
  `knn.bmp`, `kmeans.bmp` and `imageRGB.bmp`. `ADR-0003` decision 5 accepts them
  together or not at all; contract section 6 sends them in that order as
  `UC1Result` on port 18954, with `UC1Status` before them.
- UC1 needs its own input: the 109 bands mapped onto the model's 93 and written
  under the staged build (`SLIAFlowUc1Input.writeUc1Input`, `ADR-0004`
  decision 4), under the build lock. `SLIAFlowUc1Run.py` holds the checks of the
  build, model, paths, size and outputs. It needs Qt only to start the program
  (`OwnedProcess`).
- `SLIA-048` made the UC2 process's code and `Uc2Run` safe to stop at any
  moment: one thread starts and cancels a run, the run's end and a cancel hand
  over under one lock, a lock that cannot be confirmed free is kept
  (`lockKept`), and the build lock records its owner and the program so that
  `--reclaim-build-lock` can delete one a kill left behind. `Uc1Run` has none
  of that today. Requirement 1 says that it gets it by sharing that code, not by
  a copy.
- The UC2 process's own code (`uc2.py`: work-root lock, queue of one running and
  one waiting, statuses, replay to a late Slicer, stop, command line) is what
  the UC1 process needs as well, around a different run.
- It takes 2.0 to 2.8 s per capture in the recorded check of the 16 captures
  (`docs/development/capture_compatibility.md`).
- **UC1 exits normally after running out of GPU memory, with images that mean
  nothing** (`docs/development/uc1_performance.md`). `SLIA-042` fixed it: a
  `Cuda Error` line fails the run, and a cube over the measured size of the
  build is refused before it starts. Both apply to this process unchanged.
- UC1's K-means puts a few border pixels in another cluster on each run: 0.004
  to 0.010 % of pixels in `kmeans.bmp` and 0.0004 to 0.002 % in `imageRGB.bmp`,
  measured on one capture. Two correct runs are therefore not identical in those
  two images. Whether this process adds a difference has to be checked on one and
  the same run, not between two.
- `scripts/development/check-uc1.py` records the SHA-256 of `pca.bmp`,
  `svm.bmp` and `knn.bmp` on `S-N-002-04` (`RECORDED_SHA256`, the same in five
  of five runs).
- `SLIA-044` (another UC1 build) is still in the backlog, so the build in use is
  `5bbcb0d0c09a48ab`, staged in `build/uc1/UC1`.
- With in-Slicer runs, the result of the previous capture stays on Tumour
  Delineation, under the line "PREVIOUS RESULT - not from the current capture",
  until the new one is shown. The separate path keeps that behaviour.

## Requirements

### 1. The UC1 process

- `tools/processing/stratum_processing/uc1.py`, run as
  `python -m stratum_processing.uc1` from `tools/processing`: a client of the
  distributor's UC1 port (18952), read with SLIAFlow's `HsCubeReader`, and the
  server of port 18954, as the contract says. Hosts, ports, the UC1 build and
  the work root are settings; it listens on 127.0.0.1. Every line it prints
  starts with `[uc1]`.
- What the UC1 and UC2 processes have in common moves from `uc2.py` into one
  shared module (`worker.py`), used by both: the work-root lock, the queue
  (one running, one waiting, the newest offer wins, a work ID already taken is
  not run again), statuses, the replay to a late Slicer, the stop, and the
  command line. UC2's behaviour and its tests do not change, except for the
  provenance check on its map that the owner added on 2026-12-23 (see "UC2 map
  provenance").
- For each cube: write it to `build/uc1-process/received-from-app/`
  (`SLIAFlowWorkCube`, never in `input/`); describe UC1's input from it
  (`describeUc1Input`, as SLIAFlow does for a received cube); run UC1 with
  SLIAFlow's own `Uc1Run`, which writes the mapped cube under the build lock
  and checks the five images; send them; delete the working cube. The mapped
  cube under `build/uc1/UC1/input/received-from-app/` stays until the next run,
  as it does after an in-Slicer run.
- `Uc1Run` gets what `Uc2Run` got in `SLIA-048`, by moving it into code both
  share in `SLIAFlowUc1Run.py`, not by copying it:
  - the process type as a parameter (Qt's `OwnedProcess` in Slicer,
    `PopenProcess` in the process);
  - the hand-off between the run's end and a cancel, `lockKept`, and the wait
    for an end in hand;
  - a build lock that records its owner and UC1's program, and
    `reclaimLock` (`--reclaim-build-lock`, `--lock-owner`);
  - each image read once, its SHA-256 taken from the bytes that are decoded.
- A cube UC1 cannot take (raw uint16, unknown wavelengths, off the LCTF grid,
  larger than the measured size) is refused with today's reason, as status
  `failed` with its capture and work IDs and no run ID. The process goes on to
  the next cube.
- The five images are sent only after all five have passed `collectOutputs`,
  as one `finished` status followed by five `UC1Result` IMAGEs in the
  contract's order, each with the capture ID, the work ID, the run ID, its file
  name, its number and the count 5. The process prints each image's SHA-256.
- A `Cuda Error` line, a timeout, a crash, a nonzero exit or a missing image
  gives `failed` with UC1's reason, never images.
- The run is killed on timeout and when the process stops, and the build lock is
  released; if UC1's program cannot be confirmed to have ended, the lock stays
  and the process says so.

### 2. Reception in Slicer

- The Connections panel gains a UC1 row, port 18954 by default on the panel's
  host, only while separate processes are chosen; a **UC1 port** setting beside
  the UC2 port.
- The UC1 link is read by the module's own `ResultLinkReader`, in order. A
  result is whole only with its `finished` status and the five images of that
  run, in order, with the expected file at each number. If the connection is
  cut, or another status comes, before the fifth image, those received are
  discarded. Images of two runs are never joined, even of the same capture.
- The result is checked against the cube on HS Cube (its capture ID, its size,
  RGB uint8) before it replaces anything, and goes into the module's five output
  volumes, as today, with its run and work IDs.
- **What is shown.** A result whose capture ID is the cube's on HS Cube is shown
  as current. When a new cube arrives, the result shown stays, marked as
  previous ("PREVIOUS RESULT - not from the current capture"), until a whole,
  checked result of that cube arrives. One of an earlier cube never replaces
  the current one; one that arrives before its cube waits for it (the latest
  only). A failure for the current cube leaves the result shown, marked as
  previous, and says UC1's reason.
- The panel's image selector, provenance line and status text work as today.
  The Status panel says what UC1 is doing (running, skipped, failed with its
  reason), and when its link is lost or missing.
- `SLIA-048`'s text "UC1 does not run as a separate process yet" goes away.

### 3. UC1 and UC2 independent of each other

- Separate processes, ports, readers, matchers and panels: either one can be
  stopped, fail or be missing without affecting the other.

### 4. One command

- `run-separated-session.ps1` starts the UC1 process after the distributor, as
  it does UC2's, with `-NoUc1`, `-Uc1Command` and `-Uc1StopSec` like UC2's, and
  reclaims a lock left by a UC1 process it had to kill.

### 5. Measurements

- On `S-N-002-04`: the time from the last band sent by the stand-in to the
  five images received on 18954 (scripted), and to the result on screen in
  the built application (manual), against the in-Slicer run on the same cube.
  Peak memory of each process of the session, and of Slicer.

## Out of scope

- Any change to UC1, its patches or its model.
- Sending probabilities or class numbers: UC1 does not export them.
- Drawing the result over the cube (`ADR-0007`, proposed).
- Running UC1 on another computer (`SLIA-053`); a host per link.
- Removing the in-Slicer runs (`SLIA-050`), calibration (`SLIA-051`), the
  failure and long-session cases of `SLIA-052` beyond the criteria below.
- Declared wavelengths in the in-Slicer run on a received cube.

## Files allowed

- `tools/processing/stratum_processing/uc1.py` (new), `worker.py` (new),
  `uc2.py`, `child_process.py`, `protocol.py`, `shared.py`, `__init__.py`
- `tools/processing/tests/test_uc1.py` (new), `fake_uc1.py` (new),
  `test_uc2.py`, `fake_uc2.py`, `support.py`
- `tools/processing/check_uc1_process.py` (new), `README.md`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowUc1Run.py` (the shared run
  end and build lock, the process type), `SLIAFlowUc2Run.py` (uses them),
  `SLIAFlowResults.py` (UC1's devices, port and bundle check),
  `SLIAFlowConnections.py`, `SLIAFlowLogic.py`, `SLIAFlowParameterNode.py`,
  `SLIAFlowWidget.py`, `SLIAFlowTest.py`
- `extensions/SLIAFlow/SLIAFlow/Resources/UI/SLIAFlow.ui`
- `extensions/SLIAFlow/README.md`
- `scripts/development/run-separated-session.ps1`
- `docs/architecture/SLIAFLOW_UC1_IMAGE_CONTRACT.md`
- `docs/development/openigtlink_setup.md`, `uc1_local_build.md`
- `tasks/active/SLIA-049-uc1-separate-process.md`

No new module file in SLIAFlowLib, so `CMakeLists.txt` does not change.

## Relevant skills and references

- Slicer skill: vector volume nodes from arrays, node attributes.
- `SLIA-048` (the UC2 process and its two reviews), `SLIA-047` (distributor),
  `SLIA-042` (GPU failures), `SLIA-033` (float32 input), `SLIA-027` (in-Slicer
  UC1), the processing contract, `docs/development/uc1_changes.md`.

## Implementation plan

1. Tests first (below), each seen failing on today's code.
2. `SLIAFlowUc1Run`: the Windows process helpers, the lock record and
   `reclaimLock` move here from `SLIAFlowUc2Run` (re-exported there); a shared
   base `BuildRun` holds the hand-off, cancel, `lockKept` and lock release;
   `Uc1Build` records its lock's owner and program; `Uc1Run(processType=...)`;
   `collectOutputs` reads each image once and returns its SHA-256.
   `Uc2Run` is built on `BuildRun`.
3. `SLIAFlowResults`: `UC1_PORT`, `UC1_STATUS_DEVICE`, `UC1_RESULT_DEVICE`,
   `UC1_OUTPUT_FILES`, `uc1BundleRefusal`.
4. `SLIAFlowConnections`: worker channels (UC1, UC2) with one reader each;
   `uc1Connected`, `uc1Row`, `takeUc1Events`.
5. Logic: `acceptReceivedUc1Result`, `receivedUc1ResultRefusal`, sharing
   `acceptOutputs`' replacement; parameter node `uc1Port`; UI **UC1 port**;
   widget: a UC1 matcher, `_followUc1`, `_applyUc1Outcome`, the status texts.
6. `tools/processing`: `worker.py` from `uc2.py`; `uc1.py`; `fake_uc1.py`;
   `test_uc1.py`; `check_uc1_process.py`.
7. The session script, the documentation.

## Acceptance criteria

1. On `S-N-002-04`, with the staged build:
   - the mapped input cube (`raw.dat`) this process writes for UC1 is equal,
     byte for byte, to the one the in-Slicer run writes;
   - the pixels of the five images received equal those decoded from the five
     files that same run wrote, with no tolerance, `kmeans` and `imageRGB`
     included;
   - `pca`, `svm` and `knn` equal those of the direct runs and the recorded
     SHA-256 of `check-uc1.py`;
   - `kmeans` and `imageRGB` are within the limit fixed by `SLIA-050`'s method,
     here: five direct runs, the largest share of differing pixels among their
     ten pairs, times two, and never less than 0.010 % (`kmeans`) and 0.002 %
     (`imageRGB`). A sixth direct run must pass against each of the five, or the
     method is wrong. The separate run is compared with each of the five.
2. One cube sent, or one press of Capture, gives one UC1 run, and one result of
   five images with one capture ID and one run ID. Slicer reconnecting causes no
   new run.
3. A result with a missing or wrong image changes nothing on screen, and the
   panel says why.
4. Three cubes sent during one run: the run finishes, the third is next, and the
   second is reported as skipped.
5. A GPU failure reaches the panel as a failure, never as images.
6. With UC1 stopped, UC2's map still appears, and the other way round.
7. Stopping the session during a run leaves no UC1 process and no lock; a run
   over its timeout is killed and the lock released; nothing is written in
   `input/`.
8. A connection cut after the third image changes nothing on screen; after it
   comes back, the five images of that run appear. UC1 restarted in the middle of
   a result gives a new run, and none of its images is joined to the old ones.
9. A new cube keeps the result shown, marked as previous, until that cube's
   own result arrives; with in-Slicer runs chosen, everything works as before.

## Test plan

The process tests are in `tools/processing/tests/test_uc1.py`, run by the fast
checks, as `test_uc2.py`: the UC1 process in the test process with the real
distributor or a direct cube link, and a fake UC1 program (`fake_uc1.py`, run
with the `.venv` Python in place of `stratum.opt.intermediate.exe`, in a
temporary staged build with an identity of the measured build) that writes five
BMPs a test can predict; cubes are small placeholder arrays on the LCTF grid that
stand for no imagery. Slicer's side is in `SLIAFlowTest`, with raw test senders
on 127.0.0.1.

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `check_uc1_process.py` (direct runs, stand-in on `S-N-002-04`, distributor, UC1 process with the real build: input hash, received pixels against that run's files, the hashes, the limit); manual step 4 (in-Slicer input and hashes) | scripted, manual |
| 2 | `test_uc1.test_oneCubeGivesOneRunAndFiveImages`, `test_uc1.test_slicerReconnectingReplaysWithoutRunning`, `test_uc1.test_requestWorkIdGivesANewRun`, `SLIAFlowTest.test_uc1ResultIsShownWithItsCube`; manual step 5 | automated, manual |
| 3 | `SLIAFlowTest.test_uc1ResultWithAWrongImageChangesNothing`, `SLIAFlowTest.test_uc1BundleIsCheckedWhole` | automated |
| 4 | `test_uc1.test_threeCubesDuringARun` | automated |
| 5 | `test_uc1.test_cudaErrorIsAFailureWithoutImages`, `SLIAFlowTest.test_uc1FailureReasonIsOnThePanel` | automated |
| 6 | `SLIAFlowTest.test_uc1AndUc2AreIndependent`; manual step 7 | automated, manual |
| 7 | `test_uc1.test_stopKillsTheRunAndReleasesTheLock`, `test_uc1.test_timeoutKillsTheRunAndReleasesTheLock`, `test_uc1.test_workCubeIsDeletedAndNothingIsWrittenInInput`, `test_uc1.SessionStopTest`, `test_uc1.BuildLockRecoveryTest`; manual step 10 | automated, manual |
| 8 | `SLIAFlowTest.test_uc1CutAfterThirdImageThenWhole`, `SLIAFlowTest.test_uc1RestartMidResultIsNotJoined`, `test_uc1.test_lateSlicerGetsTheWholeLastResult` | automated |
| 9 | `SLIAFlowTest.test_uc1NewCubeMarksTheResultPrevious`, the existing SLIAFlow tests and `test_uc2.py` with no assertion changed (see Completion evidence for the helper and mock-target lines that moved); manual step 11 | automated, manual |

Also: `SLIAFlowTest.test_uc1RunSharesTheRunEnd` (`Uc1Run` keeps the lock when
the program does not end, and waits for an end in hand), and
`test_uc1.MapHashTest`-style `test_uc1.test_hashesAreOfTheBytesDecoded`.

How each is seen failing first: the new tests are run once against today's code,
where the modules, functions and settings they use do not exist (ImportError or
AttributeError), and the message is recorded below. `test_uc2.py` must pass
unchanged after `worker.py` takes its common code.

Not automated: legibility on screen, the times on screen, and the real UC1 build
inside Slicer (manual steps).

## Manual verification

On the built application, after `build-sliaflow.ps1` and
`run-slicer-tests.ps1 -Target Build -Headful`. In PowerShell at the repository
root.

| # | Action | Expected observation | Result |
| --- | --- | --- | --- |
| 1 | `.\scripts\development\run-separated-session.ps1 -StandInArguments --cube-count,1` | Lines start with `[stand-in]`, `[distributor]`, `[uc1]` or `[uc2]`; UC1 says it is connected to 127.0.0.1:18952 and serves 18954 | |
| 2 | Start `build\SLIAFlow\SlicerWithSLIAFlow.exe`, open SLIAFlow. Under Connections set Processing to Separate processes, HS Cube port 18951, UC1 port 18954, UC2 port 18956; Connect | Rows HS Cube, UC1 and UC2 go to Connected | |
| 3 | Wait for the cube | HS Cube shows it; without any press, Tumour Delineation shows `svm.bmp` (or the image chosen) and Enhanced Vascularization the map. The Status panel names the cube received and says the result is not validated. `[uc1]` printed one run, `finished`, and five SHA-256 | |
| 4 | Python console: for each of the five output nodes, compare `slicer.util.arrayFromVolume(n)[0]` with the BMP in `build\uc1\UC1\gpu_single_bsq\source\output\received-from-app` decoded by `SLIAFlowBmpReader.readUc1Bmp`; print the capture and run IDs. Then Disconnect, set Processing to Inside Slicer, Recorded capture `S-N-002-04`, Capture; compare `Get-FileHash` of `build\uc1\UC1\input\S-N-002-04\raw.dat` with the hash `check_uc1_process.py` printed for the separate run, and of `pca.bmp`, `svm.bmp`, `knn.bmp` in `output\S-N-002-04` with `check-uc1.py`'s recorded ones | Five `True`, one capture ID (the distributor's), one run ID (`[uc1]`'s). Equal hashes | |
| 5 | Back to Separate processes as in step 2; press Capture | LiveView goes on; `[uc1]` and `[uc2]` each print one new run on the same capture ID; the five images are shown again with a new run ID | |
| 6 | Choose each of the five images in the selector | Each shows; the provenance line names it, the cube received and the capture ID | |
| 7 | Ctrl+C the session; run it with `-NoUc1 -StandInArguments --cube-count,1`; wait for the map; then in a second window `cd tools\processing` and `..\..\.venv\Scripts\python.exe -m stratum_processing.uc1` | Without UC1: the UC1 row says UC1 is not running, the Status panel says so, and the UC2 map appears. After UC1 starts, it runs the replayed cube once and the five images appear | |
| 8 | Ctrl+C the session; run it with `-Cube input\S-N-002-01\S-N-002-01\LCTF_Calibrated_Cube_Single.hdr` | The old result stays under "PREVIOUS RESULT" until the new five images appear, at the new cube's size, with the new capture ID | |
| 9 | Close Slicer and start it again; set it up as in step 2; Connect | The last cube, its five images and its map appear without any press, with the same run IDs as before | |
| 10 | Ctrl+C the UC1 window during a run (press Capture first); then Ctrl+C the session; `Get-Process python,stratum.opt.intermediate -ErrorAction SilentlyContinue`, `Test-Path build\uc1\UC1\.uc1-runner.lock`, `git status --short input` | `[uc1] stopped.`; no process of the session, `False`, nothing | |
| 11 | In Slicer, Disconnect; Processing Inside Slicer, HS Cube port 18946; start the stand-in alone; Connect; Cube source Last cube from the app; Start, Capture | As before this task: LiveView freezes, UC1 and UC2 run inside Slicer, both panels show their results; there are no UC1 or UC2 rows | |
| 12 | Note the times: the stand-in's last band, and SLIAFlow's log line saying UC1's result is shown (step 3); the in-Slicer run's time (step 4); Task Manager's peak working set of Slicer and of each `python` of the session | Recorded under Completion evidence | |

## Risks

- Memory: see `SLIA-047`. The UC1 process holds up to three cubes, as UC2's,
  and also writes the working cube and the mapped cube (about 0.6 GB and
  0.4 GB at 1080 x 1301) to disk. `SLIA-052` checks the session under load.
- The GPU is shared with Slicer and the desktop, as today. The in-Slicer and the
  separate run share `build/uc1/UC1` and its lock: running both at once makes
  one refuse with the lock's reason.
- Moving the common code out of `uc2.py` and `Uc2Run` can break UC2: its tests
  must pass unchanged.
- Five images of 1080 x 1301 RGB are 21 MB on 18954 per result; replay to a late
  Slicer sends them again.

## Documentation impact

The module README, `tools/processing/README.md`, the UC1 image contract,
`openigtlink_setup.md` and `uc1_local_build.md`.

## Completion evidence

Implementation and automated tests, 2026-12-23, on
`feature/SLIA-049-uc1-separate-process`. Manual verification, review and
approval have not been done.

### What was built

- `tools/processing/stratum_processing/worker.py` (new) holds what the UC1 and
  UC2 processes share; `uc2.py` is now a subclass of it, and `uc1.py` (new) is
  the UC1 process. `SLIAFlowUc1Run` gained `LockedBuild`, `BuildRun` and the
  generic `reclaimLock`, which `SLIAFlowUc2Run` now uses instead of its own
  copies; `collectOutputs` records the SHA-256 of the bytes each image was
  decoded from.
- Slicer: a UC1 row and a **UC1 port** setting (18954); one reader per process
  port in `SLIAFlowConnections` (`workerRow`, `workerConnected`,
  `takeWorkerEvents(channel)`, with `uc1Row`/`uc2Row` and
  `uc1Connected`/`uc2Connected` kept); `uc1BundleRefusal`;
  `SLIAFlowLogic.acceptReceivedUc1Result` and `receivedUc1ResultRefusal`,
  sharing `_replaceOutputs` with `acceptOutputs`; a UC1 `OutcomeMatcher` in the
  widget with the status lines. The "UC1 does not run as a separate process
  yet" texts are gone.
- `run-separated-session.ps1`: `-NoUc1`, `-Uc1Command`, `-Uc1StopSec`; UC1 is
  started after the distributor, before UC2; a lock left by either killed
  process is reclaimed with that process's own command.
- `tools/processing/check_uc1_process.py` (new) and the five documents in
  Documentation impact.

Differences from the plan, for review:

- The implementation plan names `takeUc1Events`; the event store is one
  method per channel, `takeWorkerEvents(CHANNEL_UC1)`, and `takeUc2Events` was
  replaced by `takeWorkerEvents(CHANNEL_UC2)`.
- "`test_uc2.py` unchanged" and "the existing SLIAFlow tests unchanged" do not
  hold to the letter. No assertion changed, but these lines did:
  `test_uc2.py` imports `worker` and patches `worker.STOP_WAIT_SEC` (it was
  `uc2.STOP_WAIT_SEC`; the constant moved), and its `SessionStopTest` passes
  `-NoUc1`, as the session now starts UC1 too; `fake_uc2.py` patches
  `worker._watchStdin` (it was `uc2._watchStdin`). In `SLIAFlowTest`,
  `_separatedSettings` restores `uc1Port` too and sets it to 0 unless given, so
  `SLIA-048`'s tests keep their UC2-only connections, and `_deliverUc2Events`
  uses the renamed event store.
- Disconnect keeps UC1's result, marked previous, as a new cube does
  (requirement 2) and as an in-Slicer run's result stays; closing the scene, Reload and leaving the module remove it,
  as before. On the next Connect the replayed result is shown again.

### Seen failing on the code before the change

- `tools\processing`: `python -m unittest tests.test_uc1` in a `git archive
  HEAD` copy (`tools/processing`, `tools/simulators`, `SLIAFlowLib`,
  `AGENTS.md`) in the scratchpad: "ImportError: cannot import name 'uc1' from
  'stratum_processing'", FAILED (errors=1), exit 1.
- The nine new `SLIAFlowTest` tests on `HEAD`'s module, run as for `SLIA-048`
  (`git archive HEAD extensions/SLIAFlow/SLIAFlow` in the scratchpad, the new
  `SLIAFlowTest.py` copied in, an empty `AGENTS.md`, and a scratchpad copy of
  `run-slicer-tests.ps1` pointed there; the repository's script unchanged):
  `Ran 9 tests`, `FAILED (errors=9)`, exit 1. Seven with "'SLIAFlowParameterNode'
  object has no attribute 'uc1Port'", `test_uc1BundleIsCheckedWhole` with
  "module 'SLIAFlowLib.SLIAFlowResults' has no attribute 'uc1BundleRefusal'",
  `test_uc1RunSharesTheRunEnd` with "module 'SLIAFlowLib.SLIAFlowUc1Run' has no
  attribute 'BuildRun'".
- First run of the new tests on the new code: `test_uc1.HashTest` failed on
  its own logic (it replaced every file during the first decode, so later
  files were rightly read as the new ones). It was rewritten to compare each
  hash with the bytes passed to the decoder, then passed. The first Slicer run
  of the UC1 and UC2 tests failed because `_followUc2` still called the
  removed `takeUc2Events`; after that fix all 36 matching tests passed.

### Green runs, before the review of the same day (see Review findings)

| Command | Result | Exit |
| --- | --- | --- |
| `.\scripts\development\run-fast-checks.ps1` | Ruff OK (SLIAFlow 17, scripts 6, simulators 11, processing 21 files); simulator tests 77 OK; processing tests 86 OK (`test_uc1` and `test_uc2` among them) | 0 |
| `.\scripts\development\run-slicer-tests.ps1` | 202 tests, OK (skipped=18, the headful-only tests) | 0 |
| `.\scripts\development\run-slicer-tests.ps1 -Headful` | 202 tests, OK (skipped=1, the no-main-window fallback); the nine `SLIA-049` tests ran and passed | 0 |
| `.\scripts\development\build-sliaflow.ps1` | built; "The build tree matches the working tree." | 0 |
| `.\scripts\development\run-slicer-tests.ps1 -Target Build -Headful` | 202 tests, OK (skipped=1) | 0 |
| `git diff --check` | no output | 0 |

The two Source Slicer runs were made before the touched files were converted
back to CRLF, which changed no content; the fast checks, the build and the
Build run were made after it.

### Criterion 1: `check_uc1_process.py` on the real build

`..\..\.venv\Scripts\python.exe check_uc1_process.py` in `tools\processing`,
build `5bbcb0d0c09a48ab` on the RTX 5050, capture `S-N-002-04`, 2026-12-23;
`passed.`, exit 0, twice. Figures of the second run:

- Six direct runs (`Uc1Run` with `PopenProcess`): 2.70, 2.92, 3.25, 3.26, 3.30
  and 3.02 s. `pca.bmp`, `svm.bmp`, `knn.bmp` had the recorded SHA-256 in all
  six. One `raw.dat` in all six: SHA-256
  `AAF30F8E579F8ABACA9FF829E3D78FD8A4EE06F1F0745FCEF0492BB1F910003E`.
- Limit: `kmeans.bmp` largest share among the ten pairs 0.009088 %, limit
  0.018176 %, sixth run against the five at most 0.008745 %; `imageRGB.bmp`
  0.001886 %, limit 0.003772 %, sixth run at most 0.001543 %. The method held.
- Separated run (stand-in, distributor, UC1 process, `ResultLinkReader`): one
  run, on the distributor's capture ID; its `raw.dat` has the hash above; the
  five images received, 1080 x 1080, equal that run's files pixel for pixel,
  with the hashes it printed; `pca`, `svm`, `knn` as recorded; `kmeans.bmp`
  0.009431 % and `imageRGB.bmp` 0.002143 % at most against the five, within
  the limit. UC1's run in the process: 4.25 s.
- From the stand-in's `sent 109 of 109 bands` line to the five images
  received: 14.92 s (18.48 s in the first run). Most of it comes before UC1
  starts. In the first run the distributor took 9.84 s to send the 485 MB
  float32 cube to UC1. Then the process writes the work cube and the mapped
  cube. Finding for review: the separated path shows UC1's result well after
  an in-Slicer run on the same cube would. **These times are not a session's**:
  the check then ran the distributor, the UC1 process and the reader in one
  Python process. See Review findings for the times with separate ones.
- Peak working set of the check's Python process, which holds the
  distributor, the UC1 process and the reader: 1548 MiB.

### Not done

- Manual verification, steps 1 to 12, on the built application, including the
  in-Slicer comparison of step 4 and the on-screen times and Task Manager peaks
  of step 12.

## Review findings

Review by Claude Code on 2026-12-23, at the project owner's request, in the
working tree. It is not the independent review of the lifecycle: the same
assistant made the fixes. Found and fixed, each inside Files allowed:

1. **The label of a failed rerun was wrong.** When a later run on the cube shown
   failed, the panel said "not from the current capture" of a result that is
   from it. It now says `PREVIOUS RESULT - a later run on this cube failed`.
   `test_uc1NewCubeMarksTheResultPrevious` had the wrong text; changed, and seen
   failing first.
2. **UC1 or UC2 ending by itself stopped the whole session**, against
   requirement 3. `run-separated-session.ps1` now warns and goes on; it still
   stops if the stand-in or the distributor ends. New test, seen failing first:
   `test_uc1.SessionStopTest.test_sessionGoesOnWithoutAUc1ThatDied`.
3. **The lock of a UC1 or UC2 process that died was not reclaimed.** The session
   did not know the interpreter under the `.venv` launcher, so it refused the
   lock's owner. It is now recorded once the process prints. Same test.
4. **The recorded times came from the check, not the design.**
   `check_uc1_process.py` now runs each part in its own process, and no longer
   prints "equal" when a comparison failed.
5. **`test_uc1AndUc2AreIndependent` was intermittent**: failed in one full run,
   because its "not running" server accepted and closed. It now uses a port
   nothing listens on; five repeats passed.
6. Missing tests added, which passed at once:
   `test_uc1ImagesSurviveABusyMainThread` (asked for by `ADR-0008`, Validation)
   and `test_uc1ResultStaysAsPreviousAfterDisconnect`.

Times on `S-N-002-04`, 2026-12-23, from the stand-in's last band to the five
images received, separate processes, no Slicer:

| Consumers | Sent to UC1 in | UC1's run | Five images received |
| --- | --- | --- | --- |
| UC1 only (`check_uc1_process.py`, passed twice) | 3.55, 4.45 s | 2.83, 3.12 s | 7.73, 9.53 s |
| UC1, UC2 and a cube reader in Slicer's place, three runs (script not kept) | 4.23-4.89 s | 3.16-4.64 s | 11.38, 11.97, 13.24 s |

Proposed answers to the four points raised, for the owner to confirm: the delay
is accepted here (it is the transport and two cube writes that `ADR-0008`
implies); the test lines that moved are accepted, as no assertion of an earlier
task changed; `takeWorkerEvents(channel)` stays; Disconnect keeps UC1's result.

Runs after the last code change of the review, all exit 0: Slicer tests on
Source, Source headful and Build headful, 204 tests each; `build-sliaflow.ps1`;
Ruff; `git diff --check`. The fast checks (77 simulator and 87 processing tests)
ran before finding 5's fix, which changed only `SLIAFlowTest.py`.

### Second review, 2026-12-23

Findings handed over by the project owner, each checked against the code and
fixed inside Files allowed. The fixes were made by Claude Code, so they have not
had an independent review.

1. **UC1 and UC2 on one `--work-root` could delete each other's cube** (high).
   They took locks of different names over the same `received-from-app` folder.
   The lock is now one, `.work-root.lock` (`worker.WORK_LOCK_NAME`), so the second
   is refused whichever it is. The default work roots differ, so a session with
   default options was not affected. `test_uc1.StopTest.test_uc2OnUc1sWorkRootIsRefused`.
2. **Slicer accepted five images with conflicting provenance** (high).
   `uc1BundleRefusal` now requires one origin and one simulation detail, and
   `receivedUc1ResultRefusal` compares every image with the cube on HS Cube before
   the result replaces anything. The cube's node keeps the sender's detail in
   `SLIAFlow.DeclaredSimulationDetail`.
   `SLIAFlowTest.test_uc1ResultWithoutTheCubesProvenanceChangesNothing`, and new
   cases in `test_uc1BundleIsCheckedWhole`. The UC1 test helper declared
   `simulated` for cubes that were `received`; it now declares the cube's.
3. **The shorter of `-Uc1StopSec` and `-Uc2StopSec` was ignored** (medium). Each
   worker's process tree is now killed at its own deadline.
   `test_uc1.SessionStopTest.test_sessionKillsEachWorkerAtItsOwnDeadline`.
4. **Wrong line after a failed rerun, Disconnect and Connect** (medium).
   `_resultRerunFailed` now compares the failure's capture ID with that of the
   result on screen, not with the matcher's, which Disconnect resets.
   `SLIAFlowTest.test_uc1FailedRerunReplayedAfterReconnect`, with the failure
   before and after its cube.
5. **`check_uc1_process.py` could pass without its latency** (verification gap).
   A missing `sent N of N bands` line, or only one of a partial cube, fails it.
   `test_uc1.LatencyCheckTest`.

Seen failing first on the code before the fixes: the tests of 1, 2 and 4 on their
assertions; 5 with "no attribute 'latencyFromLastBand'". The test of 3 first
stopped on a port clash of its own, since corrected; run against a scratch copy of
the session script with the old stop loop, it then failed on its assertion: UC1,
given 1 s, ended after 12.3 s, with UC2 already dead.

UC2's map was not compared with the cube's provenance either
(`receivedVascularMapRefusal`, `SLIA-048`). It was left for the owner to decide,
and is fixed under "UC2 map provenance" below.

Runs after the last code change, 2026-12-23, all exit 0:

| Check | Result |
| --- | --- |
| Processing tests, in three parallel parts (`test_uc1`, `test_uc2`, the rest) | 22 + 31 + 37 = 90, OK |
| Simulator tests; `run-python-quality.ps1` | 77, OK; passed |
| `build-sliaflow.ps1` | built, matches the working tree |
| `run-slicer-tests.ps1`; `-Headful`; `-Target Build -Headful`, at the same time | 206 tests each, OK (skipped 18, 1, 1) |
| `check_uc1_process.py` on `S-N-002-04` | `passed.`; last band to five images 12.73 s (sent to UC1 in 7.09 s, UC1's run 3.94 s), one run |

That time is longer than the 7.73 and 9.53 s above; the longer part is the
transport to UC1. The cause was not looked into.

### UC2 map provenance, 2026-12-23

The project owner asked for this fix in this card. It changes what Slicer accepts
from UC2, not the UC2 process, and was made by Claude Code, so it has not had an
independent review.

- **Before:** a map with its cube's capture ID and size was shown whatever origin
  and simulation detail it declared, and its node took the map's origin. A map
  marked `received` could be shown on a simulated cube, or the reverse.
- **Now:** `receivedVascularMapRefusal` requires the origin and simulation detail
  the cube on HS Cube was sent with. The check is one method,
  `SLIAFlowLogic._receivedProvenanceRefusal`, used for UC1's images too. The node
  takes the cube's origin. A refused map changes nothing on screen: a map already
  shown stays, marked as previous, and the line gives the reason.
- **Test:** `SLIAFlowTest.test_uc2MapWithoutTheCubesProvenanceChangesNothing`, on
  a simulated and on a received cube, for the first map and for a replacement. On
  the code before the fix it failed for both cubes at the first map, which was
  shown; the replacement cases were not reached there.
- **Fixtures:** `_uc2Outcome` declared `simulated` by default, also for `received`
  cubes. It now declares `received`, and the two tests with simulated cubes give
  their maps the cube's origin and detail. The map sent over the link in
  `test_uc1AndUc2AreIndependent` was corrected too. No existing assertion changed.
- `extensions/SLIAFlow/README.md` describes the check for the map and for UC1's
  result.

Runs after the last code change, 2026-12-23, all exit 0:

| Check | Result |
| --- | --- |
| `build-sliaflow.ps1` | built, matches the working tree |
| `run-slicer-tests.ps1`; `-Headful`; `-Target Build -Headful`, at the same time | 207 tests each, OK (skipped 18, 1, 1) |
| Processing tests, in three parallel parts | 22 + 31 + 37 = 90, OK |
| Simulator tests; `run-python-quality.ps1` | 77, OK; passed |

Not run: the real UC2 build with Slicer. The UC2 process passing on the cube's
origin and detail is covered by `test_uc2.py`, with the fake UC2; manual steps 3
to 5 cover a real session.

## Human approval

*Closed at the project owner's request on 2026-12-23: "commit this and push the
branch, move the task to done and prepare it to pr".*

Not done: manual verification steps 1 to 12 above, for which no results were
given, and an independent review of the fixes under "Second review" and "UC2 map
provenance", which Claude Code made. The real UC2 build was not run again after
the provenance fix.
