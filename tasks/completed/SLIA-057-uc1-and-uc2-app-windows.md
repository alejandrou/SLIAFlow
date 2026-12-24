---
id: SLIA-057
title: UC1 and UC2 as two desktop apps with their own window
status: completed
branch: feature/SLIA-057-uc1-and-uc2-app-windows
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
*Specified on 2026-12-24*, when the owner asked to start this card.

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

Confirmed at specification.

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

Settled at specification:

- **PySide6.** `PySide6-Essentials==6.11.3` in `tools/processing/requirements.txt`.
  It supports Python 3.10, is LGPL-3.0, downloads 73 MB and takes about 210 MB
  installed. Nothing already installed can show a window from Python: `.venv`
  has OpenCV without its window support, and `C:\Qt` has no Python binding.
- **First image of the UC1 app:** `imageRGB.bmp`, Slicer's default.
- **Scaling on screen:** nearest neighbour, so that no colour appears that the
  algorithm did not write. Slicer interpolates between pixels, so edges look
  softer there.

Steps:

1. `worker.py`: an optional `onEvent` callback, given a `WorkerEvent` when the
   distributor's connection changes, a cube is received, and a run starts,
   finishes (with its images) or fails. A cube is reported before its run can
   start. Without the callback nothing changes. The command line is split so
   that the window reuses its start, its stop requests and its closing lines.
2. `window.py` (new, the only module that imports PySide6): the image view, the
   shared window, and `runApp`, which takes the place of the console's loop.
   Events reach the window through a queued Qt signal. `stop()` runs on a thread
   of its own, so the window does not freeze.
3. An image is current only while its work ID is that of the newest cube. A cube
   refused or dropped on the way counts as newer.
4. `uc2_app.py`, then `uc1_app.py` with its selector. Both go through the
   `main` of the existing process, so the options are the same.
5. A missing build is checked when the app starts, not only at the first run.
6. `run-separated-session.ps1` starts the two apps by default, and reports exit
   code 0 as a normal close.
7. The documents.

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

New tests are in `tools/processing/tests/test_windows.py`. Seen failing first: the
file cannot be imported on the code before the change, so each behaviour is also
broken on purpose in the new code, and the test that must notice it is recorded.

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `test_oneCubeReachesBothWindowsAndSlicer`; manual steps 1 and 2 | automated, manual |
| 2 | `test_oneCubeReachesBothWindowsAndSlicer` (pixels), `test_cornersKeepTheirPlaceOnScreen`; manual step 2 | automated, manual |
| 3 | `test_selectorShowsTheImagesOfOneRun`; manual step 3 | automated, manual |
| 4 | `test_uc2WindowHasNoControl`; manual step 1 | automated, manual |
| 5 | `test_newerCubeMarksTheImageAsPrevious`, `test_failedRunKeepsTheImageAsPrevious`, `test_resultOfAnOlderCubeIsPrevious`, `test_lostCubeIsShownUntilAWholeOneArrives`; manual steps 4 and 5 | automated, manual |
| 6 | `test_everyStateIsShownAsText`, `test_failedStartIsShown`, `test_failedRunKeepsTheImageAsPrevious`; manual steps 1 and 5 | automated, manual |
| 7 | `test_windowRespondsDuringARunAndItsStop`; manual step 4 | automated, manual |
| 8 | `test_windowRespondsDuringARunAndItsStop`, `test_closedStandardInputClosesTheApp`, `test_sessionGoesOnAfterAnAppIsClosed`; manual steps 6 and 7 | automated, manual |
| 9 | The existing processing tests, `test_processesRunWithoutPySide6` | automated |

The window tests use Qt's offscreen mode, so they need no screen. They cannot
show that the text is legible, nor close a real window with the mouse: manual
steps 1 to 6 do. All tests listen only on 127.0.0.1 and 127.0.0.2.

## Manual verification

With the real UC1 and UC2 builds, from the repository root. Install the new
dependency first:
`.\.venv\Scripts\python.exe -m pip install -r tools\processing\requirements.txt`.
The commands are in `tools/processing/README.md`, "The windows".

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

