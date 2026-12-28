---
id: ADR-0009
title: A relay for the app's LiveView, and one window with the live view, UC1 and UC2
status: accepted
date: 2026-12-24
accepted: 2026-12-24
related_tasks: SLIA-058
supersedes: ADR-0008 (LiveView route in decision 2; one process for each algorithm in decision 1, for the combined window only)
---

# ADR-0009 - A relay for the app's LiveView, and one window with the live view, UC1 and UC2

## Status

Accepted by the project owner on 2026-12-24: "yes, accept ADR-0009". The owner had
asked for one window outside Slicer with the live view, UC1 and UC2 together, and
chose a relay so that Slicer and that window can both be open.

## Context

- The app serves one client per port. LiveView (18944) goes straight to Slicer
  (`ADR-0008` decision 2), so a second viewer cannot have it.
- UC1 and UC2 each serve their results to one client, which is Slicer. A window gets
  the images inside its own process (`SLIA-057`), not over the network.
- The algorithms themselves are separate programs that the UC1 and UC2 processes
  start. Those processes read, check, queue and send.
- A full-size colour frame is about 36 MB. The rate of the app's live stream has not
  been measured.

## Decision

1. **A relay is the one client of the app's LiveView port (18944).** It passes each
   frame on unchanged to Slicer on 18957 and to the combined window on 18958. Hosts
   and ports are settings; the default is this computer only.
2. **The relay keeps only the newest frame for each viewer.** A slow or absent viewer
   misses frames and never delays the other one. It stores nothing on disk.
3. **The relay is a process of its own**, apart from the distributor, so that live
   frames cannot delay or drop a cube.
4. **The combined window runs the UC1 and the UC2 process inside one program.** Each
   keeps its own threads, build lock, work folder, ports and results to Slicer. The
   separate UC1 and UC2 windows stay, one program each.
5. **Stereo (18945) still goes straight to Slicer.**

What stays: provenance is shown for every image, nothing is drawn over the live view
or a result, an old result is marked as previous, and the non-clinical notice is
always visible.

## Alternatives considered

- **Only the combined window gets the live view.** Simpler, but Slicer loses its live
  view while the window is open. Not chosen by the owner.
- **Whichever connects first gets it.** Not chosen by the owner: confusing in a demo.
- **The distributor relays LiveView too.** One process fewer, but large frames would
  compete with the cube it must not lose.
- **The combined window as a viewer of separate UC1 and UC2 processes.** It keeps
  `ADR-0008` decision 1 whole, but each result port has one client, so the results
  would need a relay as well.

## Consequences

- One more process and two more ports.
- In Slicer, the LiveView port must be 18957 while the relay runs. It is a setting
  that exists today, so Slicer's code does not change.
- If the combined window's program crashes, both UC1 and UC2 stop. With separate
  windows only one does.
- The processing contract gets the new route and ports.

## Validation

- Tests: two viewers receive the same frames unchanged; a stalled or absent viewer
  does not delay the other; a viewer and the app can each go and come back.
- A measurement with full-size frames on this computer, with UC1 and UC2 running.
- Manual: Slicer and the combined window open together in one session.
