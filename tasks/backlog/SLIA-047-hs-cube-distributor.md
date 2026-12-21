---
id: SLIA-047
title: HS cube distributor - one client of the app, the same cube for Slicer, UC1 and UC2
status: backlog
branch:
priority: high
depends_on: SLIA-046
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0004, ADR-0006]
---

# SLIA-047 - HS cube distributor - one client of the app, the same cube for Slicer, UC1 and UC2

## Goal

A process outside Slicer receives each HS cube from the app's port 18946, gives
it a capture ID, and delivers it whole to three consumers. Slicer shows the cube
from the distributor as it shows it today from the app.

## Context

*Created on 2026-12-17* at the project owner's request; second of the eight
cards listed in `SLIA-046`. `ADR-0008` and the contract, written there, have to be
accepted and committed first.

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
- The stand-in `stratum_sim.iuma_app_standin` sends any recorded capture,
  float32 or uint16, with or without metadata (`--app-header`).
- `AssembledCube` keeps the origin and the detail of a cube, but not a capture
  ID or the other metadata.
- Sizes, computed: a 1080 x 1301 x 109 float32 cube is 613 MB; a raw 4096 x 2160
  x 109 uint16 cube is 1.93 GB.
- Memory is limited: 0.8 to 3.0 GB of RAM were free at the start of one
  measurement on this laptop (`docs/development/uc1_performance.md`).

## Requirements

### 1. The distributor

- A Python process under the repository `.venv`, outside `tools/simulators`,
  because it stays when the real app replaces the stand-in. Proposed:
  `tools/processing/stratum_processing/distributor.py`.
- It connects to the app as its one client on the cube port, keeps trying when
  nothing answers, and sends nothing to the app.
- Only a complete cube is distributed. An incomplete one is dropped, and the
  bands that are missing are named, as SLIAFlow does today.
- Complete means the contract's rule for where a capture begins and ends:
  bands 1 to N, each one the next, on one connection, and one sender's capture
  ID if the sender gives one. The capture ID is given only to such a cube.
- The rule goes into the shared `CubeAssembler`, so SLIAFlow's direct reception
  gets it too.
- Each complete cube gets a new capture ID. The same cube sent twice gets two.
- The cube goes to each consumer on its own port, with the contract's metadata
  and the sender's origin unchanged. A consumer that is slow, absent or leaves
  does not stop the others.
- Bands are queued one at a time, and the cubes held at once stay within the
  contract's limit. A cube that a slow consumer did not get whole is reported as
  skipped for it.
- The last cube is kept and sent once to a consumer that connects late, with
  its original capture ID.
- On a request from Slicer's Capture button, it sends the cube it holds with that
  capture ID to UC1 and UC2 again, marked as a request. If it no longer holds it,
  it says so.
- It accepts float32 and uint16, of any dimensions (`ADR-0006`). It does not
  calibrate (`SLIA-051`).
- The host and every port are settings. It listens on 127.0.0.1 by default.

### 2. No second copy of the reading code

- The distributor and SLIAFlow use one reader. Check at specification: load it
  from SLIAFlowLib as `check-captures.py` does, or move it to a package both
  import. A copy is not acceptable.

### 3. Slicer reads from the distributor

- The HS Cube port of the Connections panel, already a setting, is set to the
  distributor's. The received cube's node carries the distributor's capture ID.
- Connecting straight to the app keeps working until `SLIA-050`.

### 4. One command to start the session

- `scripts/development/run-separated-session.ps1` starts the stand-in and the
  distributor, shows which process wrote each line, and on Ctrl+C stops only
  the processes it started. `SLIA-048` and `SLIA-049` add UC2 and UC1.
- `-RealApp` leaves the stand-in out, for use with IUMA's app.

### 5. Measurements

- Time from the first band sent to the cube complete in Slicer, against a direct
  connection, and the distributor's peak memory, for a float32 1080 x 1301 cube
  and for a raw one.
- The same with one consumer that reads slowly while five cubes are sent. The
  peak memory is compared with the contract's limit.

## Out of scope

- Running UC1 or UC2; calibration; compression.
- Relaying LiveView or stereo.
- Listening on the network (`SLIA-053`).

## Files allowed

Proposed; confirmed at specification.

- `tools/processing/` (new: the distributor, its tests, README, requirements)
- `tools/simulators/stratum_sim/igtl_transport.py`, `contract.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowReceivedCube.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowLogic.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowTest.py`
- `scripts/development/run-separated-session.ps1` (new)
- `docs/development/openigtlink_setup.md`, `project_structure.md`
- `pyproject.toml`, `scripts/development/run-python-quality.ps1` (Ruff's
  `include` and targets: the coverage check fails on a new Python folder)
- `scripts/development/run-fast-checks.ps1` (the distributor's tests as a
  step, if they need no Slicer)

## Relevant skills and references

- Slicer skill, for the capture ID on the received node.
- `tools/simulators/README.md` (the sender's behaviour and its limits),
  `SLIA-018`, `SLIA-030`, `SLIA-036`.

## Implementation plan

To be written at specification.

## Acceptance criteria

To be written at specification. At least:

1. With three clients connected, each receives every band of a cube, equal byte
   for byte to the file on disk, with one and the same capture ID.
2. Two sends of one cube give two capture IDs.
3. A cube with missing bands reaches nobody, and the bands are named.
4. A client that connects after the cube was sent receives it with its original
   capture ID.
5. A client that leaves in the middle of a cube does not stop the other two.
6. The origin is `simulated` with the stand-in and `received` with
   `--app-header`.
7. SLIAFlow shows the cube received from the distributor, and Capture still runs
   on it.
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

To be written at specification. Proposed:

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1-6, 9, 10, 12 | Tests with small placeholder cubes on 127.0.0.1 | automated |
| 1 | One run with `S-N-002-04` and one with a 1080 x 1301 capture | scripted |
| 7 | A SLIAFlow test for the capture ID; a manual step in the built application | automated, manual |
| 8 | Manual step | manual |
| 11 | A run at full size with a deliberately slow client; the same logic with small cubes | scripted, automated |

## Manual verification

To be written at specification: one command, the cube seen in HS Cube, a Capture
on it, and a clean stop. The same with IUMA's app and Send Capture, if it is
available.

## Risks

- **Delay.** A cube is distributed only once complete, so it travels twice. The
  app took 12.3 s to send its raw cube; what the second trip adds is not known
  and is measured here.
- **Memory.** The distributor, UC1, UC2 and Slicer may each hold a cube: about
  2.5 GB in total for a float32 one, and more for a raw one. The distributor
  alone may hold three: 1.84 GB, or 5.8 GB of raw cubes, which is more than the
  memory measured free on this laptop. If it does not fit,
  consumers are served one after another or from a file; that goes back to the
  owner.
- pyigtl gives up a send after 10 ms when the client does not read
  (`openigtlink_setup.md`), so a busy consumer can lose its connection. It then
  gets the newest cube again from band 1, never the rest of the old one.
- If the app ever sends bands out of order, the new rule drops cubes that today
  are accepted. `SLIA-046` checks the order again first.

## Documentation impact

`tools/processing/README.md`, `openigtlink_setup.md` and `project_structure.md`.

## Completion evidence

## Review findings

## Human approval