Implementation and automated tests, 2026-12-24. Manual verification, review and
approval have not been done. Nothing is committed.

### What was built

As in the implementation plan. Three details for review:

- `worker.py`: a subclass now gives `_outputs(result)`, from which both Slicer's
  messages and the window's images are made, in place of `_resultMessages`.
- A cube without the distributor's IDs, which is never run, also marks the image
  as previous, and the window shows why. So does one refused or dropped on the way.
- An app whose window is closed ends with exit code 0, and one that could not
  start with 1.

### Seen failing first

`test_windows.py` cannot be imported on `HEAD`, which has no `window` module. Each
test was then run on a copy of the new code with one behaviour broken:

| Broken on purpose | Test that failed |
| --- | --- |
| Image upside down; image smoothed | `test_cornersKeepTheirPlaceOnScreen` |
| Selector ignored | `test_selectorShowsTheImagesOfOneRun` |
| A button added | `test_uc2WindowHasNoControl` |
| No mark for a newer cube | `test_newerCubeMarksTheImageAsPrevious` |
| No mark after a failed run | `test_failedRunKeepsTheImageAsPrevious` |
| An older cube's result taken as current | `test_resultOfAnOlderCubeIsPrevious` |
| Origin left out | `test_everyStateIsShownAsText` |
| Failed start not shown | `test_failedStartIsShown` |
| Reason of a refusal left out | `test_refusedCubeIsShown` |
| Stop on the window's own thread | `test_windowRespondsDuringARunAndItsStop` |
| Standard input ignored | `test_closedStandardInputClosesTheApp` |
| Red and blue swapped in the window's images | `test_oneCubeReachesBothWindowsAndSlicer` |
| `uc1.py` imports the window | `test_processesRunWithoutPySide6` |
| Session reports a close as a failure | `test_sessionGoesOnAfterAnAppIsClosed` |

The stop test missed its break at first, because it did not time `close()` itself.
It was corrected and then failed on that break ("1.73 not less than 0.5").

### Green runs

The parts of `run-fast-checks.ps1` were run separately, several at once:

| Part | Result | Exit |
| --- | --- | --- |
| `run-python-quality.ps1` | passed | 0 |
| `tests.test_windows` | 14 OK | 0 |
| `tests.test_uc1` | 22 OK | 0 |
| `tests.test_uc2` | 31 OK | 0 |
| `tests.test_distributor` | 20 OK | 0 |
| `tests.test_capture_rule` | 17 OK | 0 |
| Simulator tests, alone | 77 OK | 0 |
| `run-slicer-tests.ps1` (headless) | 207 OK, 18 skipped (headful only) | 0 |
| `check_uc1_process.py`, real build | passed | 0 |
| `check_uc2_process.py`, real build | passed | 0 |

The headful Slicer run was not made: nothing under `extensions/` changed. The
GitHub check has not run with PySide6, as nothing was pushed.

Two failures were seen with suites running at once:

- `test_uc1`'s `test_sessionGoesOnWithoutAUc1ThatDied`: UC1 released its lock
  before the kill reached it, so there was nothing to reclaim. It passed alone 3
  times out of 3, and failed the same way on `HEAD`, 1 time out of 8 under load.
  The test's race is older than this card and was left as it is.
- The simulators' `test_aSeparateProducerThatDidNotOptInIsNotJoined`: "The
  separate producer exited before it was serving". The suite passed alone, and
  `tools/simulators` is unchanged.

### Real session

`run-separated-session.ps1` with its defaults, the real builds and `S-N-002-04`,
driven by a script, without Slicer: both windows opened and showed their result;
UC2's map had the recorded SHA-256; UC1's window showed the mark during the next
run; closing UC2's window left UC1 computing; ending the session during a UC1 run
left no process, lock, cube or listening port. UC1 took 10.1 and 6.7 s, on
battery. The direct runs without a window, made just after, took 4.2 to 6.7 s, so
the laptop was slow with or without the window. The windows opened too small and
were given a larger opening size after this run.

