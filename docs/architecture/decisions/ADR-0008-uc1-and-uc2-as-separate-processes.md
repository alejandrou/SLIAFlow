---
id: ADR-0008
title: UC1 and UC2 as separate processes, fed by one distributor of the app's cube
status: accepted
date: 2026-12-21
accepted: 2026-12-21
related_tasks: SLIA-046, SLIA-047, SLIA-048, SLIA-049, SLIA-050, SLIA-051, SLIA-052, SLIA-053
supersedes: ADR-0003 (decisions 1 and 2 and capture-ID scope in decision 5), ADR-0004 (HS Cube client and processing path in decision 2), ADR-0006 (Slicer-side recorded-capture selection in decision 1, effective at SLIA-050)
superseded_in_part_by: ADR-0009
---

# ADR-0008 - UC1 and UC2 as separate processes, fed by one distributor of the app's cube

## Status

Accepted by the project owner on 2026-12-21, after the review of
`SLIA-046` and the changes it made: "reviewed and changes were made and its
ok right now". Applied at acceptance: `ADR-0003`, `ADR-0004` and `ADR-0006`
gained `superseded_in_part_by: ADR-0008` in their front matter and a line in
their Status sections. Their bodies are not rewritten. The contract became
version 1.0.

Proposed on 2026-12-21 during the specification of `SLIA-046`, from the
project owner's request of 2026-12-17 and the answers the owner wrote on that
card the same day. Until the in-Slicer runs are removed in `SLIA-050`, UC1
and UC2 also run inside Slicer (decision 6).

Each of the seven decisions below is open to the owner's change. On
acceptance, append `ADR-0008` to the existing supersession lists and add a
Status line in `ADR-0003` and `ADR-0004`. The `ADR-0006` back-reference
requires an approved task-card update before that file is edited.

The message contract that goes with this decision is
`docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md`.

Superseded in part by `ADR-0009` on 2026-12-24, accepted when `SLIA-058` was
started: in decision 2, LiveView goes through a relay to Slicer and to the combined
window; in decision 1, that window runs the UC1 and the UC2 process in one program.

## Context

Since `ADR-0003`, SLIAFlow runs UC1 itself, as a background `QProcess`, and
`SLIA-021` runs UC2 the same way. `ADR-0003` decision 2 kept OpenIGTLink out
of the operator workflow. `ADR-0004` decision 2 brought links back for IUMA's
app only: "the in-Slicer UC1 run still uses no network hop".

The project's own architecture is different. The WP2 deck, page 11
(`workspace/references/`, gitignored), shows the acquisition app giving the HS
cube to independent UC1 and UC2 processes over TCP/IP, and their results
going to a Slicer-based viewer over OpenIGTLink. The meeting notes add that
the processes first run on one machine and may move to another later. The
owner asked on 2026-12-17 for UC1 and UC2 to run separately from Slicer, so
that the simulated stream from the cameras to Slicer is as close to the
project as possible.

This repository had separate producers before. `SLIA-028` removed them because
the owner then wanted one application with no console windows. The reason to
return now is fidelity to the project's architecture, not a defect of the
in-Slicer runs.

`ADR-0003` identified a metadata limitation in
`vtkMRMLIGTLConnectorNode::PushNode`. The processing links exchange version
2 messages directly. The Capture request uses the module's HS Cube socket,
which needs send support as part of the distributor integration.

What the app's stream allows (`docs/hardware/acquisition_app_and_hardware.md`
section 4.1, measured on 2026-09-27):

- The app serves one client per port. This was read in its binary, not
  measured. Three consumers need the cube: Slicer, UC1 and UC2. Our own
  transport also serves one client per port (`SLIA-018`).
- The app sends header version 1: no metadata, timestamp 0, and no message
  that marks the end of a cube. Two sends of one cube cannot be told apart, so
  the capture ID has to be made on our side.
- In the one measured cube the bands arrived in order, 1 to 109, with at most
  0.16 s between two of them.

Today's `CubeAssembler` can mix two captures into one cube. Checked on
2026-12-17: with bands A1, A3 and B2 of one size, each less than 10 s after
the one before, it reports one complete cube made of A, B and A. A capture ID
given after assembly would hide this, because every later check would agree
on the ID of a mixed cube.

