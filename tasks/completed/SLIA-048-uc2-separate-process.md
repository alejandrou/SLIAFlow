---
id: SLIA-048
title: UC2 as a separate process, with its map received and shown in Slicer
status: completed
branch: feature/SLIA-048-uc2-separate-process
priority: high
depends_on: SLIA-047
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0003, ADR-0004, ADR-0006, ADR-0008]
---

# SLIA-048 - UC2 as a separate process, with its map received and shown in Slicer

## Goal

A cube sent by the app's stand-in reaches a UC2 process outside Slicer, which
runs the enhancement and sends its map back. Slicer shows the map in Enhanced
Vascularization with no button pressed. This is the first complete path:
stand-in, distributor, algorithm, Slicer.

## Context

*Created on 2026-12-17* at the project owner's request; third of the eight cards
listed in `SLIA-046`. *Specified on 2026-12-22* under `Start the next task`,
after `SLIA-047` was merged (`d8ba9e0`).

- UC2 goes before UC1 because it is simpler: one PNG per cube, and 0.2 to 0.3 s
  per capture in the recorded check of the 16 captures
  (`docs/development/capture_compatibility.md`).
- `uc2_bvmap.exe` takes a folder and reads `LCTF_Calibrated_Cube_Single.hdr` and
  `.dat` in it, so the process has to write each received cube to disk.