## Review findings

Working-tree review, 2026-12-24, before manual verification. Keep the task active.

1. **Dropped cubes are invisible in both windows.** With the UC1 fixture, I
   completed one run, then sent a 109-band cube missing band 3. The console
   reported the missing band. The window still said the first run had finished
   and it was waiting, with no previous-result mark. In `worker.py:412-419`,
   refusals and drops go only to the report. Surface the failed reception and
   its reason, keeping the image's own origin. Test the order when a poll
   includes both a drop and a completed cube, and when a prior run ends later.
2. **Some startup failures bypass the window.** With a staged fake build and
   an existing file as `--work-root`, I got an uncaught `FileExistsError`.
   Folder creation and lock-file opening in `worker.py:112-114` can raise
   before the lock error handler. Translate those errors into a startup
   refusal with the path and reason. Check that the window stays until closed
   and exits with code 1.
3. **UC2's positional decoder changed meaning.** In `uc2.py:88-91` the former
   fourth argument now receives events. Keep `decodePng` fourth and pass
   `onEvent` by keyword. Test a positional decoder with a real worker event.
4. **Reruns can wait silently.** In `window.py:145-171`, an automatic run and
   a queued rerun with the same capture ID compare equal. Track the running
   work ID when deciding whether to show a waiting rerun. Test distinct work
   IDs for one capture and a failed second run.
5. **The paint test assumes 100% scaling.** With `QT_SCALE_FACTOR=1.25`,
   `test_cornersKeepTheirPlaceOnScreen` fails at `test_windows.py:133` on
   the 1.0 assertion. Convert the crop to physical pixels and check colours
   at both scales.

### Response to the findings

2026-12-24, the same day. All five were correct and are fixed. The reviewer has not
checked the fixes.

1. The window is told of each refused or dropped cube, with the reason. The image is
   marked as previous, keeps its own origin, and stays marked if an older run ends
   later. When one poll holds both a cube and a loss, they are told in the order they
   came. A refused STRING is a status, not a cube, and marks nothing. If the
   distributor, on a new connection, offers again the work already on screen, the
   mark goes and nothing runs. Tests: `test_lostCubeIsShownUntilAWholeOneArrives`,
   `test_cubeThatWasNotReceivedMarksTheImageAsPrevious`,
   `test_olderRunEndingAfterALostCubeIsPrevious`, `test_onePollTellsWhatCameLastLast`.
2. A work root or lock file that cannot be made or opened is a startup refusal with
   its path and reason. A `--listen-host` that is not this computer's escaped in the
   same way and is fixed too. `test_failedStartIsShown` has the three cases, and
   checks that the window stays until closed and that the exit code is 1.
3. `decodePng` is the fourth argument again, and `onEvent` is given by keyword only,
   in UC1 too. Test: `test_decoderIsStillTheFourthArgument`.
4. The run in progress and the waiting cube are compared by work ID. A rerun shows
   "It is waiting to run again." Test: `test_rerunOfOneCaptureIsAnotherRun`.
5. The paint test crops in the screen's pixels, and
   `test_cornersKeepTheirPlaceAtEachScreenScale` runs it at 100% and 125%.

Ten defects were put back in a scratch copy, one at a time, and each made its test
fail. For finding 5 the image was mirrored.

After the fixes, all with exit code 0: `run-python-quality.ps1`; `test_windows` 20 OK;
`test_uc1` 22; `test_uc2` 32; `test_distributor` 20; `test_capture_rule` 17; the
simulators 77, alone; `check_uc1_process.py` and `check_uc2_process.py` with the real
builds. `WindowTest` and `BothAppsTest` also passed with `QT_SCALE_FACTOR=1.25`. The Slicer tests were not run again: nothing they load
changed. The real session with both windows was not repeated.

### Second working-tree review, 2026-12-24

The five original regression cases passed. The five processing suites ran
together (111 tests, exit 0), including the scaled paint test, the positional
decoder test and the session shutdown cases. The following probes used test
fixtures and offscreen Qt. Manual comparison in Slicer remains pending.

