---
id: SLIA-053
title: The separated session with its processes on a second computer
status: backlog
branch:
priority: medium
depends_on: SLIA-052, SLIA-041
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0004, ADR-0006]
---

# SLIA-053 - The separated session with its processes on a second computer

## Goal

The app or the algorithms run on another computer, and Slicer here shows the same
cube and results as with everything on one computer, by changing settings only.

## Context

*Created on 2026-12-17* from `SLIA-052`, which held this part until a review
asked to separate it; one of the eight cards listed in `SLIA-046`. Nothing waits
for this card: `SLIA-050` depends on `SLIA-052` only.

- In the project the acquisition app, the algorithms and the viewer may run on
  one machine or on several; the partners have not decided it.
- `SLIA-041` made a portable stand-in for a second computer and checked it over
  a real network, at about 4 to 5 bands/s. It is parked on its branch, not
  merged, until a test with the cameras.
- This laptop's firewall has no rule for Python and asks when a program listens
  on the network. Automated tests therefore listen only on 127.0.0.1 and
  127.0.0.2, and listening on the network is a manual step for the owner.
- OpenIGTLink has no encryption and no authentication.

## Requirements

### 1. Addresses are settings

- Every process can listen on a chosen address and connect to a chosen host.
  The default stays 127.0.0.1.

### 2. Two arrangements

- The app on the other computer and the rest here.
- The app, distributor, UC1 and UC2 there, with only Slicer here. It needs a
  computer with a suitable NVIDIA GPU and its own UC1 build, with its own measured
  size limit (`SLIA-042`).
- In each one, the cable or the network is cut once during a cube and once during
  a run. The session recovers as `SLIA-052` says.
- The time of each step is measured over the real network.

### 3. The guide

- The guide of `SLIA-041` is extended with both arrangements.

## Open decisions for the owner

1. Whether there is a second computer with an NVIDIA GPU. **Owner, 2026-12-17:**
   assume there is. Its model and memory are checked before activation. If there
   is none in the end, the second arrangement is tried with UC2 only, and the card
   says so.
2. Whether this card waits for `SLIA-041`'s camera test. Proposed: it waits,
   because it uses that branch's files.

## Out of scope

- Encryption, authentication, the internet or a hospital network.
- Compressing the cube.
- Real cameras: their test belongs to `SLIA-041`.

## Files allowed

Proposed; confirmed at specification.

- `tools/processing/`
- `tools/simulators/stratum_sim/iuma_app_standin.py`, `igtl_transport.py`
- `tools/simulators/tests/`, `tools/simulators/README.md`
- `scripts/development/run-separated-session.ps1`
- `docs/development/two_computer_link.md`, `openigtlink_setup.md`

## Relevant skills and references

- Slicer skill: connectors to another host.
- `SLIA-041`, `SLIA-052`.

## Implementation plan

To be written at specification.

## Acceptance criteria

To be written at specification. At least:

1. Both arrangements show the cube and the results in Slicer, with only hosts and
   ports changed.
2. After each cut of requirement 2, the next good cube works without restarting
   anything.
3. With no setting changed, nothing listens outside 127.0.0.1.

## Test plan

To be written at specification. Proposed:

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1, 2 | Two-computer guide | manual |
| 3 | A test of the default addresses | automated |

## Manual verification

To be written at specification. Listening on the network is started by the
owner, on a private and trusted network.

## Risks

- `SLIA-041`'s branch changes the same transport and stand-in files as
  `SLIA-047`. The longer it stays unmerged, the harder it is to merge.
- The network may be slower than the 10 s of silence after which a cube is
  abandoned. `SLIA-041` measured no such case.

## Documentation impact

`two_computer_link.md`, `openigtlink_setup.md` and both tool READMEs.

## Completion evidence

## Review findings

## Human approval
