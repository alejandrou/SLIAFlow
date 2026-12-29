# Processing processes

Processes that `ADR-0008` places outside Slicer. They run under the
repository-root `.venv`, import no `slicer`, and are prototype software, not
clinically validated.

| File | What it is |
| --- | --- |
| `stratum_processing/distributor.py` | The HS cube distributor (`SLIA-047`) |
| `stratum_processing/calibration.py` | The calibration of a raw cube, off unless asked for (`SLIA-051`) |
| `stratum_processing/uc1.py` | The UC1 process (`SLIA-049`) |
| `stratum_processing/uc2.py` | The UC2 process (`SLIA-048`) |
| `stratum_processing/uc1_app.py`, `uc2_app.py` | The UC1 and UC2 apps: those two processes, each with its window (`SLIA-057`) |
| `stratum_processing/window.py` | What both windows share; the only module that needs PySide6 |
| `stratum_processing/worker.py` | What the UC1 and UC2 processes share: work root, queue, statuses, replay, stop, command line |
| `stratum_processing/child_process.py` | Runs one program with a timeout, for the UC1 and UC2 processes |
| `stratum_processing/links.py` | One consumer port: its own socket server, one client at a time |
| `stratum_processing/protocol.py` | Ports, device names, keys and states of the processing contract, version 1.1 |
| `stratum_processing/shared.py` | Loads SLIAFlow's non-Slicer modules and the simulators' transport in place |
| `measure_distributor.py` | The full-size measurement of `SLIA-047` requirement 5 |
| `check_uc1_process.py` | The end-to-end check of `SLIA-049` with the real UC1 build |
| `check_uc2_process.py` | The end-to-end check of `SLIA-048` with the real UC2 build |
| `tests/` | `unittest` tests, run by `tests/run_tests.py` |

The contract is `docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md`. Where this
file and the contract differ, the contract wins.

## Setup

The distributor needs what the simulators need, the UC2 process OpenCV too, to
decode UC2's PNG, and the windows PySide6 (Qt for Python, LGPL-3.0, about 210 MB
installed). The processes without a window run without PySide6:

```powershell
.\.venv\Scripts\python.exe -m pip install -r tools\processing\requirements.txt
```

## The distributor

It is the one client of the app's HS cube port (18946). It reads that port
with SLIAFlow's own reader, `SLIAFlowReceivedCube.HsCubeReader`, so the
distributor and SLIAFlow accept a cube by one rule. Each cube it accepts gets a
new capture ID (`uuid4().hex`), and it sends the cube whole to:

