---
id: SLIA-052
title: The separated session under failures and over a long session, on one computer
status: backlog
branch:
priority: medium
depends_on: SLIA-049
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0004, ADR-0006]
---

# SLIA-052 - The separated session under failures and over a long session, on one computer

## Goal

The separated session behaves predictably when something goes wrong (a lost band,
a cut connection, a process that dies, captures in quick succession), recovers
without a restart, and lasts a long session. This is proven before `SLIA-050`
removes the in-Slicer runs.

## Context

*Created on 2026-12-17* at the project owner's request; one of the eight cards
listed in `SLIA-046`. *Changed on 2026-12-17* after a review: the part with a
second computer is now `SLIA-053`, because it depends on the parked `SLIA-041`
and this part needs neither cameras nor another computer.

- The stand-in can already leave bands out (`--drop-bands`). It cannot cut a
  connection in the middle of a cube or stop answering on request.
- This laptop's firewall has no rule for Python and asks when a program listens
  on the network. Everything in this card listens only on 127.0.0.1 and
  127.0.0.2.

## Requirements

### 1. Failures

Each case has one stated result on the panel, and the next good cube works
without restarting anything:

| Case | Expected |
| --- | --- |
| A band is missing | The cube reaches nobody; the bands are named |
| The app stops in the middle of a cube | The same; the distributor reconnects |
| The distributor stops and starts | Slicer, UC1 and UC2 reconnect on their own |
| UC1 or UC2 dies during a run | The panel says so; the other one goes on |
| Slicer closes and opens during a run | It receives the last cube and its results |
| A second cube arrives during a run | The run finishes; the newest waiting cube is next; those skipped are reported |
| A result arrives after a newer cube | It is not shown as current |
| Two captures of one size lose complementary bands (A1, A3, B2) | No cube; the missing bands are named |
| UC1's connection is cut after the third of its five images | Nothing changes on screen; on reconnecting, the five images of that run appear |
| UC1 or UC2 is restarted with its cube already done | One new run, with a new run ID; its complete result replaces the old one |
| Slicer reconnects after a finished run | The same result again; no new run |
| One consumer stops reading for longer than a cube takes | The others go on; its skipped cubes are reported; the distributor stays within the contract's memory limit |
| An app and a stand-in on the same port | The second one refuses to start and names the first |

The stand-in gains only the options needed to cause them.

### 2. A long session

- One session of at least 30 recorded captures in a row, at full size,
  alternating 1080 x 1080 and 1080 x 1301, in the built application: no mixed
  results, no process left behind, and no growth in memory.
- The memory of each process is written down after every cube. What counts as
  growth is fixed at specification, before the session.

### 3. The report for SLIA-050

- A table with each case and its result goes to the owner before `SLIA-050`
  starts. A case that fails is fixed here or has a card that `SLIA-050` waits
  for.

## Out of scope

- A second computer, and listening on the network (`SLIA-053`).
- Compressing the cube.
- Real cameras: their test belongs to `SLIA-041`.

## Files allowed

Proposed; confirmed at specification.

- `tools/processing/`
- `tools/simulators/stratum_sim/iuma_app_standin.py`, `igtl_transport.py`
- `tools/simulators/tests/`, `tools/simulators/README.md`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowConnections.py`,
  `SLIAFlowLogic.py`, `SLIAFlowWidget.py`, `SLIAFlowTest.py`
- `scripts/development/run-separated-session.ps1`
- `docs/development/openigtlink_setup.md`

## Relevant skills and references

- Slicer skill: connectors that lose and recover their server.
- `SLIA-016`, `SLIA-017`, `SLIA-018` (the same failures in the first producers).

## Implementation plan

To be written at specification.

## Acceptance criteria

To be written at specification. At least:

1. Each case of requirement 1 gives its expected result, followed by a good cube
   that works.
2. The session of requirement 2 ends with every result on its own cube, no
   process left and no growth in memory.
3. The owner has the table of requirement 3.

## Test plan

To be written at specification. Proposed:

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | One test per row of the table, on 127.0.0.1 and 127.0.0.2; the rows with Slicer also by hand | automated, manual |
| 2 | A script over the recorded captures, with SLIAFlow open in the built application | scripted |
| 3 | The owner | manual |

## Manual verification

To be written at specification, on the built application: the rows of the table
that an operator would see, each followed by a good cube.

## Risks

- Some failures are hard to cause at an exact moment. The stand-in's new options
  cause them by band or image number, not by time.
- The long session needs the memory that `SLIA-047` measures. If it does not fit
  on this laptop, that goes back to the owner before `SLIA-050`.

## Documentation impact

`openigtlink_setup.md` and both tool READMEs.

## Completion evidence

## Review findings

## Human approval