## Decision

1. **UC1 and UC2 each run in a process of their own, outside Slicer.** Slicer
   shows what it receives and starts no algorithm.
2. **A distributor is the one client of the app's HS cube port (18946).** It
   assembles each cube, gives it a capture ID and sends it to Slicer, UC1 and
   UC2, each on a port of its own. LiveView (18944) and stereo (18945) go from
   the app straight to Slicer, as today.
3. **A complete cube from the app is offered to UC1 and UC2 automatically.**
   Their input checks and the contract's queue rules still apply. In separated
   mode, Slicer's Capture button requests a rerun of the cube shown on HS Cube.
   LiveView stays live and Capture saves no PNG (owner, 2026-12-17).
4. **A result is shown as current only when its capture ID is that of the
   cube on HS Cube.** Any other result is marked as previous, or not shown.
5. **Everything runs on this laptop first.** Every host and port is a setting,
   so that a process can move to another computer (`SLIA-053`) without a
   change of code.
6. **Keep the in-Slicer runs until the owner approves removal in `SLIA-050`.**
   The transition requires the failure and long-session checks in `SLIA-052`
   and the parity checks in `SLIA-050`, including its predeclared comparison
   rule for variable UC1 outputs.
7. **The app, real or simulated, is replaceable.** Nothing after port 18946
   knows which one is sending, except by the provenance the sender declares.
   In the simulation the stand-in takes the app's place and is told which
   recorded capture to send. Slicer's Recorded capture list goes away in
   `SLIA-050` (owner, 2026-12-17).

The distributor accepts a cube only when its bands arrive as 1 to N, each one
the next, on one connection. This drops a cube whose bands arrive out of
order, which today's assembler accepts. A sender may declare a capture ID of
its own, and then every band of a cube must carry the same one. The rule is
stated in full in the contract. It is provisional for camera use until
`SLIA-047` checks repeated acquisitions and reconnects with IUMA's app. If
hardware is unavailable, fixture validation can proceed and the live path
stays unverified.

**Known limit.** A capture that loses its last bands, followed by one that
loses exactly the bands before them (A1, A2, B3), looks like one cube to this
rule. With the app's stream as it is, nothing can detect it. Captures are
sent one at a time, so two are not expected to overlap. Whether IUMA is asked
for a capture ID or an end-of-cube mark is left pending (owner, 2026-12-17).

### What stays

These rules of earlier ADRs are kept, whichever process applies them:

- **Provenance.** Every displayed image says where it came from. The origin
  the sender declares travels unchanged: `simulated` for the stand-in or a
  cube read from disk, `received` when nothing is declared (`ADR-0003`
  decision 5, `ADR-0004` decision 7).
- **One capture ID per cube, never reused** (`ADR-0002` rule 2, kept in
  `ADR-0003` decision 5). It is now made by the distributor.
- **UC1's five outputs are accepted together or not at all**, with the output
  checks of `ADR-0003` decision 5.
- **No alteration of algorithm pixels.** Each output travels pixel for pixel
  and is shown as written.
- **Results on IUMA's captures are behavioural, not validated** (`ADR-0004`
  decision 5).
- **The non-clinical notice** stays at the top of the module.
- **Nothing is composited over the laptop camera or the app's LiveView**
  (`ADR-0001` rule 2).

## Rationale

The partners' architecture separates acquisition, algorithms and viewer.
Building the demonstrator the same way exercises the links, the failures and
the timing of the real system, which the in-Slicer runs cannot.

One distributor, rather than three clients of the app, is forced by the app
serving one client per port. It is also the one place where a capture ID can
be made before anything else sees the cube, so the mixed-cube fault above is
caught where the bands arrive rather than hidden behind an ID.

Keeping every host and port a setting costs nothing now and is what the move
to a second computer needs.

Keeping both paths until `SLIA-050` gives a reference to compare the separate
processes with, capture by capture, before anything is removed.

## Alternatives considered

