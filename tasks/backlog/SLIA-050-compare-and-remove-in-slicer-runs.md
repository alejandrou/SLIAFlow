---
id: SLIA-050
title: Compare the separate processes with the in-Slicer runs on every capture, then remove the in-Slicer runs
status: backlog
branch:
priority: medium
depends_on: SLIA-052
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0003, ADR-0004, ADR-0006]
---

# SLIA-050 - Compare the separate processes with the in-Slicer runs on every capture, then remove the in-Slicer runs

## Goal

Proof that the separate processes give the same results as the in-Slicer runs on
all the captures in `input/`, as far as the pixels Slicer shows. After it, and
only with the owner's agreement, the in-Slicer runs are removed and Slicer is
only the viewer.

## Context

*Created on 2026-12-17* at the project owner's request; one of the eight cards
listed in `SLIA-046`. It goes after `SLIA-052`: the way of working that exists
today is not removed until the new one has been seen to recover from failures and
to last a long session.

- `SLIA-048` and `SLIA-049` leave two ways of running UC1 and UC2. Keeping both
  means two sets of code and tests for one purpose, and the owner's rule is to
  keep no unused features.
- `check-captures.py` already runs both builds on the 16 captures and checks
  them against independent calculations
  (`docs/development/capture_compatibility.md`). It does not go through any
  network or through Slicer.
- UC1's `kmeans.bmp` and `imageRGB.bmp` differ slightly between two correct runs
  (0.004 to 0.010 % and 0.0004 to 0.002 % of pixels, measured on one capture,
  `docs/development/uc1_performance.md`). A limit taken from two runs is not
  safe: they can agree by chance, set it to zero and fail a correct third run.
- Removing the in-Slicer runs also removes the one way of working with no other
  process: opening the application, choosing a recorded capture and pressing
  Capture.

## Requirements

### 1. The comparison

- A script sends every capture in `input/` through the stand-in, the distributor
  and the two processes to **SLIAFlow in the built application**. What is compared
  is what its panels show: the pixels and the capture ID of the volume nodes
  assigned to HS Cube, Tumour Delineation (each of its five images) and Enhanced
  Vascularization, read inside that application. A copy read from the socket by a
  test client does not count.
- **The path changes nothing. No tolerance.** For each capture:
  - the cube in Slicer, and the input file each process writes for its algorithm,
    equal those of the direct path;
  - every image in Slicer equals the pixels decoded from the file that the same
    run wrote, `kmeans` and `imageRGB` included;
  - the cube and its six images carry one capture ID, and each algorithm's images
    one run ID.
- **The same result as a direct run of the same build.** UC2's map, and UC1's
  `pca`, `svm` and `knn`, must be identical. `kmeans` and `imageRGB` have a limit
  on the share of pixels that differ:
  - The method is written in this card, with its numbers, before the first
    comparison, and is not changed after seeing the results.
  - Proposed: five direct runs per capture, and the largest difference among
    their ten pairs. The limit is twice that difference, and never less than the
    largest figure recorded today (0.010 % for `kmeans`, 0.002 % for `imageRGB`).
    The separate run is compared with each of the five.
  - It is tried first on direct runs alone: a sixth one has to pass on every
    capture. If it does not, the method is wrong, not the run.
- It writes a table per capture: results equal or not, and times by step. A
  capture that fails is a row, not the end of the run.

### 2. The owner's decision

- The table goes to the owner. Nothing is removed before the owner answers.
- If a capture does not match, the card stops and the difference is explained
  first.
- The owner also gets the results of `SLIA-052`. A case that failed there and was
  not fixed stops the removal.

### 3. The removal

- Slicer no longer starts UC1 or UC2. The code, settings, controls and tests
  that only served that are deleted. The checks the processes use move beside
  them, with their tests.
- The setting of `SLIA-048` that chooses where UC1 and UC2 run goes away.
- The Capture button stays, and only has the cube on HS Cube sent to the UC1 and
  UC2 processes. Freezing the live view and saving its PNG are deleted, with their
  tests. The Recorded capture list goes away: the capture is the one the app, or
  the stand-in, sends (`SLIA-046`, open decisions 2 and 3).
- `check-captures.py`, `check-uc1.py`, `check-uc2.py`, `measure-uc1.py` and
  `measure-capture.py` keep working, or the card says which is retired and why.
- Documents describe one way of running.

## Out of scope

- Improving UC1, UC2 or their times.
- Any judgement of whether a classification is right: equal results mean that
  the transport changes nothing (`ADR-0004` decision 5).

## Files allowed

Proposed; confirmed at specification. The removal touches most of SLIAFlowLib,
so the exact list is fixed after requirement 1.

- `scripts/development/check-separated-session.py` (new)
- `scripts/development/check-captures.py`, `check-uc1.py`, `check-uc2.py`,
  `measure-uc1.py`, `measure-capture.py`
- `tools/processing/`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/*.py`
- `extensions/SLIAFlow/SLIAFlow/Resources/UI/SLIAFlow.ui`
- `extensions/SLIAFlow/SLIAFlow/CMakeLists.txt`
- `extensions/SLIAFlow/README.md`
- `docs/architecture/`, `docs/development/`, `docs/slicer/`

## Relevant skills and references

- Slicer skill for the module changes.
- `SLIA-039` (how earlier features were removed with their tests), `SLIA-040`.

## Implementation plan

To be written at specification. The comparison is done and shown before any
file is deleted.

## Acceptance criteria

To be written at specification. At least:

1. All the captures in `input/` match under both rules of requirement 1, read in
   the built application.
2. The owner's answer is written in this card, with its date, before the
   removal.
3. A search finds no code in the module that starts the UC1 or UC2 programs,
   freezes the live view or saves its PNG, and no setting, control, test or text
   about it.
4. In the built application, a cube sent by the stand-in shows the cube, the five
   UC1 images and the UC2 map.
5. The remaining check scripts pass.

## Test plan

To be written at specification. Proposed:

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `check-separated-session.py`, with SLIAFlow open in the built application; it is shown to fail with one pixel changed and with another cube's capture ID | scripted |
| 2 | The owner | manual |
| 3 | A search, and the complete test suite in both targets | scripted |
| 4 | Manual step | manual |
| 5 | Each script, run once | scripted |

## Manual verification

To be written at specification, on the built application, with at least one
capture of each size: the owner sees the cube, the five UC1 images and the UC2 map
on screen before the removal, and again after it.

## Risks

- Without the in-Slicer runs, a demo needs several processes. One command starts
  them (`SLIA-047`), but the application no longer works alone. The owner
  accepted this on 2026-12-17 (`SLIA-046`, open decision 6).
- `SLIA-009`'s runbook describes Capture inside Slicer. It is better written
  after this card.

## Documentation impact

Every document that describes Capture running UC1 and UC2 inside Slicer.

## Completion evidence

## Review findings

## Human approval
