---
id: SLIA-046
title: UC1 and UC2 as separate processes - the decision (ADR-0008) and the message contract
status: completed
branch: feature/SLIA-046-separate-processes-decision-and-contract
priority: high
depends_on: SLIA-040, SLIA-043
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0003, ADR-0004, ADR-0006, ADR-0008]
---

# SLIA-046 - UC1 and UC2 as separate processes - the decision (ADR-0008) and the message contract

## Goal

An accepted ADR that takes UC1 and UC2 out of Slicer, and one written contract
of what travels between the processes: ports, device names, capture ID,
results, status and errors. No code.

This is the first of eight cards, in this order: `SLIA-046` (decision),
`SLIA-047` (distributor), `SLIA-048` (UC2), `SLIA-049` (UC1), `SLIA-052`
(failures and a long session on one computer), `SLIA-050` (comparison and
removal of the in-Slicer runs), `SLIA-051` (raw cube calibration) and
`SLIA-053` (a second computer).

## Context

*Created on 2026-12-17* at the project owner's request: UC1 and UC2 separate
from Slicer, so that the simulated data stream from the cameras to Slicer is as
close to the project as possible. *Changed on 2026-12-17* after a review of the
backlog: capture boundaries, runs, replays and queues are part of the contract,
and `SLIA-043` goes first.

- The WP2 deck, page 11 (`workspace/references/`, gitignored), shows this
  workflow: the acquisition app gives the HS cube to independent UC1 and UC2
  processes over TCP/IP, and their results go to a Slicer-based viewer over
  OpenIGTLink. The meeting notes add that they first run on one machine and may
  move to another later.
- Today `ADR-0003` decision 1 has SLIAFlow run UC1 itself, and its decision 2
  keeps OpenIGTLink out of the operator workflow. `ADR-0004` decision 2 brought
  the links back for the app only: "the in-Slicer UC1 run still uses no network
  hop". `SLIA-021` runs UC2 inside Slicer the same way.
- This project had separate producers before. `SLIA-028` removed them because
  the owner then wanted one application with no console windows. The reason to
  return is different: fidelity to the project's architecture.
- `ADR-0003` rejected links served by Slicer because
  `vtkMRMLIGTLConnectorNode::PushNode` drops the metadata. That does not apply
  here: the senders are outside Slicer, and `igtl_transport` sends metadata at
  header version 2.
- IUMA's app serves one client per port (seen in its binary; not exercised by a
  measurement). Three consumers need the cube: Slicer, UC1 and UC2. Our own
  transport also serves one client per port (`SLIA-018`).
- The app sends no metadata, its timestamp is 0, and nothing marks the end of a
  cube (`docs/hardware/acquisition_app_and_hardware.md` section 4.1). Two sends
  of one cube cannot be told apart, so the capture ID has to be made on our
  side.
- **Today's assembler can mix two captures into one cube.** Checked on
  2026-12-17 by calling `CubeAssembler.accept` with 3-band cubes of one size,
  each band less than 10 s after the one before:

  | Bands that arrive | Result |
  | --- | --- |
  | A1, A3, B2 | One "complete" cube: A, B, A |
  | A1, A2, B3 | One "complete" cube: A, A, B |
  | A1, A3, B1, B2, B3 | A is dropped; B is complete and correct |

  It takes two captures with bands missing in exactly complementary places. A
  capture ID given after assembly would hide it: every later check would agree
  on the ID of a mixed cube. The in-Slicer reception has the same fault today.
- In the one measured cube the app sent its bands in order, 1 to 109.
- `docs/` is ignored by Git since `d1bbb1d`. An ADR written there is not
  versioned, so `SLIA-043`, which tracks `docs/` again, goes first.

## Requirements

### 1. ADR-0008

It records these proposed decisions, each one open to the owner's change:

1. **UC1 and UC2 each run in a process of their own**, outside Slicer. Slicer
   shows what it receives and starts no algorithm.
2. **A distributor is the one client of the app's HS cube port.** It assembles
   each cube, gives it a capture ID and sends it to Slicer, UC1 and UC2.
   LiveView (18944) and stereo (18945) go from the app straight to Slicer.
