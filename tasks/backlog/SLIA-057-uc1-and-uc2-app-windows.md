---
id: SLIA-057
title: UC1 and UC2 as two desktop apps with their own window
status: backlog
branch:
priority: high
depends_on: SLIA-049
required_skills: []
optional_tools: []
related_adrs: [ADR-0003, ADR-0004, ADR-0008]
---

# SLIA-057 - UC1 and UC2 as two desktop apps with their own window

## Goal

UC1 and UC2 are two separate apps outside Slicer, each with a simple window of
its own, as the acquisition app has. A cube sent by any acquisition app that
follows the contract is computed by both, and each shows its result in its own
window: the panel that Slicer has today, outside Slicer.

## Context

*Created on 2026-12-24* at the project owner's request, after `SLIA-049`. The
owner had expected `SLIA-048` and `SLIA-049` to give two apps with a simple
window. They gave two console processes, whose images are seen only in Slicer.

**Decided by the owner on 2026-12-24:**

1. Slicer keeps showing the results of UC1 and UC2. The windows are an addition.
2. UC1's selector only changes which image is seen. UC1 computes everything on
   each run, as today.
3. The distributor stays as a background process without a window.
   `run-separated-session.ps1` starts it together with both apps.
4. UC2's window has no controls.

**What exists today:**

- `ADR-0008` and the processing contract fix the route: app or stand-in (18946),
  distributor, UC1 (18952) and UC2 (18953), and their results to Slicer (18954
  and 18956). The app serves one client per port, so the distributor is needed.
  The contract does not say how a process is built, so a window changes neither
  the ADR nor the contract.
- `worker.py` holds what both processes share. `WorkerProcess` reads and runs on
  threads of its own, and `start()` and `stop()` can be called from another main
  loop. `runCommandLine` is the console's. A result goes only to Slicer: there is
  no way yet for a window in the same process to receive it.
- Each result port serves one client, which is Slicer. The window therefore gets
  its images inside the process, not over the network.
- UC1 gives five images per run: `pca.bmp`, `svm.bmp`, `knn.bmp`, `kmeans.bmp`
  and `imageRGB.bmp`. UC2 gives one map.
- Qt for C++ is installed on the owner's computer (`C:\Qt`, 5.15.2 and 6.9.3).
  Python cannot use it without a binding, and `.venv` has none. PySide6 is
  proposed because it keeps the existing Python processes and their tests.

## Requirements

### 1. Both apps

- One command starts each app, and it runs the existing `Uc1Process` or
  `Uc2Process` in the same program. Input checks, build lock, queue, stop and
  sending to Slicer are reused, not copied.
- Ports, messages and command-line settings stay as they are. The app works the
  same whether or not Slicer is connected.