1. **Check capture identity before removing the previous-result mark.**
   I finished capture A and offered a different capture B with A's work ID.
   The worker logged a replay and the window kept A marked as current.
   This violates the sender's fresh-ID rule, but the window has both IDs
   available. In `worker.py:475` and `window.py:149,200`, distinguish a
   replay of the same pair from a conflicting pair. Refuse the conflict,
   mark A previous and show the reason. Keep the genuine replay test.
2. **Preserve the order of multiple losses.** In one reader poll I sent a
   complete cube, a cube missing band 2 and a refused first band from a
   different device. `worker.py:442-459` emitted the device refusal before
   the earlier drop. The window kept only the missing-band reason. Preserve
   arrival order or show both reasons together. Test the reverse order too.
3. **Keep the result and status on screen.** A sender detail with a 120-character
   word forced the UC1 window to a minimum width of 1462 on an 800-pixel
   screen. The opening size limit does not constrain the labels afterward.
   Allow wrapping within long tokens, keeping the complete origin and status
   readable. Check the geometry after a result and a failure at both scales.
4. **Distinguish a stopped reader from a missing distributor.** With a
   90-character single DNS label the reader ended with a UnicodeError, but
   the app reported ready and kept saying it was retrying. Port 65536 also
   passed argument parsing. Validate the endpoint before starting and
   surface an unexpected reader exit in the window. Keep retrying for a
   valid address with the distributor offline.
5. **Use accurate wording for a rerun.** A failed second work ID on capture A
   showed A's first result with "not from the newest cube". Both runs use
   the same cube. Keep the mark and use "Previous run of this capture"
   when the IDs show that only the run changed.

### Response to the second review

2026-12-24. All five were correct and are fixed. The reviewer has not checked the
fixes.

1. The worker keeps the capture ID of each work ID it has taken. The same pair again
   is a replay, as before. A work ID that comes with another capture is refused: it
   is not run, the image is marked as previous, and the reason names both captures.
   Test: `test_workIdOfAnotherCaptureIsNotAReplay`, which also sends the genuine
   replay.
2. The reader gives refusals and drops in two lists, and which came last is not known
   from them. When one poll has both after its last whole cube, the last of each is
   shown together. `SLIAFlowReceivedCube.py`, outside this card's files, did not
   change. Test: `test_onePollTellsWhatCameLastLast`, in both orders.
3. The origin and the status also wrap inside long words. A long text without long
   words was cut off on a low screen as well, so both are now in an area that scrolls
   only when they do not fit. `test_uc2WindowHasNoControl` now looks at the controls
   that can be seen, because that area holds a scroll bar that is hidden until needed.
   Test: `test_longWordsStayOnTheScreen`, at 100% and 125% through
   `test_windowsAtEachScreenScale` (before, `test_cornersKeepTheirPlaceAtEachScreenScale`).
4. An empty or malformed distributor host, or a port that is not from 1 to 65535, is a
   startup refusal, in the console too. If the reading ends by itself, the window and
   Slicer are told that no new cube will be received and that the app must be started
   again. A valid address with no distributor is still tried again. Tests:
   `test_failedStartIsShown`, `test_readerThatEndsByItselfIsShown`.
5. The mark is "PREVIOUS RUN of this capture" when the newest cube is the same capture
   with another work ID. Test: `test_rerunOfOneCaptureIsAnotherRun`.

Eight defects were put back in scratch copies, one at a time, and each made its test
fail.

After the fixes, all with exit code 0: `run-python-quality.ps1`; `test_windows` 23 OK;
`test_uc1` 22; `test_uc2` 32; `test_distributor` 20; `test_capture_rule` 17; the
simulators 77, alone; `check_uc1_process.py` and `check_uc2_process.py` with the real
builds. The Slicer tests and the real session with both windows were not repeated.

### Final working-tree review, 2026-12-24

