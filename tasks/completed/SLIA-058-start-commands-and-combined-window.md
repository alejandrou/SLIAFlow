---
id: SLIA-058
title: Short start commands, and one window with the live view, UC1 and UC2
status: completed
branch: feature/SLIA-058-start-commands-and-combined-window
priority: high
depends_on: SLIA-057
required_skills: []
optional_tools: []
related_adrs: [ADR-0004, ADR-0008, ADR-0009]
---

# SLIA-058 - Short start commands, and one window with the live view, UC1 and UC2

## Goal

One short command starts UC1, UC2 or everything. "Everything" is one window outside
Slicer with the live view, UC1 and UC2 together, as Slicer's view has them today.

## Context

*Created on 2026-12-24* at the project owner's request, when `SLIA-057` was closed.

**Decided by the owner on 2026-12-24:**

1. Slicer and the combined window can both show the live view at once, through a relay.
   That is `ADR-0009`, which the owner accepted the same day when starting this card.
2. The commands are typed in a terminal, from the project folder.
3. The separate UC1 and UC2 windows stay. The combined window is a third choice.

**What exists today:** `run-separated-session.ps1` starts the stand-in, the
distributor and both windows, and stops them cleanly. `window.py` holds the image
view, the marks and the status of one algorithm.

## Requirements

### 1. The commands

| Command | Opens |
| --- | --- |
| `uc1_start` | The UC1 window |
| `uc2_start` | The UC2 window |
| `stratum_start` | The combined window |

- Each one also starts what its window needs in the background: the distributor and
  the relay, so that Slicer's LiveView port is the same with all three commands.
- *Changed by the owner on 2026-12-28:* the source is IUMA's app, and only what is sent
  from it is computed. The stand-in runs only with `-StandIn`, or with `-Cube`, which
  chooses its capture. Before, it ran unless `-RealApp` was given.
- If a session is already running, `uc1_start` or `uc2_start` adds its window to it. If
  that algorithm already has a window, the command says so and starts nothing.
- The background parts stop with the last window. Closing one window leaves the other
  working.
- The command files are in the project's root folder. PowerShell runs a command from
  the current folder only as `.\uc1_start`. The plain `uc1_start` needs the folder on
  the user's path, which is a change to the computer: an optional step that the owner
  runs, never done by a command on its own.

### 2. The relay

As `ADR-0009` says: one client of the app's LiveView, two viewers, newest frame only,
frames unchanged.

### 3. The combined window

- Three panels in one window: live view, UC1 with its selector, and UC2. Each keeps
  its own origin, status and "previous" mark.
- The live view says when no frame is arriving, and never shows an old frame as live.
- One panel failing, or waiting, does not stop the others.
- The notice "Prototype only - not clinically validated" is always visible.
- Closing it stops UC1 and UC2 cleanly, as their own windows do today.

## Out of scope

- The stereo view and the HS cube view in the combined window.
- Buttons to capture, load, save or configure.
- Changes to Slicer's code, to UC1 or to UC2.
- An `.exe` or an installer. A second computer (`SLIA-053`).

## Files allowed

Confirmed at specification, 2026-12-24.

- `uc1_start.cmd`, `uc2_start.cmd`, `stratum_start.cmd` (new, root folder)
- `scripts/development/run-separated-session.ps1`
- `tools/processing/stratum_processing/`: `window.py`, `uc1_app.py`, `uc2_app.py`,
  `worker.py`, `links.py`, `protocol.py`, and new modules: `live_view.py`,
  `live_relay.py`, `stratum_app.py`
- `tools/processing/measure_live_relay.py` (new)
- `tools/processing/tests/`, `tools/processing/README.md`
- `docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md`
- `docs/architecture/SLIAFLOW_IMPLEMENTATION_ROADMAP.md`
- `docs/architecture/decisions/ADR-0008-uc1-and-uc2-as-separate-processes.md`: its
  front matter and status only
- `docs/architecture/decisions/ADR-0009-live-view-relay-and-one-window.md`
- `docs/development/openigtlink_setup.md`

## Relevant skills and references

- `ADR-0008`, `ADR-0009`, `docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md`
- `docs/hardware/acquisition_app_and_hardware.md`, section 4: the app's streams
- `SLIA-057`: the windows and how they stop

## Implementation plan

1. The commands and the shared session, with today's two windows.
2. The relay, its tests, and a measurement with full-size frames.
3. The combined window.
4. The contract, the README and the roadmap.

## Acceptance criteria

1. Each command opens its window and shows a result, with nothing else to start.
2. A second command joins the running session, and closing one window leaves the other
   working. After the last one closes, no process or build lock is left.
