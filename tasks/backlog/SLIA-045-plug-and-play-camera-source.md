---
id: SLIA-045
title: Plug-and-play live view - the app's LiveView and connected cameras by name, started on their own
status: backlog
branch:
priority: low
depends_on: SLIA-037
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0003, ADR-0004]
---

# SLIA-045 - Plug-and-play live view - the app's LiveView and connected cameras by name, started on their own

## Off the main line

*Priority lowered from high to low on 2026-12-21* at the owner's decision.

- The main line is UC1 and UC2 as separate processes: `SLIA-046`,
  `SLIA-047`, `SLIA-048`, `SLIA-049`, `SLIA-052` and `SLIA-050`, all high
  priority.
- This card does not block them. The app's LiveView goes straight to Slicer
  and stays that way when UC1 and UC2 are separated. The cameras listed by
  Slicer are only for tests on site.
- Start it by naming it, for example before a visit to the hospital.

## Goal

When SLIAFlow opens, the live view starts on its own with no click and no
command: IUMA's app LiveView when the app is sending, otherwise a camera
connected to the computer. Connected cameras are listed by name, and a camera
plugged in or unplugged while SLIAFlow is open appears in or leaves the list
without a restart. Everything is ready for testing on site (hospital, ULPGC)
with whatever cameras are there.

## Context

*Created on 2026-12-10* at the project owner's request, ahead of a meeting
with ULPGC where the cameras to be used are not known yet. *Changed on
2026-12-10* after the owner set the direction:

- The target is app -> Slicer: IUMA's Acquisition App is the live view, and its
  LiveView reaches Slicer over OpenIGTLink, where the algorithms are shown
  (`ADR-0004`). That path is the default.
- Detecting cameras in IUMA's app is not this project's job.
- Slicer still lists and opens the cameras connected to the computer, for tests
  on site: the owner will go to the hospital where the cameras are, and wants
  everything ready to work there.

What exists and what was checked:

- Today the live source is a choice of two (`LIVE_SOURCES`: "Laptop camera",
  "LiveView from the app"). The laptop camera is opened by number
  (`cameraIndexSpinBox`, parameter `cameraIndex`, 0-99) with OpenCV, trying
  MSMF, then DSHOW, then the default backend (`SLIAFlowLogic.startCamera`).
  The operator presses Start. LiveView from the app also needs Connect in the
  Connections panel (`SLIA-035` made Connect manual; `SLIA-037` shows LiveView
  in the live pane). OpenCV is installed from the panel
  (`opencv-python-headless==5.0.0.93`) and needs a Slicer restart.
- **Checked on 2026-12-09:** this laptop's Slicer build wraps QtMultimedia
  (`PythonQt_Wrap_Qtmultimedia=1`). `qt.QCameraInfo.availableCameras()` run in
  `Slicer.exe` returned the laptop webcam, `BisonCam,NB Pro`, with its
  DirectShow device path. It needs no OpenCV.
  `QCameraInfo.deviceName()` is that device path; `description()` is the
  name shown, and two cameras of the same model share it.
- **Not checked:** whether QCameraInfo's order matches OpenCV's DSHOW (or MSMF)
  index when two or more cameras are connected, or after cameras are unplugged
  and plugged into other ports.
- `startCamera` tries the same number on MSMF, then DSHOW, then the default
  backend. MSMF and DSHOW need not number cameras the same way, so a number
  resolved for one backend can open another camera on the next one.
- Today the connection settings are disabled while the connectors are
  running (`_refreshConnections`). `SLIA-035` measured stopping a connector
  that is trying to reach a host with nothing listening at 1.0 to 2.1 s each.
- Capture saves a PNG of the live frame (`saveSnapshot`).
- Which cameras Slicer can list: ordinary USB (UVC) and other DirectShow
  cameras are listed. Thorlabs TSI scientific cameras, which IUMA's system
  uses, are not DirectShow devices. IUMA's app holds them while it runs, so
  they reach SLIAFlow through its LiveView (18944). Industrial cameras (GigE,
  Basler, FLIR) need their maker's SDK.
