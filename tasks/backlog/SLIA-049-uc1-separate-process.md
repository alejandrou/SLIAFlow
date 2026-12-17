---
id: SLIA-049
title: UC1 as a separate process, with its five images received and shown in Slicer
status: backlog
branch:
priority: medium
depends_on: SLIA-048, SLIA-042
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0003, ADR-0004, ADR-0006]
---

# SLIA-049 - UC1 as a separate process, with its five images received and shown in Slicer

## Goal

A cube sent by the app's stand-in reaches a UC1 process outside Slicer, which
classifies it on the GPU and sends back its five images. Slicer shows them in
Tumour Delineation. With this card, the whole stream runs as in the project.

## Context

*Created on 2026-12-17* at the project owner's request; fourth of the eight
cards listed in `SLIA-046`.

- It repeats for UC1 what `SLIA-048` builds for UC2: the process, the status
  messages, the reception and the capture ID rule. What is new is below.
- UC1 writes five images that count as one result: `pca.bmp`, `svm.bmp`,
  `knn.bmp`, `kmeans.bmp` and `imageRGB.bmp`. `ADR-0003` decision 5 accepts them
  together or not at all.
- UC1 needs its own input: the 109 bands mapped onto the model's 93 and written
  under the staged build (`SLIAFlowUc1Input.writeUc1Input`, `ADR-0004`
  decision 4). `SLIAFlowUc1Run.py` holds the checks of the build, model, paths
  and outputs. It needs Qt only to start the program.
- It takes 2.0 to 2.8 s per capture in the recorded check of the 16 captures
  (`docs/development/capture_compatibility.md`).
- **UC1 exits normally after running out of GPU memory, with images that mean
  nothing** (`docs/development/uc1_performance.md`). `SLIA-042` fixes it. It goes
  first because this process would otherwise send those images as a result.
- UC1's K-means puts a few border pixels in another cluster on each run: 0.004
  to 0.010 % of pixels in `kmeans.bmp` and 0.0004 to 0.002 % in `imageRGB.bmp`,
  measured on one capture. Two correct runs are therefore not identical in those
  two images. Whether this process adds a difference has to be checked on one and
  the same run, not between two.
- `SLIA-044` evaluates another UC1 build. This card uses whichever build is
  adopted when it starts.

## Requirements

### 1. The UC1 process

- As the UC2 process, on its own ports, with today's checks shared and not
  copied, and with the failures of `SLIA-042`.
- The five images are sent only after all five have been checked, each with the
  capture ID, the run ID, its file name, its number and the number of images in
  the result.
- A cube that arrives during a run waits. If several do, the newest is next and
  the others are reported as skipped.
- The run is killed on timeout and when the process stops, and the build lock is
  released.

### 2. Reception in Slicer

- The Connections panel gains a UC1 row.
- The result changes only when all five images of one run have arrived and
  passed today's checks. Until then the previous result stays, marked as
  previous.
- If the connection is cut after some of the five, those are discarded. The
  process sends the five again on reconnecting. Images of two runs are never
  joined, even when the capture is the same.
- The panel's image selector, provenance and status text work as today.
- A failure shows UC1's reason.

### 3. UC1 and UC2 independent of each other

- Either one can be stopped, fail or be missing without affecting the other.

### 4. Measurements

- Time from the last band sent by the stand-in to the result on screen, against
  the in-Slicer run on the same cube. Peak memory of the whole session.

## Out of scope

- Any change to UC1, its patches or its model.
- Sending probabilities or class numbers: UC1 does not export them.
- Drawing the result over the cube (`ADR-0007`, proposed).
- Running UC1 on another computer (`SLIA-053`).

## Files allowed

Proposed; confirmed at specification.

- `tools/processing/`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowUc1Run.py`,
  `SLIAFlowUc1Input.py`, `SLIAFlowConnections.py`, `SLIAFlowLogic.py`,
  `SLIAFlowParameterNode.py`, `SLIAFlowWidget.py`, `SLIAFlowTest.py`
- `extensions/SLIAFlow/SLIAFlow/Resources/UI/SLIAFlow.ui`
- `extensions/SLIAFlow/README.md`
- `scripts/development/run-separated-session.ps1`
- `docs/architecture/SLIAFLOW_UC1_IMAGE_CONTRACT.md`
- `docs/development/openigtlink_setup.md`, `uc1_local_build.md`

## Relevant skills and references

- Slicer skill, as in `SLIA-048`.
- `SLIA-013` and the retired `uc1_runner.py` (Git history, before `ad04543`):
  it ran UC1 as a separate process on another kind of cube. Useful for its
  lessons; today's checks are the ones that apply.
- `SLIA-027`, `SLIA-033`, `SLIA-042`.

## Implementation plan

To be written at specification.

## Acceptance criteria

To be written at specification. At least:

1. On `S-N-002-04`:
   - the input cube this process writes for UC1 is equal, byte for byte, to the
     one the in-Slicer run writes;
   - the pixels of the five images in Slicer equal those decoded from the five
     files that same run wrote, with no tolerance, `kmeans` and `imageRGB`
     included;
   - `pca`, `svm` and `knn` equal those of the in-Slicer run;
   - `kmeans` and `imageRGB` are within the limit fixed at specification by the
     method of `SLIA-050`, requirement 1.
2. One cube sent, or one press of Capture, gives one UC1 run, and one result of five images with one
   capture ID and one run ID.
3. A result with a missing or wrong image changes nothing on screen, and the
   panel says why.
4. Three cubes sent during one run: the run finishes, the third is next, and the
   second is reported as skipped.
5. A GPU failure reaches the panel as a failure, never as images.
6. With UC1 stopped, UC2's map still appears, and the other way round.
7. Stopping the session during a run leaves no UC1 process and no lock.
8. A connection cut after the third image changes nothing on screen; after it
   comes back, the five images of that run appear. UC1 restarted in the middle of
   a result gives a new run, and none of its images is joined to the old ones.

## Test plan

To be written at specification. Proposed:

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | A run on `S-N-002-04`: input hash, pixels of the same run, and the comparison with in-Slicer runs | scripted |
| 2-5, 8 | Tests with a fake UC1 program and placeholder cubes | automated |
| 6, 7 | Tests, and manual steps in the built application | automated, manual |

## Manual verification

To be written at specification, on the built application: one command, two
captures of different sizes, each of the five images chosen, UC1 stopped and
started, and the session stopped during a run.

## Risks

- Memory: see `SLIA-047`. UC1 also writes a second, mapped cube to disk.
- The GPU is shared with Slicer and the desktop, as today.

## Documentation impact

The module README, `tools/processing/README.md`, the UC1 image contract,
`openigtlink_setup.md` and `uc1_local_build.md`.

## Completion evidence

## Review findings

## Human approval