3. **A complete cube from the app starts UC1 and UC2.** Slicer's Capture button
   sends them the cube on HS Cube too, and does nothing else (open decision 2).
4. **A result is shown as current only when its capture ID is that of the cube
   on HS Cube.** Any other is marked as previous or not shown.
5. **Everything runs on this laptop first.** Every host and port is a setting.
6. **The in-Slicer runs are removed once the separate processes match them on
   all the captures (`SLIA-050`).** The two paths exist together only until
   then.
7. **The app, real or simulated, is replaceable.** Nothing after port 18946
   knows which one is sending, except by the provenance the sender declares.

It names what it supersedes in `ADR-0003`, `ADR-0004` and `ADR-0006`
and what stays: provenance, five UC1
outputs accepted together or not at all, no alteration of algorithm pixels, and
the non-clinical notice. It records the alternatives: Slicer relays the cube;
UC1 and UC2 each connect to the app; the processes share the cube through a
folder on disk.

### 2. The message contract

One document, `docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md`, with a
version number, covering:

- **Ports.** Proposed, to be checked for clashes:

  | Port | Server | Client | Content |
  | --- | --- | --- | --- |
  | 18944-18946 | App or stand-in | Slicer (LiveView, stereo), distributor (cube) | As today |
  | 18951 | Distributor | Slicer | Cube |
  | 18952 | Distributor | UC1 | Cube |
  | 18953 | Distributor | UC2 | Cube |
  | 18954 | UC1 | Slicer | Results and status |
  | 18956 | UC2 | Slicer | Results and status |

  18948 and 18949 stay reserved (`contract.RESERVED_PORTS`).
- **Cube.** The app's own form, one IMAGE per band as a sub-volume of the whole
  cube, with header version 2 metadata: capture ID, band number, wavelength,
  origin and detail.
- **Capture ID.** A new `uuid4().hex` per complete cube, never reused, carried
  by every message derived from that cube. It says which cube a message belongs
  to. It does not prove that the cube came from one capture: that is the next
  item.
- **Where a capture begins and ends.** What the app's stream can establish, and
  what the distributor does. Proposed:

  | What arrives | What it establishes | What the distributor does |
  | --- | --- | --- |
  | Bands 1 to N, each one the next, on one connection | One cube, except for the last row | Distributes it |
  | A band that is not the next one | A band was lost, or another cube began | Drops the cube and names its missing bands; band 1 starts a new cube |
  | Another size, type or connection, or 10 s of silence | The cube ended | Drops it if incomplete |
  | A capture that loses its last bands, then one that loses exactly the bands before them (A1, A2, B3) | Nothing: it looks like one cube | Cannot detect it. The limit is written in the ADR (open decision 5) |

  With this rule a cube whose bands arrive out of order is dropped, although
  today's assembler accepts it. At specification, check again that the app
  sends in order, also with cameras if they are available.
- **A sender's own capture ID.** Optional, in header version 2 metadata. When it
  is there, every band of a cube must carry the same one, which closes the last
  row if the ID is unique to the sender's capture. The stand-in adds it under
  `SLIA-047`. Asking IUMA for it is pending (open decision 5).
- **Results.** One RGB uint8 IMAGE per file the algorithm writes: UC1's five
  BMPs and UC2's one PNG, pixel for pixel, with capture ID, run ID, output file
  name, its number and the number of images in the result, origin and detail.
- **Runs.** Each offer carries a work ID that survives retransmission, and each
  run gets a new run ID made by the worker. Validate the full result bundle
  against the worker, capture, work and run IDs.
- **Status and errors.** Waiting, receiving, running, finished, failed and
  skipped, with the capture ID, the reason and the run time. STATUS or STRING
  is chosen at specification, after checking what OpenIGTLinkIF does with each.
- **Late clients and replays.** Proposed:
  - A client that connects late gets the latest complete cube, work offer or
    terminal outcome on that link, with the original IDs.
  - UC1 or UC2 keeps its running and waiting offers and latest terminal
    outcome. Replaying a retained work ID does not start another run.
  - One that was restarted, or stopped in the middle of a run, has no finished
    result. The replay starts a new run, with a new run ID.
  - Slicer ignores a cube or a result it already shows. A complete result of a
    newer run on the same cube replaces the older one.
  - A distributor that was restarted has no last cube, and waits for the app.
