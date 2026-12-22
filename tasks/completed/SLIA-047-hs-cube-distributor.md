---
id: SLIA-047
title: HS cube distributor - one client of the app, the same cube for Slicer, UC1 and UC2
status: completed
branch: feature/SLIA-047-hs-cube-distributor
priority: high
depends_on: SLIA-046
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0004, ADR-0006, ADR-0008]
---

# SLIA-047 - HS cube distributor - one client of the app, the same cube for Slicer, UC1 and UC2

## Goal

A process outside Slicer receives each HS cube from the app's port 18946, gives
it a capture ID, and delivers it whole to three consumers. Slicer shows the cube
from the distributor as it shows it today from the app.

## Context

*Created on 2026-12-17* at the project owner's request; second of the eight
cards listed in `SLIA-046`. `ADR-0008` and the contract
(`docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md`, version 1.0) were accepted
and committed on 2026-12-21 (`297b739`).

- The app serves one client per port, and a client that connects late misses
  bands that are not sent again
  (`docs/hardware/acquisition_app_and_hardware.md` section 4.1).
- Reading the app's stream is mostly solved: `HsCubeReader` and `CubeAssembler`
  in `SLIAFlowReceivedCube.py` read each band whole, check its CRC and hand over
  only cubes that hold every band. The file imports nothing from Slicer.
- **A cube that holds every band can still be a mix of two captures.**
  `SLIA-046` has the cases. The cause is in `CubeAssembler.accept`: a band starts
  a new cube only if the cube already holds it, or if it was missed on
  connecting. An order that goes backwards is not noticed.
  `test_receivedCubeAssemblesBandsByOffset` requires bands in the order 3, 1, 4,
  2 to make a cube, so the contract's rule changes that test on purpose.
  `check-captures.py` already loads SLIAFlowLib modules outside Slicer by
  registering the package without running its `__init__`.
- Sending it is solved too: `igtl_transport.buildImageSlabMessage` and
  `ImageStreamServer` send a band as the app does, and the stand-in uses them.
  Packing one 1080 x 1301 float32 band with pyigtl took 15 ms (measured
  2026-12-21).
- The stand-in `stratum_sim.iuma_app_standin` sends any recorded capture,
  float32 or uint16, with or without metadata (`--app-header`). It sends no
  capture ID of its own yet; the contract (section 3) gives that to this task.
- `AssembledCube` keeps the origin and the detail of a cube, but not a capture
  ID or the other metadata.
- Sizes, computed: a 1080 x 1301 x 109 float32 cube is 613 MB; a raw 4096 x 2160
  x 109 uint16 cube is 1.93 GB. Fourteen of the 16 captures in `input/` are
  1080 x 1301; each also holds its raw cube, `raw_data.hdr`, 4096 x 2160 x 109
  uint16.
- Memory is limited: 16 GB installed; 0.8 to 3.0 GB were free at the start of
  one measurement (`docs/development/uc1_performance.md`) and 2.0 GB at the start
  of this task.

## Requirements

### 1. The distributor

- A Python process under the repository `.venv`, outside `tools/simulators`,
  because it stays when the real app replaces the stand-in:
  `tools/processing/stratum_processing/distributor.py`, run as
  `python -m stratum_processing.distributor` from `tools/processing`.
- It connects to the app as its one client on the cube port, keeps trying when
  nothing answers, and sends nothing to the app.
- Only a complete cube is distributed. An incomplete one is dropped, and the
  bands that are missing are named, as SLIAFlow does today.
- Complete means the contract's rule (section 5) for where a capture begins and
  ends: bands 1 to N, each one the next, on one connection, with one size,
  pixel type and cube-level metadata, no gap of `CUBE_IDLE_SEC`, and one
  sender's capture ID if the sender gives one. The capture ID is given only to
  such a cube.
- The rule goes into the shared `CubeAssembler`, so SLIAFlow's direct reception
  gets it too.
- Each complete cube gets a new capture ID, `uuid4().hex`. The same cube sent
  twice gets two.
- The cube goes to each consumer on its own port (18951 Slicer, 18952 UC1,
  18953 UC2), as the contract's section 3 says: one header version 2 IMAGE per
  band, device `HsCube`, in order 1 to N, with `SLIAFlow.ContractVersion`,
  `SLIAFlow.CaptureId`, `SLIAFlow.BandNumber`, `SLIAFlow.DataOrigin`, and
  `SLIAFlow.WavelengthNm`, `SLIAFlow.SimulationDetail` and
  `SLIAFlow.SenderCaptureId` when the sender declared them. Bands to UC1 and UC2
  also carry `SLIAFlow.WorkId`. The pixel values and the IMAGE geometry are the
  sender's. A consumer that is slow, absent or leaves does not stop the others.
- Each consumer link is served by the distributor's own socket code, not by
  pyigtl's server: one client at a time, the bytes of each message written with
  a send-progress timeout, a stalled connection closed mid-frame, and messages
  from Slicer read in order with their own metadata (contract sections 2 and
  13). Messages are still built with pyigtl through `igtl_transport`.