| Port | Consumer |
| --- | --- |
| 18951 | Slicer (SLIAFlow's HS Cube row, with its port set to 18951) |
| 18952 | UC1 |
| 18953 | UC2 |

It sends nothing to the app. It changes neither the pixels nor the origin the
sender declared, except that it can calibrate a raw cube when asked to:
`--references`, `--references-of`, `--crop-samples` and `--band-averaging`, all
four or none, or `--captures` alone, a folder of recorded captures to find the cube
in (`docs/development/calibration.md`). The calibration is ours and provisional.

```powershell
cd tools\processing
..\..\.venv\Scripts\python.exe -m stratum_processing.distributor
```

Every line it prints starts with `[distributor]`. It prints `ready. Press
Ctrl+C to stop.` once its three ports listen, `Cube complete: capture ID ...`
for each cube, and its peak memory when it stops. `--help` lists the options:
other hosts and ports, `--byte-budget-mb`, `--send-timeout` and `--duration`.
The consumer ports listen on 127.0.0.1 unless `--listen-host` says otherwise.

To run it with the stand-in, or against the real app:

```powershell
.\scripts\development\run-separated-session.ps1
.\scripts\development\run-separated-session.ps1 -Cube input\S-N-002-01\S-N-002-01\raw_data.hdr
.\scripts\development\run-separated-session.ps1 -RawCapture input\S-N-005-01\S-N-005-01 -CropSamples 1301 -BandAveraging on
.\scripts\development\run-separated-session.ps1 -RealApp -AppHost <app address>
```

The script also starts the UC1 and UC2 processes, below, after the
distributor, unless `-NoUc1` or `-NoUc2` is given. It labels each process's
lines, and stops them all with Ctrl+C, UC1's and UC2's own runs among them, or
when the stand-in or the distributor exits. If UC1 or UC2 exits by itself, the
session warns, reclaims the build lock its run left, and goes on with the other
one. At the stop, the UC1 and UC2 processes are asked first: the
script closes their standard input, which only the script holds, and waits up
to `-Uc1StopSec` and `-Uc2StopSec` (20 s each) for each to end its run and stop
as on Ctrl+C. One that still runs after its own time is killed then, with what
it started, while the other keeps the rest of its time; the other processes
are killed after both. For each of the two that did not stop cleanly, the script then runs its
`--reclaim-build-lock`, below, for the processes it started.
`-DistributorArguments` passes options to the distributor, such as other ports;
`-Uc1Command` and `-Uc2Command` give the processes' commands and options, and
the tests use them.

### Which bands make a cube

The contract's section 5: bands 1 to N, each the next, on one connection, with
the same cube-level metadata (origin, simulation detail, sender capture ID).
Only band 1 starts a cube. A band that is not the next, a change of form or
metadata, a lost connection or 10 s without a band drops the pending cube, and
the distributor prints which bands it had. So does any message on the app's
port that is refused, other than a STRING, for example one whose CRC does not
match: it may have been a band. Bands after it are dropped until a valid band 1.

A band is refused unless it is an IMAGE named `HsCube` (contract section 3),
with coordinate system code 1 (RAS) or 2 (LPS) and a finite matrix whose
direction and spacing columns span a volume, and with a wavelength, if it
declares one, that is a finite decimal number. A band without a wavelength may
take the workers' 109-band fallback; a malformed one must not, so it is
refused rather than read as none. A declared wavelength is passed on as the
sender wrote it, every digit.

The connection to the app may be silent between messages for as long as it
likes. Once a message has begun, 10 s without a byte closes the connection, and
the distributor connects again: the rest of that message may never come. A
cube whose memory cannot be allocated, even with room in the budget, is
dropped and reported like one over the budget, and the next band 1 tries again.

A complete cube that a newer one replaced before the distributor took it is
reported as dropped too. That happens only with cubes small enough to arrive
within one 10 ms poll of each other.

Known limit: a sender that gives no sender capture ID (the real app today)
cannot be told apart band by band. If capture A stops after band 2 and capture
B goes on from band 3, the bands still look like one cube. The stand-in sends
`SLIAFlow.SenderCaptureId`, so this case is tested with it.

### What each consumer gets

- A consumer that connects late gets the newest cube at once, if one is held.
- Cubes are offered to each consumer in the order they completed. A replay to
  a late consumer, or a `CaptureRequest`, is offered under the same lock as a
  new cube, so it can never replace a newer cube.
- Each consumer gets each cube once. A consumer still being sent cube A when
  cube B is complete gets B next. A newer cube replaces one not yet started,
  and the one it replaced is reported as skipped (`DistributorStatus`, state
  `skipped`).
- UC1 and UC2 may ask for the latest cube again with a `CaptureRequest`. Only
  the latest capture ID is accepted; any other gets `CaptureReply` with state
  `skipped` and a reason naming the capture the distributor holds.
- Free text, such as the simulation detail, is passed on unchanged, including
  text that is not ASCII, which is sent as UTF-8.
- Slicer keeps the cube it holds when the distributor sends it again after a
  reconnection (contract section 10): the same distributor capture ID is not
  received again, so its preview and spectrum stay.
- A consumer that reads nothing for `--send-timeout` seconds (default 10) is
  disconnected, mid-frame if need be, so that it cannot hold the others back.
  The distributor reports that, but not each cube it then missed: a consumer
  that is not connected gets no per-cube report. When it connects again it gets
  the newest cube (contract section 10).

### Memory

The distributor holds at most 3 cubes, and their pixels may take at most the
byte budget, 4 GiB by default (`--byte-budget-mb`). To make room it releases
the oldest cube that is not the newest: a consumer waiting for it is reported
as skipped, and a consumer still being sent it is disconnected. A cube that
does not fit even then is not read into memory, and the distributor says why.

When a cube completes, at most one older cube may still be sent (contract
section 13). If consumers are still being sent two or more older cubes, all
but the newest of them are released, and a consumer being sent one of those is
disconnected. A connection is closed only for the cube it is sending at that
moment, never for the one it moves on to. A release takes effect within
0.25 s, even when the consumer has stopped reading.

These defaults were kept after the measurements below. Raw cubes sent back to
back are the largest case: the distributor held two, 3679 MB, inside 4 GiB,
with a private peak of about 4.4 GB including temporary allocations
(see Measurements).
That leaves little room on this 16 GB laptop, which paged during those runs; on
a computer with less free memory, lower the budget with `--byte-budget-mb`.
A 10 s timeout cut a consumer that had stopped reading without cutting one that
reads at the measured speed.

## The UC1 process

`ADR-0008` runs UC1's tumour classification outside Slicer (`SLIA-049`). The
process is the one client of the distributor's UC1 port (18952), and serves its
status and five images to Slicer on 18954. It runs the same staged build and
the same `SLIAFlowUc1Run` code as Slicer's own run
(`docs/development/uc1_local_build.md`), with the same lock,
`build\uc1\UC1\.uc1-runner.lock`, so the two never run UC1 at once.

```powershell
cd tools\processing
..\..\.venv\Scripts\python.exe -m stratum_processing.uc1
```

Every line it prints starts with `[uc1]`; UC1's own output follows as
`stratum.opt.intermediate.exe: ...`. The options are the UC2 process's, below,
with `--build-root` (`build\uc1\UC1`), `--work-root` (`build\uc1-process`)
and `--timeout` (UC1's run timeout, as in Slicer). What the UC2 process does
with each cube, the queue, the replay to a late Slicer, the stop and the build
lock (`--reclaim-build-lock`, `--lock-owner`) is shared code (`worker.py`), and
holds for this process as written below for UC2. What differs:

- The cube written under `build\uc1-process\received-from-app\` is described
  as SLIAFlow describes a received cube (`SLIAFlowUc1Input`): a cube off IUMA's
  LCTF grid is refused. Under the build lock, the run writes it mapped onto the
  model's 93 bands to `build\uc1\UC1\input\received-from-app\raw.dat`, as an
  in-Slicer run does for its cube, and refuses a cube larger than the size
  measured on the build (`UC1_SIZE_LIMIT`, build `5bbcb0d0c09a48ab`).
- A `Cuda Error` line fails the run, even with exit code 0, and no image is
  sent; so does a missing image.
- A finished run sends `finished`, then its five images, in this order and
  numbered 1 to 5: `pca.bmp`, `svm.bmp`, `knn.bmp`, `kmeans.bmp`,
  `imageRGB.bmp`, each a `UC1Result` image, RGB uint8, top row first, decoded
  as Slicer decodes them. The process prints each image's SHA-256, that of the
  bytes it was decoded from, read once under the build lock.
- The mapped cube and UC1's output folder stay until the next run, as after
  an in-Slicer run.

`check_uc1_process.py` runs `Uc1Run` directly six times on `S-N-002-04`, as
Capture does inside Slicer, then the stand-in, the distributor and the UC1
process with the real build, each in its own process, and reads the result
port as Slicer does. It exits 0 only if: `pca.bmp`, `svm.bmp` and `knn.bmp` have the
SHA-256 recorded on 2026-10-07 in every run; `kmeans.bmp` and `imageRGB.bmp`
are within the limit (twice the largest share of differing pixels among the
ten pairs of the first five direct runs, never under 0.010 % and 0.002 %), and
the sixth direct run is within it; UC1 ran once in the process, on the
distributor's capture ID; its `raw.dat` equals the direct runs'; and the five
images received equal the files it wrote, pixel for pixel, with the hashes it
printed. It also prints the time from the stand-in's last band to the five
images received, and fails if the stand-in never said it had sent every band,
as that time is then missing. It needs the UC1 build, a free GPU and the capture in
`input\`.

```powershell
cd tools\processing
..\..\.venv\Scripts\python.exe check_uc1_process.py
```

## The UC2 process

`ADR-0008` runs UC2's blood-vessel enhancement outside Slicer. The process is
the one client of the distributor's UC2 port (18953), and serves its status and
maps to Slicer on 18956. It runs the same staged build and the same
`SLIAFlowUc2Run` code as Slicer's own run (`docs/development/uc2_local_build.md`),
with the same lock, so the two never run UC2 at once.

```powershell
cd tools\processing
..\..\.venv\Scripts\python.exe -m stratum_processing.uc2
```

Every line it prints starts with `[uc2]`; UC2's own output follows as
`uc2_bvmap.exe: ...`. It prints `ready. Press Ctrl+C to stop.` once its result
port listens, one line per cube received and per run, and, after each map, its
SHA-256. On `S-N-002-04` the map is
`605BF532810C85DC8752CB437E842CB1DC044225976CABF3EECC9FE7899E4CCD`, as recorded
in 2026-10. The hash is that of the PNG bytes the map was decoded from, read
once under the build lock. `--help` lists the options: other hosts and ports,
`--build-root`, `--work-root`, `--timeout` (30 s), `--duration` and
`--stop-on-stdin-close`, which the session script gives.

- Each cube is checked by the rule Slicer applies to its own run on a received
  cube (`SLIAFlowWorkCube`): a raw uint16 cube is refused, and so is a cube
  without wavelengths unless it has 109 bands, which are taken to be IUMA's LCTF
  grid. The refusal is a `failed` status with its reason, before any run.
- The cube is written as ENVI float32 under
  `build\uc2-process\received-from-app\`, UC2 runs on it, and the cube's two
  files are deleted after the run, whatever its result; the empty folder stays.
  Nothing is written in `input\`: a `--work-root` that resolves into it is
  refused before anything is written.
- The work root has one owner. Before writing anything, the process takes an
  operating-system lock on `.work-root.lock` in it, and a second process given
  the same work root refuses to start, whatever its ports. The lock is one for
  UC1 and UC2, as both write `received-from-app\` in their work root. Only the owner
  deletes the cube. Windows releases that lock when the process ends, however
  it ends; the empty file stays and means nothing on its own.
- One run at a time, and one cube waiting. A newer cube takes the waiting place,
  and the cube it displaced is reported `skipped`. A work ID that has already
  run is not run again: a replay after Slicer or UC2 reconnects to the
  distributor runs nothing. A `CaptureRequest` gives a new work ID, and so a new
  run. The process keeps no state between starts: after a restart, the cube the
  distributor replays runs once more, with a new run ID.
- Each run sends `running`, then `finished` followed by the map as one
  `UC2Result` image, RGB uint8, top row first; or `failed` with the reason.
  Each carries the capture, work and run IDs (contract sections 6 and 8).
- A run over the timeout is killed and the lock released. Ctrl+C in the
  process's own window, or its standard input closing when it was started with
  `--stop-on-stdin-close`, stops it: the thread that starts runs is the only
  one that cancels them, so a run being launched at that moment is ended too.
  It kills the run, releases the lock and deletes the cube written for it once
  UC2's program has ended. A run whose program has just ended is let finish
  reading its map, which it does under the lock. If the program's end cannot
  be confirmed, or the worker does not end, the lock and the cube stay, it says
  so, and it exits 1; the work root stays held until the worker has ended.
- A kill skips that clean-up: `build\uc2\.uc2-runner.lock` stays, and every
  later UC2 run, in the process or in Slicer, is refused with the lock's path.
  The lock names the process that holds it, and UC2's program once started,
  each by process ID and creation time, so that a reused ID is not taken for
  them. `--reclaim-build-lock` (with `--build-root` if not the default) deletes
  it only when neither of them runs, no program runs from the build's
  `uc2_bvmap.exe` (which also covers a program being started when its owner
  was killed), and the lock has not changed meanwhile; otherwise it says why
  the lock stays and exits 1. `--lock-owner PID`, repeated, limits it to locks
  held by those processes, as the session script does. A lock written by a
  check script, which names only an ID, is left for you to delete.
- Slicer may connect at any time. It is sent the last outcome, map included,
  then the current state.

`check_uc2_process.py` runs the stand-in on `S-N-002-04`, the distributor and
the UC2 process with the real build, in one process, and reads the result port
as Slicer does. It exits 0 only if UC2 ran once on the distributor's capture
ID, the PNG has the recorded SHA-256 and the received map equals the PNG pixel
for pixel, and the hash the process reported is the PNG's. It needs the UC2
build and the capture in `input\`.

```powershell
cd tools\processing
..\..\.venv\Scripts\python.exe check_uc2_process.py
```

How the session script stops the UC2 process is checked by the tests, below.

## The start commands

From the repository root, in any terminal (`SLIA-058`):

```powershell
.\uc1_start
.\uc2_start
.\stratum_start
```

They open the UC1 window, the UC2 window, or one window with the live view, UC1 and
UC2. Each also starts, without a window, what it needs: the distributor and the
LiveView relay. **In Slicer, set the LiveView port to 18957**, the relay's.

- They compute only what IUMA's app sends: open the window first, then in the app use
  Load HS Cube and Send Capture. The app sends nothing on loading alone.
- The app sends a raw cube. One of the captures in `input/` is recognised by its values
  and calibrated with its own references, so UC1 and UC2 run on it (`SLIA-051`,
  `docs/development/calibration.md`). Any other goes on raw, and they say why they do not run.
- To work without the app, `-StandIn` runs the stand-in, which sends a recorded
  capture and a live view by itself. `-Cube <header>` does so with that capture.
- With a session running, `.\uc2_start` adds its window to it and returns; the lines
  are in the first terminal. A window that is open is not opened twice, and the
  combined window, which runs UC1 and UC2 itself, does not open beside either.
- Closing a window leaves the others working. Closing the last one, or Ctrl+C in the
  first terminal, stops everything.
- PowerShell needs the `.\`. To type `uc1_start` alone, add the repository's folder to
  your user path once, in Windows' "Edit environment variables for your account".

They run `run-separated-session.ps1 -Start uc1`, `uc2` or `stratum`. The running
session is found through `build\session`.

## The combined window and the relay

`stratum_processing.stratum_app` shows the live view, UC1 and UC2 beside each other.
UC1 and UC2 are the same processes and panels as in their own windows, below, inside
one program: if that program crashes, both end. One that cannot start, or fails, says
so in its panel, and the rest goes on.

The live view says `NOT LIVE` above the picture 2 seconds after its first byte reached
the relay, if no newer one has come, or once the connection is lost, with the time of the
last one. A picture held up on its way is therefore not live when it is whole. The app
sends no live view while it captures, so the mark is expected then. After a new
connection the last picture stays marked until the next one arrives. Rows are shown first at the top, as sent.

The window shows pictures only from its session's relay. The session gives both the same
token, and the relay sends it to the window before any frame; whatever else answers at
the port is refused, and the panel says so. If the relay cannot start, for example
because its port is held, the panel says why, and UC1 and UC2 go on. Slicer does not
check the token: when the session warns that the relay ended, a live view that Slicer
still shows is not from this session.

`stratum_processing.live_relay` is the one client of the app's LiveView port (18944,
`ADR-0009`). It passes each frame on, byte for byte, to Slicer (18957) and to the
combined window (18958), and keeps only the newest for each: a slow viewer misses
frames and never delays the other. It leaves out a frame that is 2 seconds old
before it is passed on, counted from its first byte, and says so if the app was that
slow; it tells the window the age of each one it sends. Slicer gets no age: a frame held
up between the relay and Slicer still looks new there. When the app's connection is lost it disconnects
both, which is how Slicer knows that its picture is old. Neither the relay nor the
window checks a frame's CRC: at full size it would take about 0.13 s a frame.

Measured on 2026-12-24 on this laptop, one run each:

| Run | Result |
| --- | --- |
| `measure_live_relay.py`, 4096 x 3000 RGB (36 MB), 10 a second | both viewers 10.0 a second, none skipped, longest gap 0.16 s |
| The same, the second viewer waiting 1 s after each frame | first viewer 10.0 a second, none skipped; second 0.9 a second, always the newest |
| `stratum_start -StandIn`, real builds, S-N-002-04, stand-in frames of 1080 x 1080 | LiveView on Slicer's port 10.0 a second; UC1's result 34 s after the start |
| The same session with frames of 4096 x 3000 | LiveView on Slicer's port 10.0 a second, longest gap 0.23 s; UC1's result 42 s after the start |

IUMA's app has not been tried with the relay: its own frame rate and size are not
measured.

## The windows

The UC1 app and the UC2 app (`SLIA-057`) are the two processes above, each with
a window that shows its result outside Slicer. Slicer still receives the results
as before, and the apps work the same whether or not it is connected.

```powershell
cd tools\processing
..\..\.venv\Scripts\python.exe -m stratum_processing.uc1_app
..\..\.venv\Scripts\python.exe -m stratum_processing.uc2_app
```

Start each in a console of its own, or both with the session script. The options
and the lines printed are those of `stratum_processing.uc1` and
`stratum_processing.uc2`.

- UC1's selector shows SVM, KNN, K-means, PCA or the RGB image of the same run.
  It starts nothing: UC1 computes the five on every run. It opens on
  `imageRGB.bmp`, as Slicer does. UC2's window has no controls.
- The pixels are those decoded from the run's files, top row first. On screen
  they are scaled to the nearest pixel, so every colour shown is one the
  algorithm wrote. Slicer interpolates between pixels, so edges look softer
  there.
- From the moment a newer cube is received, the image is marked `PREVIOUS
  RESULT` until that cube's own result replaces it. If that run fails, or the
  cube is refused or does not arrive whole, the mark stays and the reason is
  shown. A cube that comes with the work ID of another capture is refused too.
  The mark is `PREVIOUS RUN of this capture` when the newest cube is the same
  capture, to be run again.
- Under the image are the origin of its data, its capture ID, and the status: no
  distributor, waiting, computing, finished with its time, or failed. These are
  always on screen, with each text cut at 120 characters. A longer one is whole
  in the details below them, the only part that scrolls.
- With no distributor the app goes on trying. If it can no longer read at all,
  because of a defect, the status says so and asks to start it again.
- Closing the window stops the process as Ctrl+C does. It shows `Stopping` until
  the run has ended, the build lock is released and the cube is deleted.
- If the app cannot start (its port or work folder is in use or cannot be used,
  the distributor's host or port is not a valid address, or its program is not
  built), the window says why, and the exit code is 1 once it is closed.

## The session

From the repository root:

```powershell
.\scripts\development\run-separated-session.ps1
```

It starts the stand-in, the distributor and both apps. `-Cube` gives the
stand-in another capture and `-RealApp` leaves it out. Closing one window is a
normal end: the rest of the session goes on. Ctrl+C closes both windows and stops
everything the session started. For a process without its window, give
`-Uc1Command "-m","stratum_processing.uc1"`, or the same for UC2.

## Measurements

`measure_distributor.py` sends a capture from `input\` through the stand-in
and the distributor to three consumers, each its own process, and checks that
every consumer received the file byte for byte under one capture ID per cube.
With `--slow-consumer`, UC2 connects and reads nothing. With `--cubes` above 1
the cubes are sent back to back. The stand-in sends each cube once
(`--cube-count`), so a cube cut off upstream is lost, not sent again. The script
exits 1 unless every cube went out whole on the distributor's one connection
to the stand-in, nothing was refused or dropped on the way, every reading
consumer received every cube, equal to the file, under Slicer's capture IDs,
and the consumers and interrupted producer processes exit successfully.
The sender exiting while consumers are waiting fails the run. The consumer
wait ends at its overall deadline or 60 s after the sender reports completion,
whichever comes first.

```powershell
cd tools\processing
..\..\.venv\Scripts\python.exe measure_distributor.py S-N-002-01
..\..\.venv\Scripts\python.exe measure_distributor.py S-N-002-01 --raw
..\..\.venv\Scripts\python.exe measure_distributor.py S-N-002-01 --no-direct --cubes 5 --slow-consumer
..\..\.venv\Scripts\python.exe measure_distributor.py S-N-002-01 --raw --no-direct --cubes 3
```

Measured on 2026-12-21 on this laptop (16 GB, about 2.1-2.6 GB free during the
runs) with captures S-N-002-04 and S-N-002-01 only. Times run from the
stand-in's first band to the whole cube at the consumer; the stand-in sends one
band every 0.1 s.

| Cube | Direct to one reader | Through the distributor, each consumer | Distributor sending, per consumer | Distributor peak memory |
| --- | --- | --- | --- | --- |
| S-N-002-04 calibrated, float32, 1080 x 1080 x 109, 485 MB | 15.8 s | 19.2-19.7 s | 4.8-5.3 s | working set 569 MB, private 1042 MB, 1 cube held |
| S-N-002-01 calibrated, float32, 1301 x 1080 x 109, 584 MB | 16.0 s | 21.1-21.6 s | 5.8-6.2 s | working set 679 MB, private 1153 MB, 1 cube held |
| S-N-002-01 raw, uint16, 4096 x 2160 x 109, 1839 MB | 20.8 s | 43.6-44.2 s | about 23 s | working set 2055 MB, private 2548 MB, 1 cube held |

With 5 calibrated S-N-002-01 cubes and UC2 reading nothing, Slicer and UC1 received all
5, each equal to the file under its own capture ID, and UC2 was disconnected
after 10 s. The distributor held at most 2 cubes, 1168 MB, with 1737 MB
private.

Before the SLIA-047 review, the stand-in sent a cube again after a cut, and
the benchmark passed on eventual delivery: with 3 raw S-N-002-01 cubes back to
back every consumer received all 3, while the stand-in had cut the distributor
3 or 4 times per cube and begun those cubes again. The distributor held at most
2 cubes, 3679 MB, with a private peak of about 4.4 GB.

Since the review the stand-in sends each cube once, and the benchmark fails on
any cut. Measured on 2026-12-22:

| Run | Result |
| --- | --- |
| S-N-002-04 calibrated, 1 cube | exit 0: sent whole on one connection, equal at all three consumers, 20.9-21.4 s after the first band |
| S-N-002-04 calibrated, 2 cubes back to back | exit 1, twice: the stand-in cut the distributor after band 12 or 13 of the second cube, while the first was being sent to the three consumers; the second cube was lost |
| S-N-002-01 raw, 3 cubes back to back | exit 1: cut after bands 3 and 4 of the second and third cubes; only the first arrived. Peak 2 cubes, 3679 MB, private 4423 MB |

Those failures used pyigtl's 10 ms deadline for an entire band write. The
stand-in now uses a five-second write-progress timeout on HS Cube and still
sends each requested capture once. The distributor runs as one process.
Live acquisition behavior remains unverified.

With the updated sender, the strict three-capture raw run exited 0. All three
consumers received every cube byte-for-byte, with matching capture IDs and one
upstream connection. The distributor held at most two payloads, 3679 MiB, and
reported a peak of 4423 MiB private memory. The five-capture calibrated run
with UC2 stalled also exited 0. Slicer and UC1 received all five cubes in
order on one upstream connection. UC2 was cut after ten seconds and the
peak held payload was 1168 MiB.

The delay is the sending after the cube is complete: the distributor cannot
send a cube before it has every band. Most of what remains per consumer is the
reader's CRC-64 of each band, about 30 ms a band.

## Tests

```powershell
cd tools\processing
..\..\.venv\Scripts\python.exe tests\run_tests.py
```

`test_capture_rule.py` checks the section 5 rule and the band checks on
SLIAFlow's reader, without sockets except two tests of the reader on 127.0.0.1:
its handoff, and a message cut off midway. `test_uc2.py` runs the UC2 process in
the test process, fed by the distributor or a direct cube link, with
`tests\fake_uc2.py`, run by the `.venv` Python, in place of `uc2_bvmap.exe`: it
writes a map the test can predict, and can sleep or fail on demand. The
results are read through the suite's own parser. It also stops the process
just as a run is launched, starts a second process on the same work root,
gives a work root in `input\`, and starts the command line as the session
script does and closes its standard input in the middle of a run. It stops
the process while a run's end holds the build, just after it took the
program and while it reads the map; and calls `stop` twice on a worker that
has not ended. `BuildLockRecoveryTest` checks `--reclaim-build-lock` on
locks left by processes that ended, held by one that runs, with a recorded
program that runs, and with a copy of `cmd.exe` running as the build's
`uc2_bvmap.exe`. `SessionStopTest` runs `run-separated-session.ps1 -RealApp`
against a test sender, with free ports and the UC2 process as
`tests\fake_uc2.py --uc2-process` on a temporary build, and kills the
distributor in the middle of a slow fake run, which ends the session as Ctrl+C
does: the UC2 process stops by itself, and in a second test, made to ignore
its standard input, is killed and its lock reclaimed. Both then run UC2 again
with no cleanup by hand. `test_uc1.py` does the same for the UC1 process, with
`tests\fake_uc1.py` in place of `stratum.opt.intermediate.exe`, in a temporary
build with an identity of the measured build: it writes five BMPs the test can
predict from the cube, and can sleep, print a `Cuda Error` line or leave an
image out on demand. Its `SessionStopTest` runs the session with `-NoUc2`.
`test_windows.py` checks the two windows in Qt's offscreen mode, with the same
fake programs: alone, on the processes, and in a session where one app ends
first.
`test_live_relay.py` checks the relay and its reader on 127.0.0.1, with a stalled, a
late and a leaving viewer, an app that goes and comes back, and senders that are not the
relay. `test_stratum.py` checks the combined window and its processes, the lines that
threads print at the same time, and the start commands' session: joining it, closing its
windows in turn, losing the relay, and a relay port that another program holds.
`test_distributor.py` runs the distributor in the test process against
a raw sender or the stand-in, with consumers that read the wire through a
parser of their own, on 127.0.0.1 only; one test drives a single consumer port
with a client that reads and discards. Their cubes are small placeholder
arrays that stand for no imagery. The fast checks
(`scripts/development/run-fast-checks.ps1`) run these tests.