**Slicer relays the cube to UC1 and UC2.** Rejected: it puts Slicer between
the acquisition and the algorithms, which is not the project's architecture,
and a busy Slicer main thread would hold back both runs. Slicer's Python
reader already needs a 10 ms idle sleep on the main thread to keep up with
one cube (`docs/development/openigtlink_setup.md`).

**UC1 and UC2 each connect to the app.** Rejected: the app serves one client
per port, and Slicer needs the cube too. It would also leave three
assemblers, each giving the cube its own identity.

**The processes share the cube through a folder on disk.** Rejected: it adds
file locking and clean-up, and it does not move to a second computer without
a shared drive. The partners' architecture names TCP/IP.

**Keep the in-Slicer runs and add the separate processes as an option.**
Rejected as an end state, kept as a transition: two paths that do the same
thing drift apart. Decision 6 bounds the overlap.

## Consequences

- Three more processes, the distributor, UC1 and UC2, and five more ports
  (`SLIA-047` to `SLIA-049`). One command starts the session; a demo
  mode with Slicer alone is not kept (owner, 2026-12-17).
- More ways to fail than one application. `SLIA-052` tests the separated
  session under failures and over a long session before anything is removed.
- The Capture button changes meaning: it asks for the cube on HS Cube to be
  sent to UC1 and UC2, and no longer freezes the live view or saves a frame.
- The capture ID identifies the displayed cube. A work ID identifies an
  automatic offer or a Capture rerun. A run ID identifies a worker attempt.
  Slicer validates the message metadata before updating its own MRML nodes.
- UC1 and UC2 processes need the band mapping and output checks that the
  module does today. They are moved, not rewritten.
- The app sends the raw cube today. The recorded, calibrated stand-in is
  the initial end-to-end processing path. Running on the raw app stream
  needs an approved calibration path in `SLIA-051` or compatible calibrated
  output from IUMA.
- `SLIA-021`'s in-Slicer UC2 run and `SLIA-027`'s in-Slicer UC1 run are
  removed in `SLIA-050`, with their tests.

## Validation

- The contract lists every port, and no port in it is used or reserved by
  anything else in the repository (`SLIA-046`).
- Automated tests assert that the distributor drops a cube whose bands are not
  1 to N in order on one connection, names its missing bands, and never gives
  two cubes the same capture ID (`SLIA-047`).
- Automated tests assert that a result whose capture ID is not that of the
  cube on HS Cube is never shown as current (`SLIA-048`, `SLIA-049`). Test
  a result arriving before its cube, a failed rerun of the same cube and
  five UC1 images sent while Slicer's UI is busy.
- Exercise Capture as a distinct work offer, replay of the same offer during
  and after a run, and one slow consumer alongside two fast ones
  (`SLIA-047`, `SLIA-052`).
- Each separate process's outputs are compared with the in-Slicer run on every
  capture in `input/` before the in-Slicer runs are removed (`SLIA-050`).
- Manual verification shows a full session from one command, a failed run, a
  restarted process and a long session (`SLIA-052`).

## Related tasks

- `SLIA-046` - this decision and the contract.
- `SLIA-047` - the distributor.
- `SLIA-048` - UC2 as a separate process.
- `SLIA-049` - UC1 as a separate process.
- `SLIA-052` - failures and a long session on one computer.
- `SLIA-050` - comparison with the in-Slicer runs, then their removal.
- `SLIA-051` - calibration of the app's raw cube in the distributor.
- `SLIA-053` - a second computer.

## Superseded ADRs

Applied only on acceptance:

- `ADR-0003`, in part. Decisions 1 and 2 give way to separated processing.
  In decision 5, the distributor assigns one ID to each completed upstream
  cube, and separate run IDs identify processing attempts. The output checks
  and standalone display rules still apply.
- `ADR-0004`, in part. In decision 2, the distributor takes over as the app's
  HS Cube client and the processing path gains network links. Slicer remains
  the direct client of LiveView and stereo.
- `ADR-0006`, in part. The stand-in takes over recorded-capture selection
  from Slicer at the `SLIA-050` cutover. The recorded-capture set, dimensions
  and provenance rules still apply.