- **Capture in Slicer.** Pressing it asks for the cube on HS Cube to be sent to
  UC1 and UC2. Proposed: Slicer sends a short request with the capture ID, and the
  distributor, which already holds that cube, sends it. The cube does not go back
  through Slicer. A request is a new run, also for a cube already finished, and
  waits like any other cube if a run is in progress. The request ID becomes
  the rerun's work ID. The distributor acknowledges acceptance or refusal on
  18951.
- **Partial results.** A result cut before completion is discarded whole. On
  reconnect, the worker replays its latest terminal outcome. If it is the
  same result, it retains its run ID.
- **Overlaps.** What happens when a cube arrives during a run. Proposed: the run
  finishes, the newest waiting cube is next, and a cube passed over is reported.
- **Queues and memory.** pyigtl queues at most 100 messages and drops the oldest
  without saying so, and a cube has 109 bands. Proposed:
  - A sender queues a band only after the one before was written
    (`writtenMessageCount`), as the stand-in does.
  - The distributor holds at most three cubes, shared by all its consumers: the
    one being received, the newest complete one, and one older one still being
    sent. That is 1.84 GB for 1080 x 1301 float32 and 5.8 GB for raw cubes.
  - Bound bytes before allocating and use a send-progress timeout. A blocked
    consumer can lose its in-flight send without blocking other clients.
  - `SLIA-047` measures peak memory and sets the default byte and timeout limits.
- **Provenance.** The origin the sender declared travels unchanged: `simulated`
  for the stand-in, `received` when nothing is declared.

### 3. Related documents

The roadmap lists the eight cards and the target architecture. Append
`ADR-0008` to the existing supersession lists in `ADR-0003` and `ADR-0004`
on acceptance. The proposed `ADR-0006` back-reference requires an approved
addition to this card's Files allowed list.

## Open decisions for the owner

1. The seven decisions of requirement 1.
2. **What happens to the Capture button.** Today it also freezes the live view
   and saves a PNG of the live frame. **Owner, 2026-12-17:** acquiring belongs to
   the acquisition app, whose capture starts the workflow. The Capture button
   stays in Slicer, with its name, and only sends the image to the UC1 and UC2
   processes. It no longer freezes the live view or saves a PNG. "The image" is
   read here as the HS cube shown on HS Cube, which is what both need. The owner
   confirmed the same day that both ways start them: a cube arriving from the app,
   without the button, and the button (decision 3 of requirement 1).
3. **Who picks the recorded capture.** **Owner, 2026-12-17:** the capture is the
   one the acquisition app sends. In the simulation the stand-in takes the app's
   place and is told which one to send. Slicer's Recorded capture list goes away
   in `SLIA-050`.
4. Whether the contract is shown to IUMA and BSC before it is implemented.
   **Owner, 2026-12-17:** not needed. The link is OpenIGTLink, which has already
   been discussed with them.
5. Whether IUMA is asked for a capture ID or an end-of-cube mark. **Owner,
   2026-12-17: left pending.** Captures will be sent one at a time, each on its
   own, so two are not expected to overlap. The rule of bands 1 to N stays, and
   the case it cannot detect is recorded as a known limit.
6. Whether a demo mode with Slicer alone is kept. **Owner, 2026-12-17:** no. One
   command starts the session (`SLIA-047`).

## Out of scope

- Any code.
- Changes to IUMA's app, and to UC1 or UC2 themselves.
- New outputs such as probability maps or StO2: the partners have not delivered
  them.

## Files allowed

Confirmed at specification on 2026-12-21.

- `docs/architecture/decisions/ADR-0008-uc1-and-uc2-as-separate-processes.md`
  (new)
- `docs/architecture/decisions/ADR-0003-integrated-capture-and-uc1-in-slicer.md`,
  `docs/architecture/decisions/ADR-0004-iuma-lctf-cube-and-acquisition-app.md`
  (front matter and Status section only, on acceptance)