- LiveView frames may be as large as 4096 x 3000 (`SLIA-037` Risks).
  `SLIA-037`'s manual step 6, with the real app and its cameras, is still open.
- In IUMA's refactored app (`refactoring_merge&plotimage`, 8b2774f),
  OpenIGTLink is off (`enableOpenIGTLink = false` in `AppInit.cpp`) and the
  port key is `PORT`. The installed app (2026-09-21, `main` era) sends. This
  card needs nothing from the refactored app.

## Requirements

### 1. One source list, filled from what is connected

- The source selector lists "LiveView from the app" first, then each connected
  camera by its QCameraInfo description. The camera-number spin box and the
  `cameraIndex` parameter are removed, with their tests (no dead code).
- The list is refreshed while SLIAFlow is shown and no Capture runs: on a
  timer of a few seconds and when the selector is opened. A camera unplugged
  while it is live stops the live view, and the panel says which camera was
  lost.
- A camera is identified by its device path (`QCameraInfo.deviceName()`),
  not by its description or its place in the list. The description is only
  the label. Two cameras with the same description are told apart in the list
  (for example `name (2)`), and the last source used is remembered by its
  device path.

### 2. The chosen camera opens the right device

- A camera chosen in the list opens that device in OpenCV. Check at
  specification, with two cameras connected, how a device path maps to an
  OpenCV device: QCameraInfo's order against DSHOW's numbering, or another
  way. The check covers two cameras of the same model too, after one is
  unplugged and plugged in again, in the same port and in another, after their
  ports are swapped, and after the module is reopened.
  If no mapping is reliable, the card goes back to the owner before
  implementation.
- **This check is a gate.** It needs two cameras of the same model on the desk.
  Implementation of this requirement does not start until each step above has
  been tried with them and each device path opened its own camera every time.
  Two different models do not replace it. Without two equal cameras, the card
  goes back to the owner.
- The camera is opened only with the backend the mapping was made for. The
  same number is not tried on another backend, so that it cannot open a
  different camera.
- A camera that is listed but cannot be opened (held by another program) or
  sends no frame within a few seconds is reported by name. The live view does
  not hang, and the panel stays usable.

### 3. SLIAFlow connects to the app on its own

- When SLIAFlow is shown, it connects to the configured ports without Connect.
  If nothing answers, it keeps retrying quietly and the panel says it is
  waiting for the app. Connecting is outgoing, to the configured host; nothing
  listens.
- Disconnect in the Connections panel stays, and it also stops the retries.
  After the operator disconnects, it does not connect again until Connect is
  pressed or the application is relaunched. Switching modules, Reload and
  closing or opening a scene preserve the explicit Disconnect for the
  current application session.
- The host and ports can be corrected on site while the panel is retrying,
  either by editing them while it retries or after Disconnect, as chosen at
  specification. Reconnecting to the corrected host creates no duplicate
  connector, and does not restart a connector the operator disconnected.
- In the built application, started with a host nothing answers on,
  Disconnect, Reload and scene close are each timed. If stopping the retries
  takes `SLIA-035`'s 1.0 to 2.1 s per connector, the panel says it is
  stopping and the window keeps responding. Set the response-time limit at
  specification. While shutdown is pending, verify that an independent UI
  action, such as opening Help, responds within that limit.
- Check at specification why `SLIA-035` made Connect manual, and that
  connecting on open breaks none of its acceptance criteria (scene close,
  Reload, application quit, connectors kept listed across modules, a connector
  started in OpenIGTLinkIF). If one conflicts, the card goes back to the owner.

### 4. The live view starts on its own

When SLIAFlow is shown with nothing live and no Capture running:

1. if IUMA's app LiveView is delivering frames, it is shown;
2. otherwise the source used last, if it is connected (remembered by device
   path in Slicer's settings, not in the scene);
3. otherwise the only connected camera;
4. otherwise nothing starts, and the panel says it is waiting for the app or a
   camera.

Steps 2 and 3 wait a short grace period after SLIAFlow is shown (its length
set at specification), so that the app's first frame wins over a camera
started a moment earlier.

Expected behaviour in each case:

| Case | Live view | Connections | Panel |
| --- | --- | --- | --- |
| App connected, first frame not yet arrived | Nothing starts during the grace period, then steps 2-4 | Kept | "Waiting for the app's first frame" |
| App's LiveView starts while a camera is live | Camera stays | Kept | Offers to switch to LiveView; does not switch by itself |
| App connected, but no valid frame arrives (stopped, or refused as today) | Last frame stays, marked stale as `SLIA-037` does; resumes on its own when frames return | Kept | Says why; offers a camera, does not start one |
| Operator presses Stop | Stops; nothing starts again until a source is chosen or Start is pressed | Untouched | Says it was stopped |
| Operator returns to the module, reloads it, or opens a new scene after Stop or Disconnect | A view stopped explicitly stays stopped until the operator chooses a source or presses Start | An explicit Disconnect remains in effect | Shows the applicable stopped or disconnected state |
| Operator presses Disconnect | App LiveView stops (a camera that is live goes on) | Connectors and retries stop until Connect or application relaunch | Says it is disconnected |
| Operator presses Disconnect during Capture | The run keeps its frozen frame and cube; any live-view change waits until it finishes | Stop the connectors and retries once the run finishes | Says Disconnect is pending while Capture runs |
| A local camera is unplugged and returns | While absent, stop its view. When it returns, list it; opening it again requires an explicit selection or Start | Untouched | Names the lost camera and makes its return visible in the list |
| Source lost during Capture | The frozen frame and the cube of that run stay the ones captured; Capture ends normally | Unchanged until Capture ends | The loss is shown when Capture ends, and any change of source happens then |

- A Capture running is never interrupted.

### 5. Camera support missing

- Without OpenCV, the cameras are still listed, because QCameraInfo needs no
  OpenCV. Choosing one says that camera support must be installed, and shows
  the install button.
- Check at specification whether the built application can ship OpenCV, so
  that nothing has to be installed on site. Verify on a clean installation
  with a clean Slicer profile and the network unavailable. If camera support
  is prepared separately, document the offline installation steps and test
  them from that same clean starting point.

### 6. Documents

- The module README.
- `camera_setup.md`: which cameras Slicer lists and which come through the
  app, and a short on-site checklist (what to plug, what to look for). The
  checklist says that cameras are pointed at an authorised test target, with
  no patient and no patient data in view, because Capture saves a PNG of the
  frame (`.ai/policies/medical-data-policy.md`).
- `openigtlink_setup.md`.
- The roadmap's description of the live source.

## Out of scope

- Camera detection or any other change to IUMA's app.
- Turning OpenIGTLink back on in the refactored app.
- Opening Thorlabs, GigE or other non-DirectShow cameras directly from Slicer
  (their SDKs). They come through IUMA's app.
- Camera settings (resolution, exposure). The size stays
  `CAMERA_WIDTH_PX` x `CAMERA_HEIGHT_PX`.
- The Stereoscopic port (18945) and the HS cube port (18946), beyond
  connecting them as today.
- Downscaling large LiveView frames.

## Files allowed

Proposed; confirmed at specification.

- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowWidget.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowLogic.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowConnections.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowParameterNode.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowTest.py`
- `extensions/SLIAFlow/SLIAFlow/Resources/UI/SLIAFlow.ui`
- `extensions/SLIAFlow/README.md`
- `docs/development/camera_setup.md`, `openigtlink_setup.md`
- `docs/architecture/SLIAFLOW_IMPLEMENTATION_ROADMAP.md`
- `scripts/development/build-sliaflow.ps1`, only if requirement 5 ships
  OpenCV

## Relevant skills and references

- Slicer skill:
  - PythonQt's QtMultimedia wrapping (`QCameraInfo`);
  - OpenIGTLinkIF connectors;
  - Slicer settings (`qt.QSettings`);
  - timers in a module widget.
- Related cards:
  - `SLIA-005` (laptop camera);
  - `SLIA-026` (camera in the built app);
  - `SLIA-035` (Connections panel);
  - `SLIA-037` (app LiveView in the live pane).
- `ADR-0004`.

## Implementation plan

To be written at specification.

## Acceptance criteria

To be written at specification. At least:

1. With the webcam connected, the selector lists "LiveView from the app" and
   the webcam by name. No camera number appears anywhere.
2. A USB camera plugged in while SLIAFlow is open appears within the refresh
   time. Unplugged while live, the live view stops with a message naming it.
3. Opening SLIAFlow with the stand-in sending LiveView shows LiveView with no
   click, including when its first frame arrives within the grace period.
4. Opening SLIAFlow with nothing sending and only the webcam connected starts
   the webcam with no click. Starting the stand-in then offers LiveView
   without cutting the webcam.
5. After Stop, nothing starts again by itself; the connections are untouched.
6. After Disconnect, nothing connects again by itself; a live camera goes on.
7. Each case in requirement 4's table behaves as stated, including a source
   lost during Capture, Disconnect during Capture and the return of a
   previously unplugged camera.
8. With two cameras connected, including two of the same model after unplug,
   replug, port swap and reopen, each entry opens its own device.
9. A camera held by another program, or one that sends no frame, is reported
   by name without hanging the panel.
10. Started with a host nothing answers on, the built application stops the
    retries on Disconnect, Reload and scene close, meets the UI response
    limit in requirement 3, and permits reconnecting to a corrected host
    with no duplicate connector.
11. `SLIA-035`'s lifecycle checks still pass (scene close, Reload, quit).
12. On a clean installation and profile, cameras work using the packaged
    support or the documented offline preparation in requirement 5.
13. The behaviour of LiveView, source selection and recovery is verified
    independently of a successful UC1/UC2 run. The separate end-to-end
    Capture check uses a cube that meets the current input contract.

## Test plan

To be written at specification. Proposed:

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | A test with a fake camera list | automated |
| 2 | A test where the fake list changes; manual step with a USB camera | automated, manual |
| 3 | Stand-in sends its first frame during the grace period | automated, manual |
| 4 | Single-camera startup followed by a late stand-in | automated, manual |
| 5 | Test Stop and subsequent source selection or Start | automated |
| 6 | Test Disconnect, camera continuity and explicit reconnect | automated |
| 7 | One test per row of the table, with a fake source and a fake Capture | automated |
| 8 | Manual step with two cameras | manual |
| 9 | A test with a fake camera that fails to open or sends nothing; manual step with the webcam held by another program | automated, manual |
| 10 | Manual step on the built application, timed | manual |
| 11 | `SLIA-035`'s existing tests | automated |
| 12 | Manual step on a clean installation and profile with the network unavailable | manual |
| 13 | Manual checks for LiveView and a separate Capture with a compatible cube | manual |

## Manual verification

To be written at specification, on the built application on this laptop:

- the webcam alone;
- a second USB camera plugged in and out;
- the stand-in sending LiveView on 18944, started before and after SLIAFlow
  opens, stopped and restarted;
- Stop and Disconnect followed by module re-entry, Reload or a new scene;
- the timed unreachable-host checks and the offline camera setup;
- a separate Capture with a compatible cube from the stand-in, recording
  whether both algorithm outputs appear;
- the same with IUMA's real app and its cameras, when they are available
  (`SLIA-037` manual step 6).

The completion report separates what the stand-in and this laptop's cameras
verified from what stays open until IUMA's real app and the site's cameras are
tried: the real app's frame sizes and rate, the Thorlabs cameras through
LiveView, and the site's network and host.

## Risks

- If no reliable name-to-device mapping exists in OpenCV on Windows,
  requirement 2 needs another way to read frames (QtMultimedia's own camera,
  for example), which is a larger change.
- Retrying a connection while the app is not running must not slow the Slicer
  window. `SLIA-035` measured the no-sender retry, and that measurement is
  repeated.
- A camera that starts on its own may surprise the operator. Requirement 4
  respects Stop and says on the panel what started.
- If the refactored app replaces the installed app before IUMA turns
  OpenIGTLink back on, SLIAFlow shows "waiting for the app" for LiveView.
  This is raised with IUMA, not solved here.
- Two USB cameras of the same model have to be found, for the gate of
  requirement 2 and for the manual test.

## Documentation impact

Requirement 6.

## Completion evidence

## Review findings

## Human approval