- The distributor holds at most three cube payloads (the one being received,
  the newest complete one, one older one still being sent) and at most a byte
  budget, checked before a new cube is allocated. Over either limit it first
  ends the oldest delivery still sending, then, if still over, skips the
  incoming cube. A delivery ended or replaced before it started is reported as
  skipped for that consumer, on 18951, with `SLIAFlow.Consumer`,
  `SLIAFlow.CaptureId` and, for a worker, `SLIAFlow.WorkId`.
- A consumer that connects late gets the newest complete cube once, with its
  original capture ID; a worker gets the newest work offer with its original
  work ID. A newer offer replaces one that has not started sending.
- A `CaptureRequest` STRING from Slicer on 18951 with the capture ID of the
  newest complete cube offers that cube again to UC1 and UC2, with the request
  ID as work ID, and the distributor replies `CaptureReply` `accepted`. Any other
  capture ID, or no cube held, sends nothing and is replied `skipped` with the
  reason. Slicer itself does not send the request before `SLIA-048`.
- `DistributorStatus` STRINGs on 18951 (contract section 8): `waiting`,
  `receiving` and `skipped`, the last naming the bands of a dropped cube or the
  consumer of a skipped delivery.
- It accepts float32 and uint16, of any dimensions (`ADR-0006`). It does not
  calibrate (`SLIA-051`).
- The app's host and port, the host it listens on and every consumer port are
  settings. It listens on 127.0.0.1 by default. It refuses a reserved port and
  a port another process listens on, naming the process, as the stand-in does.
- Every line it prints starts with `[distributor]`. On stop it prints its peak
  memory.

### 2. No second copy of the reading code

- Decided at specification: the distributor loads `SLIAFlowReceivedCube` from
  `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib` as `check-captures.py` does,
  registering the package without running its `__init__`, in one module
  (`stratum_processing/shared.py`). Moving the file to a package both import
  would change the module's CMake deployment for no gain. It loads
  `stratum_sim.igtl_transport` from `tools/simulators` the same way.

### 3. Slicer reads from the distributor

- The HS Cube port of the Connections panel, already a setting, is set to 18951
  to read from the distributor. The received cube's node carries the
  distributor's capture ID in its capture ID attribute; a cube without one, from
  the app directly, still gets a new one.
- A band that carries a capture ID must also carry a supported
  `SLIAFlow.ContractVersion` (major 1) and a capture ID of 32 lowercase
  hexadecimal characters, or it is refused with the reason.
- A `DistributorStatus` STRING on the HS Cube port is shown as the row's last
  message with its text, not refused.
- Connecting straight to the app keeps working until `SLIA-050`.

### 4. One command to start the session

- `scripts/development/run-separated-session.ps1` starts the stand-in and the
  distributor, shows which process wrote each line, and on Ctrl+C stops only
  the processes it started (each with its child, the `.venv` launcher's
  interpreter). `SLIA-048` and `SLIA-049` add UC2 and UC1.
- `-RealApp` leaves the stand-in out, for use with IUMA's app. `-Cube` names the
  stand-in's recorded cube.

### 5. Measurements

- `tools/processing/measure_distributor.py`: time from the first band sent to
  the cube complete at the consumer, against a direct connection, and the
  distributor's peak memory, for the float32 1080 x 1301 cube of `S-N-002-01`
  and for its raw cube. The consumer is `HsCubeReader`, the reader Slicer uses;
  the time inside Slicer is checked by hand in manual step 4.
- The same with one consumer that stops reading while five cubes are sent. The
  peak memory is compared with the contract's limit, and the default byte
  budget and send-progress timeout are set from these runs and recorded in
  `tools/processing/README.md`.

## Out of scope

- Running UC1 or UC2; calibration; compression.
- Slicer sending `CaptureRequest`, showing distributor status beyond the HS Cube
  row, and choosing between in-Slicer and separate runs (`SLIA-048`).
- Relaying LiveView or stereo.
- Listening on the network (`SLIA-053`).
- Checking the band order with cameras: none are connected on 2026-12-21. The
  contract's rule stays provisional for camera use until it is checked with
  IUMA's app.

## Files allowed

- `tools/processing/` (new: `stratum_processing/`, `tests/`,
  `measure_distributor.py`, `README.md`, `requirements.txt`, `ruff.toml`)
- `tools/simulators/stratum_sim/igtl_transport.py` (STRING with metadata
  and opt-in send-progress timeout for HS Cube),
  `contract.py` (the sender capture ID key; the processing keys and ports
  are in `tools/processing/stratum_processing/protocol.py`), `iuma_app_standin.py`
  (sender capture ID, one-shot benchmark sends and HS Cube write timeout),
  `tools/simulators/tests/test_iuma_app_standin.py`,
  `tools/simulators/README.md`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowReceivedCube.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowConnections.py` (the status
  text on the HS Cube row)
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowLogic.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowTest.py`
- `scripts/development/run-separated-session.ps1` (new)
- `scripts/development/run-fast-checks.ps1`, `run-python-quality.ps1`,
  `pyproject.toml`