The five second-review cases passed, including genuine replay after an ID
conflict, the rerun mark, reader failure, text wrapping and the mixed losses
in the existing tests. No new case of an old image marked current was found.

- **A refusal can still disappear (worker.py, lines 490-516).** In one reader
  poll, send a complete three-band cube, an IMAGE from device Other, then
  bands 1 and 3 of another cube. The last event reports only missing band 2.
  The last accepted band numbered 3 belonged to the incomplete cube, so the
  refusal went before the completed cube and its reason was cleared. The
  previous-result mark is correct. The reverse order shows both reasons.
  Check both reasons in both orders in test_onePollTellsWhatCameLastLast.
  Use the actual completion boundary, or retain both reasons when ambiguous.
- **Long sender details can hide a new status (window.py, lines 171-172 and
  262-274).** Offscreen at 540 x 520, with "example data " repeated 100
  times as the fixture detail, the status started 494 pixels down a 208-pixel
  viewport. Scrolling to the end left the next result's data origin above
  the viewport. Keep a compact origin, capture ID and current state visible,
  letting only the extended text scroll. Check the mapped positions against
  the viewport. QLabel.isVisible() includes labels outside the viewport.
- **The existing forced-exit test is still intermittent.** The five processing
  suites ran together (114 tests, 113 passed, exit 1). The session found no
  remaining lock after UC1 reported its child's exit. The test waited for
  "it is deleted" and timed out. test_sessionGoesOnWithoutAUc1ThatDied passed
  immediately alone (exit 0). For deterministic recovery coverage, arrange
  for a lock to be left before testing reclamation. This case uses the
  console worker. All 23 window tests passed.

The owner manual verification table is still open. No task transition.

### Response to the final working-tree review

2026-12-24. Both display findings were correct and are fixed. The reviewer has not
checked the fixes.

1. The worker now finds the message that completed the cube: it takes the bands of
   the cube being received and of the dropped cubes off the end of the poll. Both
   reasons are shown in both orders. If more than one place is possible, both reasons
   are kept. The old rule had a worse case that the review did not name: a whole
   cube, a refusal, then part of a cube with more bands, in one poll, left the image
   unmarked. That is fixed and tested too. Test: `test_onePollTellsWhatCameLastLast`,
   with nine more cases.
2. The origin, the capture ID and the status are always on screen, each text cut at
   120 characters. A longer text is whole in a details area below, at most 96 pixels
   high, the only part that scrolls. The window cannot be made lower than its texts
   need, and the image's minimum height went from 240 to 160 pixels to leave room.
   Test: `test_longTextsLeaveTheStateOnTheScreen` (replaces
   `test_longWordsStayOnTheScreen`), at the opening size and at 540 x 520, scrolled to
   the top and to the end, at 100% and 125%. `visibleText` now counts only labels that
   are whole inside the window and the viewport, in every window test.
3. The intermittent forced-exit test, `test_sessionGoesOnWithoutAUc1ThatDied`, was not
   changed. It passed in this round's parallel run, which does not show it is fixed.

The reader's end now reads "No new cube will be received: start UC1 again. ...", so
that a cut text keeps what to do.

Nine defects were put back in scratch copies, one at a time, and each made its test
fail; two did only after two cases were added.

After the fixes, all with exit code 0: `run-python-quality.ps1`; `test_windows` 23 OK;
`test_uc1` 22; `test_uc2` 32; `test_distributor` 20; `test_capture_rule` 17; the
simulators 77, alone; `check_uc1_process.py` and `check_uc2_process.py` with the real
builds. The Slicer tests and the real session with both windows were not repeated.

## Human approval

*Closed at the project owner's request on 2026-12-24. The owner wrote "k review is
over" and chose to approve the card as it is, to move it to completed and to commit
it on its branch, without a push.*

Not done: manual verification steps 1 to 7 above, for which no results were given,
and a recheck by the reviewer of the fixes under "Response to the final working-tree
review", which Claude Code made. `test_sessionGoesOnWithoutAUc1ThatDied` can still
fail now and then when the suites run together.