3. Slicer and the combined window show the live view at the same time, with the same
   pixels, and a stalled viewer does not delay the other.
4. The combined window shows the live view, UC1 and UC2 with their origins, states and
   marks. An old frame is never shown as live, nor an old result as current.
5. One panel failing does not stop the others.

## Test plan

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `StartCommandTest`, `StartSessionTest` (both tests); manual steps 1 and 2 | automated, manual |
| 2 | `test_aSecondCommandJoinsAndTheLastWindowEndsTheSession`; manual step 3 | automated, manual |
| 3 | `RelayTest` (eight tests), `test_theThreePanelsWorkTogetherAndSlicerStillGetsAll`; manual step 4 | automated, manual |
| 4 | `LivePanelTest`, `RelayTokenTest`, `StratumWindowTest`, `test_theThreePanelsWorkTogetherAndSlicerStillGetsAll`, `test_aPictureHeldUpOnItsWayIsNotLive`; manual step 4 | automated, manual |
| 5 | `test_onePanelFailingDoesNotStopTheOthers`, `test_theCombinedWindowIsASession` (relay killed), `test_aHeldRelayPortIsSaidAndNotRead`; manual step 5 | automated, manual |

The tests are in `test_live_relay.py` and `test_stratum.py`.

## Manual verification

| # | Action | Expected observation | Result |
| --- | --- | --- | --- |
| 1 | Run `.\uc1_start -StandIn`, wait for a result, close the window. The same with `.\uc2_start -StandIn` | Each window opens and shows its result; closing it ends everything | |
| 2 | Run `.\stratum_start -StandIn` | One window with the live view, UC1 and UC2 | |
| 3 | Close it. Run `.\uc1_start -StandIn`, then `.\uc2_start` in another terminal; close UC1 | UC2 goes on and shows its result | |
| 4 | Run `.\stratum_start -StandIn` with Slicer connected, its LiveView port at 18957 | Both show the live view and the same results | |
| 5 | Run `.\stratum_start` with IUMA's app open. Wait, then Load HS Cube (a `raw_data.hdr`) and Send Capture | Nothing arrives until Send Capture; then UC1 and UC2 receive that cube and say why they refuse it | Passed, owner, 2026-12-28 |

## Risks

- Full-size live frames may be too much for this computer while UC1 and UC2 run. Step 2
  measures it before the window is built.
- Sharing one session between terminals is new for `run-separated-session.ps1`, which
  today owns everything it starts.

## Documentation impact

`tools/processing/README.md`, the processing contract, the roadmap and
`docs/development/openigtlink_setup.md`.

## Completion evidence

Implementation and automated tests, 2026-12-24, by Claude Code. Manual verification,
review and approval are not done.

**How it was built.** `run-separated-session.ps1 -Start` holds one session. A second
command leaves a request in `build\session`, and the running session opens the window,
so one session owns every process and lock. `window.py` is split into a panel, a run
and an app, which the separate windows and `stratum_app.py` share. The relay sends with
`links.ConsumerLink`, whose one waiting place already keeps only the newest.

| Check | Result |
| --- | --- |
| `run-python-quality.ps1` | exit 0 |
| Processing tests: `test_windows` 23, `test_uc1` 22, `test_uc2` 32, `test_distributor` 20, `test_capture_rule` 17, `test_live_relay` 9, `test_stratum` 15 | 138, OK |
| Simulator tests | 77, OK |
| `check_uc1_process.py`, `check_uc2_process.py`, real builds | exit 0, passed |
| Ten defects put back in scratch copies, one at a time | each made its test fail; one only after a check was added |
| `measure_live_relay.py`, 4096 x 3000 at 10 a second | both viewers 10.0 a second, none skipped |
| `stratum_start.cmd`, real window and builds, the stand-in's S-N-002-04, a client in Slicer's place on 18954, 18956 and 18957 | five UC1 images and one UC2 map of one capture, LiveView 10.0 a second; after closing the window: exit 0 in 0.9 s, no process and no build lock left |
| The same session with live frames of 4096 x 3000 | LiveView 10.0 a second, longest gap 0.23 s; UC1's result 42 s after the start instead of 34 s (one run each) |

Not done: Slicer itself with the relay (nothing under `extensions/` changed, and the
Slicer tests were not run); IUMA's app with the relay; `uc1_start.cmd` and
`uc2_start.cmd` with the real builds (the session tests use the same script with fake
programs).

**To know.** While IUMA's app captures it sends no live view, so the panel is marked
`NOT LIVE` then. `test_sessionGoesOnWithoutAUc1ThatDied`, intermittent since before
`SLIA-057`, passed here and was not changed.

## Review findings

First review, 2026-12-24: kept active, three findings. All were confirmed in the code and
corrected the same day. The second review found that they held.