- `docs/development/openigtlink_setup.md`, `project_structure.md`,
  `testing_strategy.md` (the fast checks gain a step)
- `tasks/active/SLIA-047-hs-cube-distributor.md`

## Relevant skills and references

- Slicer skill, for the capture ID on the received node.
- `tools/simulators/README.md` (the sender's behaviour and its limits),
  `SLIA-018`, `SLIA-030`, `SLIA-036`, the contract.

## Implementation plan

1. Tests first (below), each seen failing on today's code.
2. `SLIAFlowReceivedCube`: the contract's rule in `CubeAssembler` (a pending
   cube is buffered only from band 1; any band that is not the next, a change of
   form or cube-level metadata, idle time or a lost connection drops it and
   names its missing bands; a list of dropped cubes for the caller; an
   allocation that refuses a cube); `AssembledCube` gains the capture ID, the
   sender's capture ID, the declared origin and the per-band wavelengths;
   `parseBandMessage` checks the contract version and capture ID; STRING
   status is parsed.
3. `SLIAFlowLogic.acceptReceivedCube` uses the cube's capture ID;
   `SLIAFlowConnections` shows the status text.
4. `stratum_sim`: `buildStringMessage` with metadata; contract keys and ports;
   the stand-in's `SLIAFlow.SenderCaptureId`, new for each cube it sends.
5. `tools/processing`: `shared.py`, `links.py` (one consumer link), and
   `distributor.py` (reader, capture IDs, memory budget, offers, replay,
   requests, status, command line); its tests and runner.
6. The session script, fast checks and Ruff targets.
7. The measurements, then the defaults and the documentation.

## Acceptance criteria

1. With three clients connected, each receives every band of a cube, equal byte
   for byte to the file on disk, with one and the same capture ID.
2. Two sends of one cube give two capture IDs.
3. A cube with missing bands reaches nobody, and the bands are named.
4. A client that connects after the cube was sent receives it with its original
   capture ID.
5. A client that leaves in the middle of a cube does not stop the other two.
6. The origin is `simulated` with the stand-in and `received` with
   `--app-header`.
7. SLIAFlow shows the cube received from the distributor, with the
   distributor's capture ID on its node, and Capture still runs on it.
8. Stopping the session leaves none of its processes running and touches no
   other.
9. **No mixed cube.** Two captures of one size, A and B. A1, A3, B2 gives no
   cube, and the missing bands are named. A1, A3, B1, B2, B3 gives B alone. Both
   are tested on the assembler and through the distributor. The first case is
   shown to fail on today's code before the change.
10. A1, A2, B3 gives no cube when the sender gives its own capture ID. Without
    one it is accepted: a test records that limit, with the reason.
11. With one consumer stopped for longer than a whole cube takes, at 1080 x 1301
    x 109 float32, the other two receive every cube, no band is lost without a
    report, and the memory stays within the contract's limit.
12. A request with the held cube's capture ID sends that cube to UC1's and UC2's
    ports and not to Slicer's. One with another ID sends nothing and is answered
    with the reason.

## Test plan

New tests in `tools/processing/tests/` run in the fast checks; the SLIAFlow
tests in `SLIAFlowTest`. Small cubes are placeholder test fixtures written by
the test, sent by the real stand-in process or by a raw test sender on
127.0.0.1.

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `test_distributor.test_threeConsumersGetTheCubeWithOneCaptureId`; `measure_distributor.py` on `S-N-002-04` and `S-N-002-01` compares each consumer's cube with the file | automated, scripted |
| 2 | `test_distributor.test_eachReceptionGetsANewCaptureId` | automated |
| 3 | `test_distributor.test_incompleteCubeReachesNobodyAndItsBandsAreNamed` | automated |
| 4 | `test_distributor.test_lateConsumerGetsTheLastCubeWithItsCaptureId` | automated |
| 5 | `test_distributor.test_consumerLeavingMidCubeDoesNotStopTheOthers` | automated |
| 6 | `test_distributor.test_originTravelsUnchanged` | automated |
| 7 | `SLIAFlowTest.test_receivedCubeFromTheDistributorKeepsItsCaptureId`, `test_receivedCubeRefusesABadCaptureId`, `test_distributorStatusIsShownOnTheHsCubeRow`; manual steps 3 and 4 | automated, manual |
| 8 | Manual step 5 | manual |
| 9 | `test_capture_rule.test_noMixedCube`, `SLIAFlowTest.test_receivedCubeNeverMixesTwoCaptures`, `test_distributor.test_mixedCaptureReachesNobody` | automated |
| 10 | `test_capture_rule.test_senderCaptureIdSeparatesCaptures`, `test_capture_rule.test_withoutSenderCaptureIdTheKnownLimitStays`, the same two in `SLIAFlowTest` | automated |
| 11 | `test_distributor.test_stalledConsumerIsCutAndTheOthersGetEveryCube`, `test_distributor.test_memoryBudgetSkipsACubeThatDoesNotFit`; `measure_distributor.py --slow-consumer` at full size | automated, scripted |
| 12 | `test_distributor.test_captureRequestReachesTheWorkersOnly`, `test_distributor.test_captureRequestForAnotherCubeIsRefused` | automated |