- The checks around a run exist in `SLIAFlowUc2Run.py`: the fixed bands at 480,
  540 and 710 nm, a fresh output, error lines read whatever the exit code (UC2
  exits 0 after several failures), and a build lock. Nothing in that file
  imports Slicer. It starts the program through `OwnedProcess` in
  `SLIAFlowUc1Run.py`, which uses Qt's `QProcess`, and reads the PNG with
  `vtkPNGReader`. Neither exists in the repository `.venv`; OpenCV
  (`opencv-python-headless==5.0.0.93`, the module's own camera dependency) does.
- What makes a received cube runnable is in `SLIAFlowLogic`, which imports
  Slicer: the raw uint16 refusal, the 109-band LCTF wavelength fallback, and the
  ENVI writer (`writeReceivedCubeForRun`).
- `SLIAFlowLogic.acceptVascularMap` checks the map and shows it with its
  provenance. It takes the capture ID from the caller.
- OpenIGTLinkIF copies a message's metadata onto the node and never removes a
  key that a later message leaves out, and buffers by device name. The
  contract (section 2) already decided the question the backlog card left open:
  the new processing links use ordered, message-level reads, starting from the
  module's own HS Cube reader. So the UC2 link is read by the module's own
  reader, not by an OpenIGTLinkIF connector.
- The distributor's `ConsumerLink` (`tools/processing/stratum_processing/links.py`)
  serves one client, writes whole messages with a send-progress timeout and
  calls back on each connection: the UC2 process serves its result port with
  it, sending only status and results.
- The recorded SHA-256 of UC2's map of `S-N-002-04` is `RECORDED_PNG_SHA256`
  in `scripts/development/check-uc2.py` (2026-10-07).

## Requirements

### 1. The UC2 process

- `tools/processing/stratum_processing/uc2.py`, run as
  `python -m stratum_processing.uc2` from `tools/processing`: a client of the
  distributor's UC2 port (18953), read with SLIAFlow's `HsCubeReader`, and the
  server of port 18956 (`ConsumerLink`), as the contract says. Hosts, ports,
  the UC2 build and the work folder are settings; it listens on 127.0.0.1.
  Every line it prints starts with `[uc2]`.
- For each cube: write it to `build/uc2-process/received-from-app/` under the
  names UC2 reads, never in `input/`; apply today's checks; run
  `uc2_bvmap.exe`; check the map; send it with the cube's capture ID; delete
  the working cube. It prints the map's SHA-256.
- The reading, the checks and the run limits are today's code, shared and not
  copied: `Uc2Build`, `Uc2Run`, `collectOutput` and the map checks of
  `SLIAFlowUc2Run.py`; the raw refusal, the wavelength rule and the ENVI writer,
  moved from `SLIAFlowLogic` into a module without Slicer. Only the part that
  starts the program (a `subprocess` twin of `OwnedProcess`) and the PNG
  decoder (OpenCV) change.
- A cube UC2 cannot take (raw uint16, other wavelengths, other bands, declared
  wavelengths on some bands only) is refused with today's reason, as status
  `failed` with its capture and work IDs and no run ID (contract section 7).
  The process goes on to the next cube.
- Waiting, running, finished and failed are sent as status on `UC2Status`,
  with the capture ID, the work ID, and for a started run the run ID; a
  terminal status carries the run time. `finished` is followed by one
  `UC2Result` IMAGE (contract section 6). A cube displaced from the waiting
  place is reported `skipped` (section 12).
- When Slicer connects late, the last result or failure is sent again, with
  its run ID, then the current state. A work ID already running, waiting or
  finished is not run again; after a restart of the process it is, as a new run
  (sections 10 and 12).
- The run is killed on timeout and when the process stops, and the build lock
  is released.

### 2. Reception in Slicer

- The Connections panel gains a UC2 row, port 18956 by default on the panel's
  host: port, state, last message. It exists only while separate processes are
  chosen.
- The UC2 link is read by the module's own reader, in order, each message with
  its own metadata. A status or image that breaks the contract is refused with
  the reason on the row.
- A map is checked before it is shown: RGB uint8, the size of its cube, a
  capture ID, and the metadata of section 6. It goes into the module's own
  volume, as today, with its run ID.
- **Same capture.** A map whose capture ID is the distributor's capture ID of
  the cube on HS Cube is shown as current. A map or a failure that arrives
  before its cube waits for it (the latest one only). One of an earlier cube
  never replaces the current one. A failure for the current capture marks the
  map shown as previous and says why.
- When a new cube arrives, the previous map is cleared, as Capture does today.
- The Status panel says what UC2 is doing, and gives its reason when it fails or
  when the link is lost.

### 3. Both ways of running, until SLIA-050

- A setting under Connections, **Processing**, chooses where UC1 and UC2 run:
  inside Slicer, as today and by default, or in separate processes. It can be
  changed only while disconnected. With separate processes, Slicer starts
  neither program itself, and HS Cube shows the last cube received.
- With separate processes, Capture only asks the distributor, with a
  `CaptureRequest` on the HS Cube socket, to send the cube on HS Cube to UC1 and
  UC2 again. It does not freeze the live view or save a PNG. It is disabled,
  with the reason under it, when there is no cube from the distributor, no
  distributor, or a request is still unanswered. The reply is shown; a reply
  lost to a disconnection or a 5 s timeout is reported as unknown.
- Until `SLIA-049` is done, choosing separate processes leaves Tumour
  Delineation black and the panel says why.

### 4. One command

- `run-separated-session.ps1` starts the UC2 process after the distributor.
  `-NoUc2` leaves it out, so that it can be stopped and started in a window of
  its own.

## Out of scope

- UC1 (`SLIA-049`), calibration (`SLIA-051`).
- Any change to UC2 or its patches.
- StO2: there is no producer.
- Drawing the map over another image.
- A host per link: the UC2 row uses the panel's one host until `SLIA-053`.
- Declared wavelengths in the in-Slicer run on a received cube, which keeps
  today's 109-band LCTF assumption.

## Files allowed

- `tools/processing/stratum_processing/uc2.py`, `child_process.py` (new),
  `protocol.py`, `shared.py`, `__init__.py`
- `tools/processing/tests/test_uc2.py`, `fake_uc2.py` (new), `support.py`
- `tools/processing/check_uc2_process.py` (new), `README.md`,
  `requirements.txt`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowUc2Run.py` (the process
  type and the PNG decoder become parameters)
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowWorkCube.py` (new: the raw
  refusal, the wavelength rule and the ENVI writer, moved from the logic)
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowResults.py` (new: the
  result link's reader, its checks, and which outcome is shown)
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowReceivedCube.py` (the HS
  Cube reader sends a request on its socket)
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowConnections.py`,
  `SLIAFlowLogic.py`, `SLIAFlowParameterNode.py`, `SLIAFlowWidget.py`,
  `SLIAFlowTest.py`
- `extensions/SLIAFlow/SLIAFlow/CMakeLists.txt` (the two new module files)
- `extensions/SLIAFlow/SLIAFlow/Resources/UI/SLIAFlow.ui`
- `extensions/SLIAFlow/README.md`
- `scripts/development/run-separated-session.ps1`
- `docs/development/openigtlink_setup.md`, `uc2_local_build.md`
- `tasks/active/SLIA-048-uc2-separate-process.md`
- Added on 2026-12-23 with the owner's approval, after CI failed on PR #50:
  `.github/workflows/fast-checks.yml`, `scripts/development/run-fast-checks.ps1`,
  `docs/development/coding_standards.md`, `README_SLIAFlow_Build.md` and
  `tools/simulators/README.md`, to install `tools/processing/requirements.txt`
  (OpenCV for UC2's map) instead of the simulators' requirements alone.

`SLIAFlowUc1Run.py` is not changed: `OwnedProcess` stays as it is, and
`Uc2Run` is given the process type.

## Relevant skills and references

- Slicer skill: volume nodes from arrays, node attributes.
- `SLIA-021` (UC2 in Slicer), `SLIA-035` (Connections), `SLIA-036` (reception),
  `SLIA-047` (distributor), the contract, `docs/development/uc2_changes.md`.

## Implementation plan

1. Tests first (below), each seen failing on today's code.
2. `SLIAFlowWorkCube`: `RAW_REFUSAL`, `NO_WAVELENGTHS_REFUSAL`,
   `wavelengthsForRun` and `writeWorkCube`; `SLIAFlowLogic.writeReceivedCubeForRun`
   uses them.
3. `SLIAFlowUc2Run`: `readBvMapPng(path, lines, samples, decode=...)`,
   `collectOutput(..., decode=...)`, `Uc2Run(..., processType=OwnedProcess,
   decodePng=None)`.
4. `SLIAFlowResults`: `packStringMessage`, `parseResultImage`, status checks,
   `ResultLinkReader` (a socket thread, as `HsCubeReader`), `ResultBundle`
   assembly (section 11), and `OutcomeMatcher`, which decides what is current,
   waiting or previous from the stream order and the HS Cube capture ID.
5. `HsCubeReader.send`; `SLIAFlowConnections`: the UC2 channel and reader,
   distributor detection, `sendCaptureRequest`, replies and UC2 events.
6. Logic: `acceptReceivedVascularMap`; parameter node: `processingMode`,
   `uc2Port`; UI and widget: the Processing and UC2 port settings, the matcher,
   the separated Capture, the panels' texts.
7. `tools/processing`: `child_process.PopenProcess`, `uc2.py` (queue of one
   running and one waiting, statuses, replay, stop), tests with a fake UC2
   program, `check_uc2_process.py`.
8. The session script, the documentation.

## Acceptance criteria

1. On `S-N-002-04`, two separate checks: in the UC2 process, the PNG file that
   UC2 wrote has the recorded SHA-256; in Slicer, the pixels of the received
   node equal, one by one, the pixels decoded from that same PNG.
2. One cube sent gives exactly one UC2 run and one map, with one capture ID and
   one run ID. Slicer reconnecting causes no second run, and the same work ID
   offered again causes none either.
3. Two different captures in a row: each map appears only with its own cube,
   also when the first map arrives late, and a map that arrives before its cube
   is shown when the cube arrives.
4. A raw uint16 cube is refused with its reason on the panel, and the next
   float32 cube runs.
5. UC2 stopped and started again: Slicer says so and recovers without a restart.
   The replayed cube gives one new run, and its map replaces the old one.
6. Slicer opened after the run: the cube and its map appear.
7. With in-Slicer runs chosen, everything works as before.
8. Nothing is written in `input/`, and stopping leaves no UC2 process and no
   lock; a run over its timeout is killed and the lock released.
9. With separate processes, one press of Capture gives one new UC2 run on the
   cube shown, and its map with that cube's capture ID. The live view goes on
   and no PNG is saved.
10. A failed run on the current capture marks the map shown as previous, and the
    panel gives the reason.

## Test plan

The process tests are in `tools/processing/tests/test_uc2.py`, run by the fast
checks. They run the UC2 process in the test process with the real
distributor, a raw test sender or a direct cube link, and a fake UC2 program
(`fake_uc2.py`, run with the `.venv` Python in place of `uc2_bvmap.exe`) that
writes a PNG the test can predict; cubes are small placeholder arrays that
stand for no imagery. Slicer's side is in `SLIAFlowTest`, with raw test senders
on 127.0.0.1.

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `check_uc2_process.py` (stand-in on `S-N-002-04`, distributor, UC2 process with the real build: the hash, and the received pixels against the PNG); manual step 4 in Slicer | scripted, manual |
| 2 | `test_uc2.test_oneCubeGivesOneRunAndOneMap`, `test_uc2.test_slicerReconnectingReplaysWithoutRunning`, `test_uc2.test_sameWorkIdIsNotRunAgain` | automated |
| 3 | `SLIAFlowTest.test_uc2MapIsShownOnlyWithItsOwnCube`, `SLIAFlowTest.test_uc2MapBeforeItsCubeWaitsForIt`, `test_uc2.test_twoCapturesGiveTwoMaps` | automated |
| 4 | `test_uc2.test_rawCubeIsRefusedAndTheNextRuns`, `SLIAFlowTest.test_uc2FailureReasonIsOnThePanel` | automated |
| 5 | `test_uc2.test_restartRunsTheReplayedWorkAgain`, `SLIAFlowTest.test_uc2LinkLostIsShownAndRecovers`; manual step 6 | automated, manual |
| 6 | `test_uc2.test_lateSlicerGetsTheLastOutcome`; manual step 8 | automated, manual |
| 7 | The existing SLIAFlow tests, unchanged; `SLIAFlowTest.test_inSlicerProcessingHasNoUc2Row` | automated |
| 8 | `test_uc2.test_workCubeIsDeletedAndNothingIsWrittenInInput`, `test_uc2.test_timeoutKillsTheRunAndReleasesTheLock`, `test_uc2.test_stopKillsTheRunAndReleasesTheLock`, `test_uc2.test_stopWhileARunIsLaunchedEndsIt`, `test_uc2.WorkRootTest`, `test_uc2.CommandLineStopTest`, `test_uc2.MapHashTest`, `test_uc2.test_stopJustAfterTheEndTookTheProgramWaitsForIt`, `test_uc2.test_stopWhileTheMapIsReadWaitsForIt`, `test_uc2.test_secondStopKeepsTheWorkRootWhileTheWorkerRuns`, `test_uc2.BuildLockRecoveryTest`, `test_uc2.SessionStopTest`; manual steps 10 and 11 | automated, manual |
| 9 | `SLIAFlowTest.test_separatedCaptureSendsOneRequest`, `SLIAFlowTest.test_separatedCaptureIsDisabledWithTheReason`, `test_uc2.test_requestWorkIdGivesANewRun`; manual step 5 | automated, manual |
| 10 | `SLIAFlowTest.test_uc2FailureMarksTheMapPrevious`, `SLIAFlowTest.test_uc2InvalidReplacementKeepsTheValidMap`, `SLIAFlowTest.test_uc2FailedInstallInOnePollKeepsTheInstalledMap` | automated |

Further tests of the shared pieces: the contract's messages, read with the
test suite's own parser, in `test_uc2.test_oneCubeGivesOneRunAndOneMap` (status
order, IDs, run time, section 6 metadata, RGB top row first);
`SLIAFlowTest.test_resultImageIsParsedAndChecked`,
`SLIAFlowTest.test_resultStatusIsChecked`,
`test_uc2.WorkCubeRuleTest.test_workCubeWavelengthRule` (the rule now lives in
`SLIAFlowWorkCube`, which runs without Slicer), and
`SLIAFlowTest.test_uc2MapDecodersAgree` (VTK and OpenCV give the same pixels).

How each is seen failing first: every new test is run once against today's
code, where the modules, functions and settings it uses do not exist yet
(ImportError or AttributeError), and the message is recorded below. The
existing SLIAFlow tests are not changed.

Not automated: legibility on screen, the timing of a real session, and the
real UC2 build inside Slicer (manual steps).

## Manual verification

On the built application, after `build-sliaflow.ps1` and
`run-slicer-tests.ps1 -Target Build -Headful`. In PowerShell at the repository
root.

| # | Action | Expected observation | Result |
| --- | --- | --- | --- |
| 1 | `.\scripts\development\run-separated-session.ps1 -NoUc2 -StandInArguments --cube-count,1`; in a second window, `cd tools\processing` then `..\..\.venv\Scripts\python.exe -m stratum_processing.uc2` | Lines start with `[stand-in]`, `[distributor]` or `[uc2]`; UC2 says it is connected to 127.0.0.1:18953 and serves 18956 | |
| 2 | Start `build\SLIAFlow\SlicerWithSLIAFlow.exe`, open SLIAFlow. Under Connections set Processing to Separate processes, HS Cube port 18951, UC2 port 18956; Connect | Rows HS Cube and UC2 go to Connected. Tumour Delineation says UC1 does not run as a separate process yet | |
| 3 | Wait for the cube | HS Cube shows it; without any press, Enhanced Vascularization shows the map, and the Status panel says it is UC2's map of the cube received, not validated. `[uc2]` printed one run, `finished`, and a SHA-256 | |
| 4 | Python console: `import vtk, numpy as np; from vtk.util import numpy_support as ns; n=[n for n in slicer.util.getNodesByClass("vtkMRMLVectorVolumeNode") if n.GetAttribute("SLIAFlow.Owner")=="Uc2Output"][0]; r=vtk.vtkPNGReader(); r.SetFileName(r"C:\stratum\build\uc2\run\received-from-app-BVMap.png"); r.Update(); d=r.GetOutput().GetDimensions(); p=ns.vtk_to_numpy(r.GetOutput().GetPointData().GetScalars()).reshape(d[1],d[0],3)[::-1]; print(np.array_equal(slicer.util.arrayFromVolume(n)[0], p), n.GetAttribute("SLIAFlow.CaptureId"), n.GetAttribute("SLIAFlow.RunId"))` | `True`, the capture ID the distributor printed, the run ID `[uc2]` printed. The SHA-256 `[uc2]` printed is `605BF532...899E4CCD` | |
| 5 | Note the files in `workspace\captures`; press Capture | LiveView keeps running; the Status panel says the request was accepted; `[uc2]` prints one new run on the same capture ID with the request's work ID; the map is shown again with a new run ID; no new file in `workspace\captures` | |
| 6 | Ctrl+C in the UC2 window, wait 5 s, then start it again as in step 1 | The UC2 row says UC2 is not running and the Status panel says the link is lost, the map stays. After the start, `[uc2]` runs the replayed cube once, with a new run ID; the map is replaced and the row is Connected | |
| 7 | Ctrl+C the session window; run it again with `-Cube input\S-N-002-01\S-N-002-01\LCTF_Calibrated_Cube_Single.hdr` (UC2 stays running) | On the new cube the old map is cleared; the new map appears with the new cube's capture ID, at the new cube's size | |
| 8 | Close Slicer and start it again; set Processing and the ports as in step 2; Connect | The last cube and its map appear without any press, with the same run ID as before | |
| 9 | Ctrl+C the session; run it with `-Cube input\S-N-002-01\S-N-002-01\raw_data.hdr` | HS Cube shows the raw cube; the Status panel says UC2 refused it, with today's raw reason; no map | |
| 10 | Ctrl+C the session and the UC2 window; run `Get-Process python,uc2_bvmap -ErrorAction SilentlyContinue`, `Test-Path build\uc2\.uc2-runner.lock`, `git status --short input` | No process of the session, `False`, nothing | |
| 11 | `.\scripts\development\run-separated-session.ps1 -StandInArguments --cube-count,1` (UC2 started by the session); after `[uc2]` prints its SHA-256, Ctrl+C; then `Test-Path build\uc2\.uc2-runner.lock` and `Get-ChildItem build\uc2-process\received-from-app` | `[session] Asking the uc2 to stop.`, `[uc2] Standard input closed: stopping.`, `[uc2] stopped.`, `[session] The uc2 stopped by itself with exit code 0.`; `False`; no file | |
| 12 | In Slicer, Disconnect; set Processing to Inside Slicer, HS Cube port 18946; start the stand-in alone (`run-separated-session.ps1` is not needed: `cd tools\simulators; ..\..\.venv\Scripts\python.exe -m stratum_sim.iuma_app_standin`); Connect; Cube source Last cube from the app; Start, Capture | As before this task: LiveView freezes, UC1 and UC2 run inside Slicer, both panels show their results; there is no UC2 row | |

Step 11 checks the real console's Ctrl+C after a completed run. The stop in
the middle of a run is `test_uc2.SessionStopTest`, which ends the session by
killing the distributor; the same teardown runs as on Ctrl+C.

## Risks

- The map may arrive before the cube: UC2 is fast and Slicer receives 613 MB.
  Requirement 2 covers it.
- Two ways of running at once means more tests for a while. `SLIA-050` ends it.
- The UC2 process holds up to three cubes: one being received, one waiting and
  the one it writes. About 1.8 GB at 1080 x 1301 float32, beside the
  distributor's. `SLIA-052` checks the session under load.
- The in-Slicer and the separate run share `build/uc2` and its lock. Running both
  at once makes one of them refuse with the lock's reason; that is the lock's
  purpose.
- Found during implementation, fixed after the reviews of 2026-12-22:
  `run-separated-session.ps1` killed its processes, so the UC2 process's own
  clean-up did not run, and a run in progress left `build\uc2\.uc2-runner.lock`
  behind. The script now closes the UC2 process's standard input first and
  waits up to `-Uc2StopSec` (20 s) for it to stop by itself. If it does not,
  it is killed, and the script reclaims the lock with `--reclaim-build-lock
  --lock-owner` for its own processes. What remains: a lock written by a check
  script (an ID only) is never reclaimed; one left by a kill outside the
  session needs `--reclaim-build-lock` run by hand; the checks run on Windows
  only; and a program of the build that Windows does not let the user query
  would not be seen. The UC2 process keeps the lock when it cannot confirm
  that UC2's program ended, on purpose. Documented in
  `tools/processing/README.md`.
- `test_uc2.SessionStopTest` starts PowerShell and the session's processes for
  each of its two tests: together 9.8 s of the fast checks on this laptop. It
  is skipped where neither `pwsh` nor `powershell` is found.

## Documentation impact

The module README, `tools/processing/README.md`, `openigtlink_setup.md` and
`uc2_local_build.md`.

## Completion evidence

Branch `feature/SLIA-048-uc2-separate-process`, from `main` at `d8ba9e0`.
Results recorded on 2026-12-22. The work was committed as one commit on
2026-12-23, at the project owner's request, with the card moved to completed.

### Seen failing on the code before the change

- `tools\processing`: `python -m unittest tests.test_uc2` before
  `child_process.py` and `uc2.py` existed: "ImportError: cannot import name
  'child_process' from 'stratum_processing'", so none of its tests could run.
- The eleven new `SLIAFlowTest` tests on `HEAD`'s module: `git archive HEAD
  extensions/SLIAFlow/SLIAFlow` was exported to the scratchpad with the new
  `SLIAFlowTest.py` copied in and an empty `AGENTS.md` at its root (the module
  looks for one to find the repository), and run with a scratchpad copy of
  `run-slicer-tests.ps1` pointed there (the repository's script was not
  changed). Exit 1, `Ran 11 tests`, `FAILED (errors=11)`: eight with
  "'SLIAFlowParameterNode' object has no attribute 'processingMode'", the two
  parser tests with "No module named 'SLIAFlowLib.SLIAFlowResults'", and
  `test_uc2MapDecodersAgree` with "module 'SLIAFlowLib.SLIAFlowUc2Run' has no
  attribute 'decodePngWithVtk'".
- The first run of the eleven on the new code: 10 passed;
  `test_resultImageIsParsedAndChecked` failed on its own expectation (it looked
  for "ContractVersion" where the reason says "no contract version") and was
  corrected.
- `test_uc2LinkLostIsShownAndRecovers` passed headless and headful, but relied
  on the lost state being on screen during the reader's 1 s retry. It was
  changed so that the test server turns clients away until the test has seen
  the loss and the `UC2 not running` row, then passed three runs in a row.

### Green runs, after the last change

| Command | Result | Exit |
| --- | --- | --- |
| `git diff --check` | no findings | 0 |
| `.\scripts\development\run-fast-checks.ps1` | Ruff on four targets; Python quality, 50 files covered; simulator tests 77 OK; processing tests 51 OK (14 in `test_uc2.py`) | 0 |
| `.\scripts\development\run-slicer-tests.ps1` | 191 tests, OK (skipped=18, the headful-only tests) | 0 |
| `.\scripts\development\run-slicer-tests.ps1 -Headful` | 191 tests, OK (skipped=1, the no-main-window fallback); every `SLIA-048` test ran and passed | 0 |
| `.\scripts\development\build-sliaflow.ps1` | `SLIAFlowResults.py` and `SLIAFlowWorkCube.py` copied and compiled; "The build tree matches the working tree." | 0 |
| `.\scripts\development\run-slicer-tests.ps1 -Target Build -Headful` | 191 tests, OK (skipped=1) | 0 |
| `tools\processing\check_uc2_process.py` (stand-in on `S-N-002-04`, distributor, UC2 process with the real build) | one run in 0.3 s on the distributor's capture ID; SHA-256 `605BF532810C85DC8752CB437E842CB1DC044225976CABF3EECC9FE7899E4CCD`, the one recorded on 2026-10-07; the map received, 1080 x 1080, equals the PNG pixel for pixel; "passed." | 0 |

The headful Source run above was made before the change to
`test_uc2LinkLostIsShownAndRecovers`; the headless Source run, the Build
headful run and the three single runs of that test were made after it.

`run-separated-session.ps1 -StandInArguments --cube-count,1,--band-interval,0,--duration,90`
(no Slicer): the stand-in, the distributor and the UC2 process started; UC2
received capture `cc7e968d...`, ran once in 0.4 s and printed SHA-256
`605BF532...899E4CCD`. When the stand-in ended at 90 s the session stopped the
other five processes it started and exited 1, as it does when one process
ends. Afterwards: none of its processes and no `uc2_bvmap` were running,
`build\uc2\.uc2-runner.lock` did not exist, `git status --short input` was
empty, and `build\uc2-process\received-from-app\` was an empty folder (the
cube's two files are deleted after each run; the folder stays, as the in-Slicer
run's folder does).

### After the review of 2026-12-22

The four findings of the review below were fixed, and regressions added.

Seen failing first: `StopTest.test_stopWhileARunIsLaunchedEndsIt` was run in
a scratchpad copy of `tools\processing` and the module whose `uc2.py` had the
stop logic of before (stop cancels the run it finds published, the worker does
not cancel): `AssertionError: True is not false : the program launched is
still running`, exit 1. With the fix it passes. The other new tests use names
that did not exist before (`WorkRootRefusedError`, `collectOutput`'s hash,
`--stop-on-stdin-close`); they were not run on the code of before.
`test_uc2InvalidReplacementKeepsTheValidMap` was not run on the code of before
either: there, the widget removed the valid map, which its second assertion
checks.

| Command | Result | Exit |
| --- | --- | --- |
| A quick Slicer script: `vtkPNGReader` with `SetMemoryBuffer` on PNG bytes | VTK 9.6.2 decodes the bytes equal to the pixels written; bad bytes give error code 20003 | 0 |
| `.\scripts\development\run-fast-checks.ps1` | Ruff on four targets; Python quality, 50 files covered; simulator tests passed; processing tests 56 OK (19 in `test_uc2.py`) | 0 |
| `.\scripts\development\run-slicer-tests.ps1` | 192 tests, OK (skipped=18) | 0 |
| `tools\processing\check_uc2_process.py --session-stop` | the session ran the fake program on `S-N-002-04`'s cube; with the run going, the stand-in was ended: `[session] Asking the uc2 to stop.`, `[uc2] Standard input closed: stopping.`, `[uc2] stopped.`, `[session] The uc2 stopped by itself with exit code 0.`; the fake program ended, no lock, no cube left. Then, with no cleanup, the real run: SHA-256 `605BF532...899E4CCD` reported by the process and equal to the PNG's, the recorded one; the map received equals the PNG pixel for pixel; "passed." | 0 |
| `.\scripts\development\build-sliaflow.ps1` | "The build tree matches the working tree." | 0 |
| `.\scripts\development\run-slicer-tests.ps1 -Headful` | 192 tests, OK (skipped=1) | 0 |
| `.\scripts\development\run-slicer-tests.ps1 -Target Build -Headful` | 192 tests, OK (skipped=1) | 0 |

### After the second review of 2026-12-22

The three findings of the second review below were fixed, and its open items
taken up: the build lock can be reclaimed, and the session stop is in the fast
checks. `check_uc2_process.py --session-stop` was removed:
`test_uc2.SessionStopTest` replaces it, on free ports with placeholder cubes,
and kills the whole process tree if it times out.

Seen failing first, in a scratchpad copy of `tools\processing`,
`tools\simulators` and the module, with the logic of before put back (the
program's end taken without marking it handled, `cancel` not waiting for it,
and `stop` forgetting threads that did not end): exit 1, `Ran 3 tests`,
`FAILED (failures=3, errors=2)`.
`test_stopJustAfterTheEndTookTheProgramWaitsForIt` and
`test_stopWhileTheMapIsReadWaitsForIt` failed with "stop returned while the
run's end held the build"; their two errors were the temporary folder that
could not be deleted because the PNG was still being read after `stop` had
returned. `test_secondStopKeepsTheWorkRootWhileTheWorkerRuns` failed with
"True is not false" on the second `stop`. With the fix all three pass.

`test_uc2FailedInstallInOnePollKeepsTheInstalledMap` was run with the
matcher's rollback of before put back in `SLIAFlowResults.py` (the file was
copied to the scratchpad first, restored after, and its SHA-256 checked equal,
`ba57d21b...`): `run-slicer-tests.ps1 -Test uc2FailedInstall,uc2InvalidReplacement`,
exit 1, "AssertionError: unexpectedly None : No map; status: Enhanced
vascularization (UC2) failed: The map could not be shown: no room in the
scene"; `test_uc2InvalidReplacementKeepsTheValidMap` passed. With the fix both
pass.

`BuildLockRecoveryTest` and `SessionStopTest` use what did not exist before
(`reclaimLock`, `-DistributorArguments`); they were not run on the code of
before.

| Command | Result | Exit |
| --- | --- | --- |
| `python -m unittest tests.test_uc2` | 31 tests, OK, none skipped | 0 |
| `python -m unittest tests.test_uc2.SessionStopTest` | 2 tests, OK, 9.8 s | 0 |
| `.\scripts\development\run-fast-checks.ps1` | Python quality passed; simulator tests 77 OK; processing tests 68 OK | 0 |
| `.\scripts\development\run-slicer-tests.ps1` | 193 tests, OK (skipped=18) | 0 |
| `.\scripts\development\run-slicer-tests.ps1 -Headful` | 193 tests, OK (skipped=1) | 0 |
| `.\scripts\development\build-sliaflow.ps1` | "The build tree matches the working tree." | 0 |
| `.\scripts\development\run-slicer-tests.ps1 -Target Build -Headful` | 193 tests, OK (skipped=1) | 0 |
| `tools\processing\check_uc2_process.py` (real build, `S-N-002-04`) | SHA-256 `605BF532...899E4CCD` reported by the process, equal to the PNG's and the recorded one; the map received, 1080 x 1080, equals the PNG pixel for pixel; "passed."; no lock before or after | 0 |

### Not done here

- Manual verification (the table above): it needs the project owner at the
  built application.
- An independent AI review (see *Human approval*).

## Review findings

Review received on 2026-12-22 (pasted by the project owner). It kept the task
active. Its findings, and what was done:

1. High: `stop()` could cancel a run after the worker published it and before
   it was started; the worker then started it, leaving the program and the
   lock. Fixed: the worker alone starts and cancels runs, `stop()` signals and
   joins it, and `Uc2Run.cancel` keeps the lock (`lockKept`) when the program
   cannot be confirmed to have ended. The session script closes the UC2
   process's standard input (`--stop-on-stdin-close`) and waits up to 20 s
   before its kill. Tests: `test_stopWhileARunIsLaunchedEndsIt`,
   `CommandLineStopTest`, `check_uc2_process.py --session-stop`.
2. High: two workers could share the work folder, and stopping an idle one
   deleted the other's cube. Fixed: an operating-system lock on the work root
   is taken before anything is written, only its owner deletes, and a work root
   in `input/` is refused. Tests: `WorkRootTest`.
3. Medium: the SHA-256 was read from the file after the lock was released.
   Fixed: `collectOutput` reads the PNG once under the lock, hashes those bytes
   and decodes them; both decoders take bytes. Test:
   `MapHashTest.test_hashIsOfTheBytesDecoded`.
4. Medium: a rerun's map that did not fit the cube removed the valid map, and a
   later status cleared the reason. Fixed: the matcher asks
   `receivedVascularMapRefusal` before a map replaces the one shown; a refused
   map is a failure with its reason, which stays until a map is shown or another
   cube arrives. Test: `test_uc2InvalidReplacementKeepsTheValidMap`.

Coverage notes of the review: the two test references were confirmed. The gap
it names, the built Slicer receiving a real worker's map into the displayed
node, is manual steps 3 and 4. The session stop it asked for is
`check_uc2_process.py --session-stop`, and manual step 11.

Independent review of these fixes is still to come.

### Second review, 2026-12-22

Pasted by the project owner; it kept the task active. Its findings, and what
was done:

1. High: shutdown could race with reading the PNG. The program's end took the
   process and then marked itself as handled, so a `cancel` in between released
   the lock before the PNG was read; and a `cancel` just after returned at once,
   so `stop()` returned True while the end still held the lock. Fixed: taking
   the process and marking the end are one step under the hand-off lock, and
   `cancel` waits (`FINISH_WAIT_SEC`, 10 s) for that end to release the lock,
   or sets `lockKept`. `STOP_WAIT_SEC` is 15 s. Tests:
   `test_stopJustAfterTheEndTookTheProgramWaitsForIt`,
   `test_stopWhileTheMapIsReadWaitsForIt`.
2. High: a second `stop()` could release a work root still in use: the first,
   timed out, forgot its threads. Fixed: threads still alive are kept and
   joined by the next `stop()`; the work root is released only once they have
   ended. A second `cancel` no longer releases a lock the first kept. Test:
   `test_secondStopKeepsTheWorkRootWhileTheWorkerRuns`.
3. Medium: with two maps in one poll and the newest failing to install, the
   rollback went to the one between, never installed, and the valid map was
   removed. Fixed: the widget tells the matcher (`confirmShown`) what is in the
   scene, and `refuse` goes back to that. Test:
   `test_uc2FailedInstallInOnePollKeepsTheInstalledMap`.

Its open items:

- Lock recovery after a kill: the 20 s fallback is kept. The lock now records
  its owner, and UC2's program once started (the UC2 process's runs; Qt's
  process in Slicer gives no ID), by process ID and creation time.
  `reclaimLock` and `python -m stratum_processing.uc2 --reclaim-build-lock`
  delete it only when neither runs, no program runs from the build's
  `uc2_bvmap.exe`, and the lock is unchanged; `--lock-owner` limits it to given
  processes. The session script runs it for its own processes after it had to
  kill the UC2 process, or the UC2 process did not stop cleanly. The lock
  records the owner process, not a run ID: a lock is held by one run at a time,
  and the owner's creation time tells it from a later process of the same ID.
  Tests: `BuildLockRecoveryTest`, `SessionStopTest.test_sessionReclaimsTheLockOfAKilledUc2`.
- Fast session test: `SessionStopTest` runs the session with `-RealApp`
  against a test sender, `-DistributorArguments` and `-Uc2Command` giving free
  ports, a temporary build and work root, and the sleeping fake; it waits for
  the fake program to start, kills the distributor, and checks that the
  program ended, the lock and the cube are gone, and a new run gives its map.
  On a timeout it kills the session's whole process tree.
- Manual step 11: kept for the real console's Ctrl+C after a completed run,
  with a note that the stop during a run is automated. Built-Slicer pixel
  equality (step 4) and approval remain with the project owner.

Independent review of these fixes is still to come.

## Human approval

*Approved by the project owner on 2026-12-23 after the second review's fixes:
"commit push and ready it to pr move the task to done".*

Not done: the manual verification steps above (built application, pixel
equality in Slicer at step 4, the console's Ctrl+C at step 11) and an
independent AI review of the fixes to the second review. The two reviews under
*Review findings* were supplied by the owner and do not stand for it.

CI failed on PR #50 on 2026-12-23: `tests.test_uc2` could not import `cv2`,
because the workflow installed the simulators' requirements only. The local
`.venv` had OpenCV since 2026-09-02, so local runs had not shown it. The
workflow, the fast-checks hint and three setup docs now install
`tools/processing/requirements.txt`, with the owner's approval.