| Finding | Correction |
| --- | --- |
| High: after a quick reconnection the last frame was `Live` again | Each frame belongs to a connection, one not shown yet is dropped when that connection ends, and only a valid frame of the present connection is live |
| High: with the relay's port held, another sender's picture was shown as the app's | The session gives the relay and the window one token, which the relay sends first; the window reads nothing from a sender without it, also if the relay ends later. The session waits for the relay before opening the window, and the panel says why it could not start, while UC1 and UC2 go on |
| Medium: lines of UC1 and UC2 could mix | `worker.PrefixedLines` holds each thread's text until its line is whole and writes the line in one step, for every process that uses it |

Checked after the corrections: the quality check, the 138 processing tests, the 77
simulator tests, both `check_uc*_process.py` with the real builds, and
`measure_live_relay.py` (9.9 a second to both viewers, none skipped). Seven defects were
put back in scratch copies, the old line writer among them, and a test failed for each.
`stratum_start.cmd` with the real window and builds ran twice: normally, with LiveView
at 10.0 a second in Slicer's place, and with port 18958 held by another program, which
the window did not connect to. UC1 and UC2 finished in both, and nothing was left running.

**To know.** Slicer does not check the token, as its code is out of scope. If another
program holds 18957, Slicer would show that program's picture; the session's warning says
that it is not from this session.

Second review, 2026-12-24: kept active, two findings. Both were reproduced and corrected
the same day; the corrections have not been reviewed.

| Finding | Correction |
| --- | --- |
| High: a frame held up on its way was `Live` when its last byte came | A frame's time is that of its first byte. The relay leaves out a frame that is 2 seconds old, also one that waited behind a slow viewer, and tells the window the age of each one it sends, so the 2 seconds count from the app to the screen |
| High: the combined test run crashed inside Qt | The tests dropped their windows without destroying them. Python then destroyed them on whichever thread it collected garbage, and doing that while Qt runs on the main thread is an access violation. `test_windows.qtApplication` now destroys each test's Qt objects on the main thread. The app also waits for the live view's thread before it ends |

The cause of the crash was tested: with the same objects and the collection forced on the
main thread nothing failed, and forced on another thread it crashed at the reviewer's
line. With the new teardown the suite passes with every collection forced on another
thread, and crashes again without it. The earlier runs of this card had each test file in
a process of its own, which hid it.

Checked after the corrections: the 142 processing tests in one process, run alone, passed.
The same run beside other test processes had one failure: the stand-in of a distributor
test found its port taken in all three attempts, by one of those processes. The three new
tests of a held-up frame failed before the correction. Four of its parts were taken out,
one at a time, and a test failed for each. `measure_live_relay.py` at 4096 x 3000: 10.0 a
second to both viewers, none skipped. `stratum_start.cmd` with the real window and builds:
five UC1 images, one UC2 map, LiveView at 10.0 a second in Slicer's place, exit 0, nothing
left running. The simulator tests and `check_uc*_process.py` were not repeated, as their
code did not change.

**To know.** Slicer gets no age, as its code is out of scope: a frame held up between the
relay and Slicer still looks new there. How long the app keeps a frame before it sends the
first byte cannot be seen here either.

**Change of 2026-12-28, at the owner's request.** The start commands no longer run the
stand-in unless `-StandIn` or `-Cube` is given. Not reviewed. `test_stratum` 16,
`test_windows` 23 and both `SessionStopTest` 6 passed, and `run-python-quality.ps1` gave
exit 0; the 142 processing tests passed again before the commit. `stratum_start.cmd` ran for 15 seconds with
the real window and IUMA's installed app open: the distributor and the relay connected to
the app, no cube arrived by itself, UC1 and UC2 waited, exit 0. Send Capture was not
pressed. With `-Start uc2 -StandIn` and the real build, S-N-002-04 gave its UC2 map.
`-Cube` was not run.

**Manual step 5, 2026-12-28.** The owner loaded a `raw_data.raw` in IUMA's installed app
with `stratum_start` running, pressed Send Capture, saw both refusals and asked to record
the step as passed. The session's lines agree: one cube of 109 bands of 4096 x 2160
uint16 arrived, was sent whole to UC1 in 26.31 s and to UC2 in 27.61 s, and each refused
it as raw counts that need calibration (`SLIA-051`).

## Human approval

*Closed at the project owner's request on 2026-12-28, who asked to record step 5 as
passed, move the card to completed, commit, push and open a pull request.*

Not done: manual steps 1 to 4, for which no results were given; Slicer itself with the
relay; and a recheck by the reviewer of the corrections to the second review and of the
change of 2026-12-28.