Changed on purpose by the contract's rule, and seen failing on today's code:
`test_receivedCubeAssemblesBandsByOffset` (bands 3, 1, 4, 2 are no cube). Worked
through at specification, `test_receivedCubeStartsANewCube`,
`test_receivedCubeNamesMissingBands`, `test_receivedCubeLateConnectionMissesFirstBand`
and `test_receivedCubeLateConnectionNeverMixesTwoCubes` describe cases the new
rule treats as the old one did, so they stay unchanged and keep guarding them.

Not automated: the time and legibility in a real Slicer window (step 4), a
clean stop of the session window (step 5) and IUMA's app (step 6).

## Manual verification

On the built application, after `build-sliaflow.ps1` and
`run-slicer-tests.ps1 -Target Build -Headful`.

| # | Step | Expected |
| --- | --- | --- |
| 1 | In PowerShell at the repository root: `.\scripts\development\run-separated-session.ps1` | Lines start with `[stand-in]` or `[distributor]`; the distributor says it is connected to 127.0.0.1:18946 and serves 18951, 18952 and 18953 |
| 2 | Start `build\SLIAFlow\SlicerWithSLIAFlow.exe`, open SLIAFlow, and in Connections set HS Cube to 18951, then Connect | The HS Cube row goes to Connected and receives 109 bands from `HsCube` |
| 3 | Wait for the cube; in the Python console run `[n.GetAttribute("SLIAFlow.CaptureId") for n in slicer.util.getNodesByClass("vtkMRMLScalarVolumeNode") if n.GetName() == "received-from-app"]` | The HS Cube panel shows the cube marked simulated, and the ID equals the capture ID the distributor printed for it |
| 4 | Press Capture | UC1 and UC2 run on the received cube as before; the distributor keeps running. Note the time from the stand-in's first band line to the cube in the panel |
| 5 | Press Ctrl+C in the session window, then run `Get-Process python -ErrorAction SilentlyContinue` | The script says it stopped the processes it started; none of them is listed, and any Python started elsewhere is still running |
| 6 | If IUMA's app is available: run the script with `-RealApp`, Send Capture in the app | As steps 2 and 3, the cube marked received |

## Risks

- **Delay.** A cube is distributed only once complete, so it travels twice. The
  app took 12.3 s to send its raw cube; what the second trip adds is measured
  here.
- **Memory.** The distributor, UC1, UC2 and Slicer may each hold a cube: about
  2.5 GB in total for a float32 one, and more for a raw one. The distributor
  alone may hold three: 1.84 GB, or 5.8 GB of raw cubes, which is more than the
  memory measured free on this laptop. The byte budget makes it skip a cube
  rather than exhaust memory; if the measured default cannot hold two raw cubes,
  serving consumers one after another or from a file goes back to the owner.
- The new rule drops cubes whose bands arrive out of order, which today are
  accepted. The one measured cube from the app arrived in order; it cannot be
  checked again without cameras.
- The distributor finds SLIAFlowLib and `stratum_sim` by their place in the
  repository. Moving either breaks it, and its tests say so.

## Documentation impact

`tools/processing/README.md`, `tools/simulators/README.md`,
`openigtlink_setup.md`, `project_structure.md` and `testing_strategy.md`.

## Completion evidence

Branch `feature/SLIA-047-hs-cube-distributor`, from `main` at `297b739`.
Nothing committed or staged. Results recorded on 2026-12-21.

### Seen failing on the code before the change

- `tools\processing\tests\run_tests.py` with `test_capture_rule.py` on the
  old assembler: 7 tests, `FAILED (failures=4, errors=2)`. The mixed cube A1,
  A3, B2 (`test_noMixedCube`), bands out of order, and both sender-capture-ID
  cases were handed over as a complete cube; `takeDropped` and
  `senderCaptureId` did not exist. `test_withoutSenderCaptureIdTheKnownLimitStays`
  passed, as it should: it records behaviour that does not change.
- `run-slicer-tests.ps1 -Test` on the seven new or changed `SLIAFlowTest` tests
  with the old module: exit 1, 7 tests, `FAILED (failures=8, errors=1)`.
  `AssemblesBandsByOffset`, `NeverMixesTwoCaptures` and the three
  `SenderCaptureIdSeparatesCaptures` cases got a cube where none is due;
  `RefusesABadCaptureId`: "RefusedMessage not raised"; the status row showed
  state `Error` with "DistributorStatus - STRING"; `FromTheDistributor`: "The
  distributor did not start". The one error was a mistake in the new test
  (`raised.exception` read outside its `with`), corrected before the green
  runs.
