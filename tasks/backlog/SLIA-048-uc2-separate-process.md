---
id: SLIA-048
title: UC2 as a separate process, with its map received and shown in Slicer
status: backlog
branch:
priority: medium
depends_on: SLIA-047
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0003, ADR-0004, ADR-0006]
---

# SLIA-048 - UC2 as a separate process, with its map received and shown in Slicer

## Goal

A cube sent by the app's stand-in reaches a UC2 process outside Slicer, which
runs the enhancement and sends its map back. Slicer shows the map in Enhanced
Vascularization with no button pressed. This is the first complete path:
stand-in, distributor, algorithm, Slicer.

## Context

*Created on 2026-12-17* at the project owner's request; third of the eight cards
listed in `SLIA-046`.

- UC2 goes before UC1 because it is simpler: one PNG per cube, and 0.2 to 0.3 s
  per capture in the recorded check of the 16 captures
  (`docs/development/capture_compatibility.md`).
- `uc2_bvmap.exe` takes a folder and reads `LCTF_Calibrated_Cube_Single.hdr` and
  `.dat` in it, so the process has to write each received cube to disk.
- The checks around a run exist in `SLIAFlowUc2Run.py`: the fixed bands at 480,
  540 and 710 nm, a fresh output, error lines read whatever the exit code (UC2
  exits 0 after several failures), and a build lock. Nothing in that file
  imports Slicer. It starts the program through `OwnedProcess` in
  `SLIAFlowUc1Run.py`, which uses Qt's `QProcess`.
- `SLIAFlowLogic.acceptVascularMap` checks the map and shows it with its
  provenance. It takes the capture ID from the caller.
- OpenIGTLinkIF copies a message's metadata onto the node and never removes a
  key that a later message leaves out. `SLIAFlowConnections` already clears them
  when a sender leaves.

## Requirements

### 1. The UC2 process

- In `tools/processing/`, a client of the distributor and the server of its own
  results, as the contract says.
- For each cube: write it to a working folder under `build/`, never in `input/`;
  apply today's checks; run `uc2_bvmap.exe`; check the map; send it with the
  cube's capture ID; delete the working cube.
- The reading, the checks and the run limits are today's code, shared and not
  copied. Only the part that starts the program changes, to one that needs no
  Qt.
- A cube UC2 cannot take (raw uint16, other wavelengths, other bands) is
  refused with today's reason. The process goes on to the next cube.
- Waiting, running, finished and failed are sent as status, with the capture ID
  and the run time.
- When Slicer connects late, the last result or failure is sent again, with its
  run ID. A cube already finished is not run again; after a restart of the
  process it is, as a new run (the contract's rules for replays).
- The run is killed on timeout and when the process stops, and the build lock is
  released.

### 2. Reception in Slicer

- The Connections panel gains a UC2 row: host, port, state, last message.
- A map is checked before it is shown: RGB uint8, the size of its cube, and a
  capture ID. It goes into the module's own volume, as today.
- **Same capture.** A map whose capture ID is that of the cube on HS Cube is
  shown as current. A map that arrives before its cube waits for it. One of an
  earlier cube never replaces the current one.
- When a new cube arrives, the previous map is cleared, as Capture does today.
- The panel says what UC2 is doing, and gives its reason when it fails.
- An OpenIGTLinkIF connector or the module's own reader: check at specification
  which one keeps the metadata of each message reliably.

### 3. Both ways of running, until SLIA-050

- A setting chooses where UC1 and UC2 run: inside Slicer, as today and by
  default, or in separate processes. With separate processes, Slicer starts
  neither program itself.
- With separate processes, Capture only asks the distributor to send the cube on
  HS Cube to them. It does not freeze the live view or save a PNG. It is disabled,
  with the reason, when there is no cube or no distributor.
- Until `SLIA-049` is done, choosing separate processes leaves Tumour
  Delineation black and the panel says why.

## Out of scope

- UC1 (`SLIA-049`), calibration (`SLIA-051`).
- Any change to UC2 or its patches.
- StO2: there is no producer.
- Drawing the map over another image.

## Files allowed

Proposed; confirmed at specification.

- `tools/processing/`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowUc2Run.py`, `SLIAFlowUc1Run.py`
  (only to separate what needs Qt)
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowConnections.py`,
  `SLIAFlowLogic.py`, `SLIAFlowParameterNode.py`, `SLIAFlowWidget.py`,
  `SLIAFlowTest.py`
- `extensions/SLIAFlow/SLIAFlow/Resources/UI/SLIAFlow.ui`
- `extensions/SLIAFlow/README.md`
- `scripts/development/run-separated-session.ps1`
- `docs/development/openigtlink_setup.md`, `uc2_local_build.md`

## Relevant skills and references

- Slicer skill: OpenIGTLinkIF incoming nodes, events and metadata.
- `SLIA-021` (UC2 in Slicer), `SLIA-035` (Connections), `SLIA-036` (reception),
  `docs/development/uc2_changes.md`.

## Implementation plan

To be written at specification.

## Acceptance criteria

To be written at specification. At least:

1. On `S-N-002-04`, two separate checks: in the UC2 process, the PNG file that
   UC2 wrote has the recorded SHA-256; in Slicer, the pixels of the received
   node equal, one by one, the pixels decoded from that same PNG.
2. One cube sent gives exactly one UC2 run and one map, with one capture ID and
   one run ID. Slicer reconnecting causes no second run.
3. Two different captures in a row: each map appears only with its own cube,
   also when the first map arrives late.
4. A raw uint16 cube is refused with its reason on the panel, and the next
   float32 cube runs.
5. UC2 stopped and started again: Slicer says so and recovers without a restart.
   The replayed cube gives one new run, and its map replaces the old one.
6. Slicer opened after the run: the cube and its map appear.
7. With in-Slicer runs chosen, everything works as before.
8. Nothing is written in `input/`, and stopping leaves no UC2 process and no
   lock.
9. With separate processes, one press of Capture gives one new UC2 run on the cube
   shown, and its map with that cube's capture ID. The live view goes on and no
   PNG is saved.

## Test plan

To be written at specification. Proposed:

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | A run on `S-N-002-04`: the file's hash in the process, decoded pixels in Slicer | scripted |
| 2-4, 8, 9 | Tests with a fake UC2 program and placeholder cubes | automated |
| 3 | SLIAFlow tests with messages in both orders | automated |
| 5, 6 | Manual steps | manual |
| 7 | The existing SLIAFlow tests | automated |

## Manual verification

To be written at specification, on the built application: one command, two
captures of different sizes sent one after another, UC2 stopped and started,
Slicer opened late.

## Risks

- The map may arrive before the cube: UC2 is fast and Slicer receives 613 MB.
  Requirement 2 covers it.
- Two ways of running at once means more tests for a while. `SLIA-050` ends it.

## Documentation impact

The module README, `tools/processing/README.md`, `openigtlink_setup.md` and
`uc2_local_build.md`.

## Completion evidence

## Review findings

## Human approval