- `docs/architecture/decisions/ADR-0006-several-captures-any-dimensions.md`
  (front matter and Status section only, on acceptance). Added on 2026-12-21
  with the owner's approval of the reviewed `ADR-0008`, which supersedes part
  of it.
- `docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md` (new)
- `docs/architecture/SLIAFLOW_IMPLEMENTATION_ROADMAP.md`
- `tasks/active/SLIA-046-separate-processes-decision-and-contract.md` (this
  card)

## Relevant skills and references

- Slicer skill: what OpenIGTLinkIF does with incoming STATUS, STRING and IMAGE
  metadata.
- `SLIA-016`, `SLIA-017` and `SLIA-018` (problems met with separate producers),
  `SLIA-028`, `SLIA-030`, `SLIA-036`.
- `ADR-0001` and `ADR-0002` for the capture identity rules of the first design.

## Implementation plan

Written at specification on 2026-12-21. What the specification checked:

- **Ports.** The working copy of the SlicerOpenIGTLink command round-trip
  test binds 18955. UC2 moves to 18956 in the draft. The collision check
  covers the five defaults in the port table. The retired ports 18947 and
  18950 stay unused, and 18948 and 18949 stay reserved.
- **App band order.** The one measured cube arrived in order, 1 to 109, with
  at most 0.16 s between bands (`acquisition_app_and_hardware.md` section
  4.1). No camera was connected, so it was not checked again; the contract
  hands that check to `SLIA-047`.
- **STATUS or STRING.** STRING. pyigtl has no STATUS message, and
  `igtl_transport` already has `sendString` and `receiveStrings`.
  OpenIGTLinkIF (`vtkMRMLIGTLConnectorNode.cxx` in SlicerOpenIGTLink) makes a
  `vtkMRMLTextNode` from a STRING and a `vtkMRMLIGTLStatusNode` from a STATUS,
  and copies metadata of every message type to `OpenIGTLink.<key>`
  attributes. For the new processing links, decode each version 2 message
  directly so status metadata and same-device images are preserved.
- **Capture request.** Slicer sends `CaptureRequest` on its 18951 socket and
  receives `CaptureReply` there. The existing HS Cube reader needs framed
  status reception and request writing.

Steps:

1. Write `ADR-0008` as **proposed**, with the seven decisions, the known limit,
   what it supersedes, what stays and the alternatives.
2. Write the contract, version 0.1 draft, covering every item of requirement
   2, with the device names, metadata keys and messages chosen above.
3. Add the target architecture and the eight cards to the roadmap's Next
   section, and drop `SLIA-042`, which is completed.
4. Run the port search again on the finished documents.
5. Give both documents to the owner. On acceptance: set `ADR-0008` to
   accepted, raise the contract to 1.0, and add `superseded_in_part_by:
   ADR-0008` and one Status line to `ADR-0003` and `ADR-0004`.
6. Commit only when the owner authorizes it (acceptance criterion 5).

## Acceptance criteria

1. `ADR-0008` exists, names what it supersedes and what stays, and the owner
   has accepted it.
2. The contract covers every item of requirement 2, and no proposed port is
   used or reserved by something else in the repository.
3. Each open decision has the owner's answer written down.
4. `ADR-0003` and `ADR-0004` point to `ADR-0008` only after its acceptance.
5. `git ls-files` lists `ADR-0008` and the contract, and both are committed.
   `SLIA-047` is not activated before that.

## Test plan

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1, 3, 4 | Owner review, steps 1–4 and 6 below | manual |
| 2 | A search of the repository for each proposed port | scripted |
| 5 | `git ls-files` and `git log` on both files, after the owner authorizes the commit | scripted |

No automated test is added or changed: the card has no code. The Slicer test
runs and the Python quality script do not cover Markdown and are not needed
for this card.

## Manual verification

No Slicer session is needed.