- `test_iuma_app_standin.test_eachCubeCarriesASenderCaptureIdOfItsOwn` on the
  old stand-in: "Two cubes were sent under one capture ID", `FAILED (failures=1)`.
- `test_distributor.py` before `distributor.py` existed: "ImportError: cannot
  import name 'distributor'", `FAILED (errors=1)`.
- After the review (see Review findings), the five new processing tests on the
  code before the fixes: 5 tests, `FAILED (failures=6, errors=1)`.
  `refuseBand` did not exist; the reader handed the newer of two one-band cubes
  over with no drop reported (`0 != 1`); the late Slicer got the replay of cube
  A and never cube B, with "a newer offer replaced it before it was sent" for
  B; with UTF-8 text no consumer received the cube; band 1, a band whose CRC
  fails, then bands 2 and 3 reached every consumer as a cube, with no dropped
  status.
- `run-slicer-tests.ps1 -Test captureOnADistributedCube,cubeFromTheAppHasNoDistributor`
  without the new attribute: exit 1, `FAILED (failures=1)`, "None !=
  '0123456789abcdef0123456789abcdef'" once Capture had run.
  `test_receivedCubeRefusesBadMessages` asserted the old behaviour (a refused
  message left the cube being received as it was) and was changed to the
  contract's.
- After the second review, the eleven new processing tests on a copy of
  `SLIAFlowReceivedCube.py` with the five reader fixes reverted, and the old
  `:g` wavelength formatting: `FAILED (failures=16, errors=1)`, counting
  subtests. HsCube 1, OtherImage 2, HsCube 3 reached every consumer as a cube;
  coordinate code 0, a zero or singular matrix and a NaN matrix value were
  accepted; "abc", "nan", "inf" and "" as wavelengths were accepted;
  "612.345678" arrived as "612.346"; a MemoryError from the allocation
  escaped the assembler and ended the distributor's reader thread; a band cut
  off midway left the reader connected with no refusal. Only
  `test_theAppsBandIsAccepted` passed, as it should.
- `run-slicer-tests.ps1 -Test aDistributedCubeSentAgain` without the Logic's
  `isCubeAlreadyReceived` hook: exit 1, `FAILED (failures=1)`,
  "'vtkMRMLScalarVolumeNode2' != 'vtkMRMLScalarVolumeNode1'": the replay
  replaced the node. The Logic was restored and compared byte for byte.
- After the third review, the two new processing tests on copies of
  `stratum_processing` in the scratchpad. With the old `links.py` (release
  checked under the lock but ended after it, and a send that waited the whole
  send-progress timeout): `FAILED (failures=2)`. The link began cube C and
  cut it ("3 unexpectedly found in [1, 1, 3, 3]"), and UC2, sending A, was
  still connected after 30 s. Without the release when a cube is published:
  `FAILED (failures=1)`, the same 30 s wait; the link test passed, as it
  should.

### Green runs, after the last change

| Command | Result | Exit |
| --- | --- | --- |
| `git diff --check` | no findings | 0 |
| `.\scripts\development\run-fast-checks.ps1` | Ruff on four targets, 43 Python files covered; simulator tests 77 OK; processing tests 37 OK | 0 |
| `.\scripts\development\run-slicer-tests.ps1` | 180 tests, OK (skipped=18, the headful-only tests) | 0 |
| `.\scripts\development\run-slicer-tests.ps1 -Headful` | 180 tests, OK (skipped=1, the no-main-window fallback); every `SLIA-047` test ran and passed | 0 |

The slow-consumer and release tests (`SlowConsumerTests`, `LinkReleaseTests`)
also passed three runs in a row on their own, after the third review's fix.
Both Slicer runs were repeated after that fix on 2026-12-22, with the same
results: headless 180 OK (skipped=18) in 57 s, headful 180 OK (skipped=1)
in 102 s, exit 0 each.