- The window shows:
  - the result image, as large as the window allows, in its proportions and in
    the same orientation as in Slicer;
  - a status line: no distributor, waiting for a cube, computing, finished with
    its time, or failed with the reason;
  - the origin of the data of the image shown (simulated or received, with the
    sender's detail when there is one);
  - the notice "Prototype only - not clinically validated".
- The pixels are shown as the algorithm wrote them. Scaling happens only on
  screen, and nothing is drawn over the image.
- **An old image is never taken for a current one.** From the moment a newer
  cube is received, the image on screen is marked as previous until its own
  result replaces it. If that run fails, the old image stays marked and the
  reason is shown. Before the first result there is no image, only the status.
- The window keeps responding during a run. Worker threads never touch it
  directly.
- Closing the window stops the process as Ctrl+C does today: the run is ended,
  the build lock is released and the working cube is deleted. If the program
  cannot be confirmed to have ended, that is reported as today.
- If the app cannot start (port in use, work folder in use, build missing), the
  window says why.
- Each process can still run without a window, for the tests and the check
  scripts, and then does not need PySide6.

### 2. The UC1 app

- One selector: SVM, KNN, K-means, PCA and RGB image. Changing it shows that
  image of the same run at once and starts nothing.
- The selection stays when a new result arrives. The five images change
  together, never some from one run and some from another.
- The texts keep the meaning they have in Slicer: K-means colours have no fixed
  meaning, and PCA is not a classification.

### 3. The UC2 app

- The vessel map and the texts of requirement 1. No button, selector or menu.

### 4. The session

- `run-separated-session.ps1` opens both windows. Stopping the session closes
  them cleanly, with no process or lock left behind.
- Closing one window does not stop the other app, the distributor or the
  stand-in. The session reports it as a normal close, not as a failure.

## Out of scope

- Any change to UC1, UC2, the ports, the messages or the distributor.
- Running only the selected algorithm: UC1 itself would have to change.
- Removing the results or the in-Slicer runs from Slicer (`SLIA-050`).
- Buttons to start, load, save or configure.
- An `.exe` or an installer.
- Raw, uncalibrated cubes (`SLIA-051`). They are still refused, and the window
  shows the reason.
- Cameras whose wavelengths UC1's model does not cover. Another acquisition app
  can connect if it sends the contract's messages, but UC1 still refuses a cube
  outside its wavelength grid.
- A second computer (`SLIA-053`).

## Files allowed

Proposed; confirmed at specification.

- `tools/processing/stratum_processing/worker.py`, `uc1.py`, `uc2.py`
- `tools/processing/stratum_processing/window.py`, `uc1_app.py`, `uc2_app.py`
  (new)
- `tools/processing/tests/`
- `tools/processing/requirements.txt`, `tools/processing/README.md`
- `scripts/development/run-separated-session.ps1`
- `docs/development/openigtlink_setup.md`
- `docs/architecture/SLIAFLOW_IMPLEMENTATION_ROADMAP.md`

## Relevant skills and references

- `docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md`, `ADR-0008`.
- `SLIA-048` and `SLIA-049`: the processes and how they stop.
- `SLIAFlowWidget.py` and `SLIAFlow.ui`: the texts and orientation to match.
- Qt for Python documentation: signals between threads.

## Implementation plan

To be written at specification. Proposed:

1. Give `WorkerProcess` a way to report its state, the arrival of a cube and a
   finished result inside the process. Console behaviour does not change.
2. Build one shared window on it, then the UC2 app, the simpler of the two.
3. Add the UC1 app with its selector.
4. Change the session script and the documents.

To settle at specification:

- The PySide6 package and version. Proposed: `PySide6-Essentials`, pinned, after
  checking Python 3.10 support, its licence, its download size and that it runs
  in the GitHub check.
- Which image the UC1 app shows first. Proposed: the same as Slicer.

## Acceptance criteria

1. A cube sent by the stand-in appears computed in both windows with no action
   in either app, and in Slicer as before.
2. The pixels given to each window equal those decoded from the files of the
   same run, in the same orientation as in Slicer.
3. The UC1 selector shows each of the five images of one run without starting a
   run, and keeps its selection when a new result arrives.
4. The UC2 window has no control.
5. An image from an earlier cube is marked as previous while a newer one is
   computed and after a failed run.
6. Every state of requirement 1, a refused cube and a failed start are shown as
   text, with the reason. The data origin and the notice are visible.
7. The window responds during a run.
8. Closing a window, or stopping the session, leaves no process, lock or working
   cube behind. Closing one app leaves the rest of the session running.
9. The processes run without a window and without PySide6, and their existing
   tests pass with no change in what they check.

## Test plan

Test names and the way each is shown to fail first are written at specification.

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | Processing tests with the fake UC1 and UC2 programs; manual steps 1 and 2 | automated, manual |
| 2 | Processing test on images with a different value in each corner; manual step 2 | automated, manual |
| 3 | Window test with two runs; manual step 3 | automated, manual |
| 4 | Window test; manual step 1 | automated, manual |
| 5 | Window tests: newer cube, failed run; manual steps 4 and 5 | automated, manual |
| 6 | Window tests, one per state; manual steps 1 and 5 | automated, manual |
| 7 | Window test with a slow fake run; manual step 4 | automated, manual |
| 8 | Processing test that closes during a run; session script test; manual steps 6 and 7 | automated, manual |
| 9 | The existing processing tests, and one that runs with PySide6 blocked | automated |

The window tests use Qt's offscreen mode, so they need no screen. All tests
listen only on 127.0.0.1 and 127.0.0.2.

## Manual verification

Draft; completed at specification. With the real UC1 and UC2 builds.

| # | Action | Expected observation | Result |
| --- | --- | --- | --- |
| 1 | Start the session without a cube being sent | Two windows open, waiting, with the notice; UC2 has no controls | |
| 2 | Send a recorded capture, with Slicer connected | Each window shows its result, the same as in Slicer and the same way up, with its origin | |
| 3 | Go through the five options of the UC1 selector | Each image appears at once; no new run starts | |
| 4 | Send another capture, and move and resize the windows meanwhile | The old images are marked as previous until the new ones replace them; the windows respond | |
| 5 | Send a raw, uncalibrated cube | Both windows say why it was refused; the old images stay marked as previous | |
| 6 | Close the UC2 window | UC2 ends; UC1 still computes the next capture | |
| 7 | Stop the session during a run | The UC1 window closes; no process or build lock is left | |

## Risks

- PySide6 is a large new dependency, also for the GitHub check. If it does not
  run there, that goes back to the owner.
- UC1 and UC2 stop cleanly today through careful handling of their threads. The
  window must use that same stop, without freezing while it waits (up to 15 s).
- The same result is now in two places. Slicer and a window can differ for a
  moment, because each receives the cube at its own time. Each marks its own old
  image.
- `SLIA-052` tests failures and long sessions, and should test these apps rather
  than the console processes. This card is therefore proposed before it.
  `SLIA-052`'s `depends_on` still names only `SLIA-049`.

## Documentation impact

- `tools/processing/README.md`: installing, starting and closing the apps.
- `docs/development/openigtlink_setup.md`: the session with two windows.
- The roadmap: this card, before `SLIA-052`.

## Completion evidence

## Review findings

## Human approval