| # | Step | Expected | Result |
| --- | --- | --- | --- |
| 1 | Read `docs/architecture/decisions/ADR-0008-uc1-and-uc2-as-separate-processes.md` | Seven proposed decisions, the known limit, supersession scope and alternatives | |
| 2 | Accept, change or refuse each of the seven decisions | Answers recorded under Human approval | |
| 3 | Read `docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md` against requirement 2 | Each required item is covered | |
| 4 | Trace an automatic offer, a reconnect replay and a Capture rerun through the contract | The replay keeps its work ID; the rerun changes its work ID and keeps its capture ID | |
| 5 | Read the Next section of `docs/architecture/SLIAFLOW_IMPLEMENTATION_ROADMAP.md` | Eight cards and the target architecture, with UC2 results on 18956 | |
| 6 | Check the supersession scope for `ADR-0003`, `ADR-0004` and `ADR-0006` | The draft identifies each affected decision and preserves the existing back-references | |

## Risks

- The partners may choose another transport or partition. The contract has a
  version, and each end is replaceable.
- More processes mean more ways to fail than today's single application.
  `SLIA-052` tests them before anything is removed.
- The exactly complementary loss of two captures stays undetectable with the
  app's stream as it is.

## Documentation impact

This card is documentation.

## Completion evidence

2026-12-21, implementation:

- Branch `feature/SLIA-046-separate-processes-decision-and-contract` created
  from `main` at `c9a87c0`; card moved with `git mv` (the rename is staged).
- Created `ADR-0008-uc1-and-uc2-as-separate-processes.md` (status
  `proposed`) and `SLIAFLOW_PROCESSING_CONTRACT.md` (version 0.1, draft).
- Modified the roadmap's Next section.
- `ADR-0003` and `ADR-0004` not touched: `ADR-0008` is not accepted.
- The initial tracked-file search missed a local dependency test on 18955.
  The revised port check is recorded in Review findings.
- Not done: owner acceptance (criteria 1, 3, 4) and the commit (criterion 5).

2026-12-21, acceptance:

- Criterion 1: `ADR-0008` set to `accepted` on 2026-12-21 (see Human
  approval).
- Criterion 2: see Review findings; UC2 results moved to 18956.
- Criterion 3: open decisions 2 to 6 were answered on 2026-12-17; decision 1
  (the seven decisions) is accepted as reviewed.
- Criterion 4: `ADR-0003`, `ADR-0004` and `ADR-0006` gained
  `superseded_in_part_by: ADR-0008` and a Status line only after acceptance.
- The contract raised to version 1.0.
- Criterion 5: pending the commit, which the owner authorizes separately.
  `SLIA-047` is not activated before it.

## Review findings

- The local SlicerOpenIGTLink command round-trip test binds 18955. The draft
  now assigns UC2 results to 18956. For 18951–18954 and 18956, `git grep -n
  -w -E '1895[1-46]'` outside the task and draft documents and `rg -n -w
  '1895[1-46]' workspace config tools scripts` excluding virtual environments
  both returned exit 1 (no matches). `Get-NetTCPConnection -State Listen`
  found no listener on those ports at review time.
- `git diff --check HEAD` and `git diff --cached --check` exited 0.
  A read-only Python check of all four documents exited 0 for whitespace,
  consistent ports, proposal status, decision count, roadmap order and
  OpenIGTLink device-name length.
- Draft revised to preserve every processing message, separate work identity
  from capture and run identity, and define Capture replies, bounded replay,
  incomplete result handling and slow-consumer behavior.
- Hardware order remains provisional. Test repeated camera sends and
  reconnects in `SLIA-047` when the app and hardware are available. Test
  the complementary-band loss as a known limitation with header version 1
  and as a rejection when sender capture IDs are available.
- The raw app stream is viewable; the first end-to-end processing checks use
  calibrated input from the stand-in. `SLIA-050` retains the direct
  processing path until the owner reviews parity and failure evidence.
- `ADR-0008` identifies the recorded-capture selection change in `ADR-0006`.
  That ADR is outside the current file allowlist.

## Human approval

*Approved by the project owner on 2026-12-21, after the review findings were
fixed: "change the task to done, reviewed and changes were made and its ok
right now. so move the task to done and prepare it to pr".* Read as acceptance
of `ADR-0008` as reviewed and of the contract, which became version 1.0.

Not done before completion: the commit of criterion 5, and the PR. The review
changes were not reviewed again.