`run-separated-session.ps1 -Cube` with a missing file, run from `docs\`: the
relative path resolved against the current location, the stand-in refused it,
the session stopped the distributor and exited 1, and no Python process of the
session was left.

### Measurements (requirement 5)

`tools\processing\measure_distributor.py`, on this laptop with about 2.1-2.6 GB
of 16 GB free, captures S-N-002-04 and S-N-002-01 only, stand-in band interval
0.1 s. Times from the stand-in's first band to the whole cube at the consumer.
Every consumer's cube equal to the file byte for byte, under one capture ID per
cube.

| Cube | Direct | Through the distributor | Distributor sending, per consumer | Distributor peak |
| --- | --- | --- | --- | --- |
| S-N-002-04 float32, 1080 x 1080 x 109, 485 MB | 15.8 s | 19.2-19.7 s | 4.8-5.3 s | private 1042 MB, 1 cube |
| S-N-002-01 float32, 1301 x 1080 x 109, 584 MB | 16.0 s | 21.1-21.6 s | 5.8-6.2 s | private 1153 MB, 1 cube |
| S-N-002-01 raw uint16, 4096 x 2160 x 109, 1839 MB | 20.8 s | 43.6-44.2 s | about 23 s | private 2548 MB, 1 cube |

`--cubes 5 --slow-consumer` (S-N-002-01 float32, UC2 reading nothing): Slicer
and UC1 received all 5 cubes, equal to the file, 5 distinct capture IDs; UC2
was disconnected after 10 s with a report; the distributor held at most 2
cubes, 1168 MB (private 1737 MB). The defaults stay: byte budget 4 GiB, 3
cubes, send timeout 10 s (`tools/processing/README.md`).

After the review, with the benchmark now exiting 1 on a missing or wrong cube:
`--raw --no-direct --cubes 3` (S-N-002-01 raw, back to back), run twice with
about 1.2 GB of 16 GB free at the start, exit 0 both times. Every consumer
received all 3 cubes, equal to the file, 3 distinct capture IDs; first cube
complete 43.3-48.4 s after the first band. The distributor held at most 2
cubes, 3679 MB; private peak 4374 MB and 4391 MB. While it sent each cube, the
stand-in cut its connection 3 or 4 times after band 3 of the next cube (seen
in the stand-in's "sent 3 of 109 bands" lines, the second run) and began that
cube again; the distributor dropped and reported each partial cube.
`S-N-002-04 --no-direct --cubes 2`: exit 0, both cubes at every consumer,
equal, no cut.

After the second review the stand-in sends each cube once (`--cube-count`) and
the benchmark fails on any upstream reconnection, refusal, drop or partial
send. On 2026-12-22:

| Run | Result | Exit |
| --- | --- | --- |
| `S-N-002-04 --no-direct --cubes 1` | whole on one connection, equal at all three consumers, 20.9-21.4 s; peak 1 cube, private 1074 MB | 0 |
| `S-N-002-04 --cubes 2` (with the direct run: 16.89 s, equal) | the stand-in cut the distributor after band 12 of cube 2 while cube 1 was being sent; cube 2 lost | 1 |
| `S-N-002-04 --no-direct --cubes 2` | the same, after band 13 | 1 |
| `S-N-002-01 --raw --no-direct --cubes 3` | cut after bands 3 and 4 of cubes 2 and 3; only cube 1 arrived; peak 2 cubes, 3679 MB, private 4423 MB | 1 |

So the earlier passes of back-to-back cubes depended on the stand-in resending.
With the old sender, overlap between intake and delivery interrupted
reception (see Back-to-back capture decision). The first
`--cubes 2` run waited out its consumers' 900 s; the benchmark now stops them
60 s after the stand-in's last cube, as in the later runs (86 s and 101 s).

### Decisions made during implementation

- A consumer that is not connected gets no per-cube "skipped" report: on
  reconnection it receives the newest cube (contract section 10). The
  disconnection itself is reported.
- The processing keys and ports live in `stratum_processing/protocol.py`;
  `stratum_sim/contract.py` gained only the sender capture ID key.
- After the review: a received cube keeps the distributor's capture ID in
  `SLIAFlow.DistributorCaptureId`, which Capture leaves unchanged, while
  Capture still gives its run a `SLIAFlow.CaptureId` of its own. The widget,
  which makes that run ID, is not in Files allowed; Capture in separated mode,
  which keeps the distributor's ID (contract section 9), is `SLIA-048`.
- After the second review: the replay of the cube Slicer holds is dropped in
  `SLIAFlowConnections` before the widget sees it, through a check the Logic
  gives (`isCubeAlreadyReceived`, `holdsReceivedCube`), as it gives the
  allocation. The review pointed at `SLIAFlowWidget.py`, which is not in Files
  allowed; this keeps the widget unchanged. It goes beyond the HS Cube status
  text the Files allowed entry names for `SLIAFlowConnections.py`.
- `iuma_app_standin.py` gained `--cube-count` for the benchmark, beyond the
  sender capture ID its Files allowed entry names.
- A message that stops midway closes the reader's connection after the cube's
  idle time, 10 s, the same limit as between two bands of one cube.

### Not done here

Manual verification steps 1-6 (built application, Ctrl+C stop, IUMA's app),
independent review and human approval.

The third review's two findings are fixed (Third working-tree review). Live
acquisition has no verification evidence.

## Review findings

A review of the branch against `main`, ADR-0008 and the contract, supplied by
the owner on 2026-12-21, while the task was active. It is recorded here with
what changed; it does not stand for the lifecycle's independent review. Each
fix has a test that failed before it (Completion evidence).

1. P1, a refused band left the partial cube alive (contract section 5).
   `CubeAssembler.refuseBand` drops the cube being received; the reader calls
   it for any refused message other than a STRING. Bands after it are dropped
   until a valid band 1. Tests: `RefusedBandTests`,
   `IncompleteCubeTests.test_aRefusedBandDropsThePartialCube`,
   `test_receivedCubeRefusesBadMessages` (changed).
2. P1, a stale replay could replace a newer cube. The distributor holds one
   lock while it reads the newest cube and offers it: new cubes, replays to
   late clients and Capture requests. Test:
   `test_aReplayNeverOvertakesANewerCube`.
3. P1, Capture overwrote the distributor's capture ID on the node.
   `SLIAFlow.DistributorCaptureId` keeps it (see the decision above). Tests:
   `test_captureOnADistributedCubeKeepsTheDistributorsCaptureId`,
   `test_cubeFromTheAppHasNoDistributorCaptureId`, and the attribute in
   `test_receivedCubeFromTheDistributorKeepsItsCaptureId`.
4. P2, a complete cube replaced before a poll vanished without a report. The
   reader now reports it as dropped ("a newer cube was complete before it was
   taken"); the distributor sends that as `skipped`. Test:
   `test_aCubeReplacedBeforeItWasTakenIsReported`.
5. P2, text that is not ASCII stopped delivery. pyigtl 0.3.4's
   `MessageBase.encode_text` catches `UnicodeDecodeError` where encoding raises
   `UnicodeEncodeError`; `igtl_transport` replaces it with a correct encoder.
   Test: `test_utf8TextTravelsUnchanged`, whose sender packs its metadata
   without pyigtl.
6. P2, the benchmark could pass with missing cubes or a timeout. It now exits 1
   unless every reading consumer received every cube, equal to the file, under
   Slicer's capture IDs, and every process exited 0 on its own. Overlapping
   raw cubes were measured (Completion evidence). They also showed a stand-in
   bug, fixed in `iuma_app_standin.py`: stopped with a client connected and
   `--cube-interval 0`, it spun and printed "sent 0 of 109 bands" until its
   server closed (341,715 lines in one run).

### Second review

A second review of the working tree, supplied by the owner on 2026-12-22, with
the same standing as the first. Each fix has a test that failed before it.

1. P1, bands from another device, or with unusable geometry, became part of a
   cube. `parseBandMessage` refuses an IMAGE not named `HsCube`, a coordinate
   system code other than 1 or 2, and a matrix that is not finite or whose
   columns do not span a volume; a refusal drops the cube being received.
   Tests: `BandCheckTests`, `test_aBandOfAnotherDeviceIsNoPartOfTheCube`.
2. P1, a message cut off midway stranded the connection. Once a message has
   begun, 10 s without a byte closes the connection, which the reader then
   opens again; silence between messages is still allowed. Test:
   `StalledMessageTests`.
3. P1, one failed allocation ended the distributor's reading of the app. Any
   exception from the allocation refuses that cube, reported as dropped, and
   the next band 1 tries again; a body that cannot be allocated closes the
   connection. Tests: `AllocationFailureTests`,
   `test_aCubeThatCannotBeAllocatedIsReportedAndTheNextArrives`.
4. P2, the raw benchmark's pass hid interrupted intake. The stand-in sends each
   cube once (`--cube-count`), and the benchmark fails on an upstream
   reconnection, refusal, drop or partial send. Test:
   `test_cubeCountSendsThatManyCubesThenNone`. With it, back-to-back cubes
   failed before the HS Cube sender adopted a progress timeout
   (Back-to-back capture decision).
5. P2, wavelength metadata changed in transit. A malformed declared wavelength
   is refused, not read as none, and a valid one travels as the sender wrote
   it. Tests: `test_aMalformedWavelengthIsRefusedNotTakenForNone`,
   `test_aDeclaredWavelengthKeepsItsText`, `test_wavelengthTravelsAsDeclared`.
6. P2, Slicer replaced the cube it held when the distributor replayed it after
   a reconnection, clearing its preview and spectrum. A cube whose distributor
   capture ID is already the received node's is not received again (see the
   decision above). Test: `test_aDistributedCubeSentAgainAfterAReconnectionIsKept`.

### Third working-tree review, 2026-12-22

1. **P1: Two older payloads can remain in flight.** Contract section 13 gives
   one slot to an older delivery, one to the latest complete cube and one to
   the incoming cube. The distributor checks only the aggregate count and
   bytes at allocation. With UC2 still sending A and UC1 sending B, publishing
   C leaves A and B in flight. A controlled three-cube probe reproduced this
   with placeholder payloads. Enforce the older-delivery limit when publishing
   a new latest cube. Make the eviction decision and mark the same connection
   as ending under the link lock. The release method currently checks the
   active delivery under the lock and can close a connection after that
   delivery has changed.
2. **P2: A benchmark failure can hang or be missed.** If the stand-in exits
   before printing its terminal marker, the benchmark waits for the consumers
   without checking the sender exit or applying an overall deadline in that
   loop. A probe with a dead sender and a waiting consumer reproduced the
   unbounded wait. Both benchmark paths also discard the sender's shutdown
   result. Apply the overall deadline and fail on an early sender exit or
   unsuccessful shutdown, preserving the existing per-cube checks.

The fast checks (Ruff, 75 simulator tests and 35 processing tests) and
`git diff --check` exited 0. This review was performed while the task was active.

#### Back-to-back capture decision

Keep one distributor process. Use a five-second write-progress timeout for
the stand-in's HS Cube sender, with the read polling cadence unchanged.
Keep one send attempt per capture in the benchmark. The default pyigtl sender
calls sendall with a 10 ms socket timeout, which budgets the whole
band write even when bytes are moving. The working-tree evidence does not
establish GIL contention as the cause of the cut.

An in-memory diagnostic used writes of at most 1 MiB with a one-second timeout
per write and retained the strict one-shot sender. Two calibrated S-N-002-04
captures passed once at all three consumers and failed once after 11 bands of
the second capture. Five calibrated S-N-002-01 captures passed with UC2
stalled: Slicer and UC1 received all five, UC2 was cut after ten seconds, and
the distributor reported a peak of 1168 MiB held as cube payloads. The
one-second timeout failed with two and three raw S-N-002-01 captures, cutting
the later captures after band 1. The trace on the two-capture run recorded a
sender TimeoutError with part of band 2 already written.

With five seconds per write, both the two- and three-capture back-to-back raw
runs exited 0 on one upstream connection each. All three consumers received
every cube byte-for-byte with matching distinct capture IDs. Peak held payload
was 3679 MiB in both runs, within the 4096 MiB budget. The three-capture run
reported a 4440 MiB private-memory peak including non-payload allocations.
These were in-memory diagnostics. Keep the existing payload limits. Instrument
any remaining intake losses before considering a process split. Live
acquisition remains unverified.

The stand-in now enables the timeout on its HS Cube listener. The transport
writes chunks of up to 1 MiB and restores the read timeout when the send ends.
The partial-write and stalled-write tests failed on the old whole-frame
implementation and pass with the new sender. The benchmark now stops waiting
on early sender exit or expiry of the overall deadline and checks the
sender's shutdown result in both measurement paths. Controlled probes
verified early-exit and deadline handling.

Against the updated sender, the strict three-capture raw S-N-002-01 run
exited 0. All three consumers received all three byte-for-byte with matching
capture IDs and one upstream connection. Peak held payload was 3679 MiB and
peak private memory was 4423 MiB. The five-capture calibrated S-N-002-01
run with UC2 stalled also exited 0. Slicer and UC1 received all five
byte-for-byte with matching IDs and one upstream connection. UC2 was
disconnected after ten seconds. Peak held payload was 1168 MiB and peak
private memory was 1775 MiB.

The repository fast checks exited 0 (Ruff, 77 simulator tests and 35
processing tests), as did `git diff --check`. The newer benchmark runs used
the stand-in only. Manual Slicer verification and live acquisition remain
unverified.

#### What changed for finding 1

- When a cube is published, the distributor releases every older cube still
  being sent except the newest of them (`_releaseOlderSends`, under the
  distributor's lock). A consumer being sent a released cube is disconnected
  and reported as skipped; when it connects again it gets the newest cube
  (contract section 10). The release made to fit the byte budget now picks
  its cube under the same lock.
- `ConsumerLink.release` checks the cube being sent and marks that same
  connection as ending in one step under the link's lock, so a connection
  that has moved on to a newer cube is never closed for an older one.
- On Windows, shutting a socket down does not wake a send blocked on it, so a
  release of a consumer that had stopped reading waited for the
  send-progress timeout. Each send now waits at most 0.25 s at a time and
  counts the time since its last progress itself; the timeout is unchanged.
- Tests: `test_onlyOneCubeOlderThanTheNewestIsStillSent` (UC2 sending A and
  UC1 sending B when C completes: A is released within 0.25 s, B reaches UC1
  whole, then C) and `test_aReleaseNeverClosesAConnectionThatMovedOn` (the
  release of A, decided while A was being sent, never begins C on that
  connection). Both failed before the fix (Completion evidence).
- After the fix, the strict three-capture raw S-N-002-01 benchmark
  (`--raw --cubes 3 --no-direct`) exited 0: Slicer, UC1 and UC2 received all
  three byte for byte under Slicer's three capture IDs, on one upstream
  connection, with every cube sent whole once and no consumer released. At
  most 2 cubes, 3679 MB, were held; peak private memory was 4423 MB.

Finding 2 was fixed with the sender change above: `waitForConsumers` fails on
an early stand-in exit and keeps its overall deadline, and both measurement
paths check the stand-in's shutdown exit code.

## Human approval

*Approved by the project owner on 2026-12-22 after the third review's fixes:
"commit the SLIA-047 changes change the card to done and push it to main and
prepare it to pr".* The owner chose completion over review when asked.

Not done: the manual verification steps 1-6 above (built application,
Ctrl+C stop, IUMA's app) and an independent AI review. The three reviews
under *Review findings* were supplied by the owner and do not stand for it.
Live acquisition with IUMA's app has no verification evidence.
