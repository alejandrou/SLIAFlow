---
id: ADR-0010
title: Calibration of the app's raw cube in the distributor
status: accepted
date: 2026-12-28
related_tasks: SLIA-051
supersedes: ADR-0008 in part (the distributor passes pixels on unchanged)
---

# ADR-0010 - Calibration of the app's raw cube in the distributor

## Status

Accepted for the simulation with recorded captures, on the project owner's
instruction of 2026-12-28 during `SLIA-051`: UC1 and UC2 have to run on the
captures we have, from `stratum_start.cmd`, until the partners' final algorithms
arrive, and this ADR was to be changed as needed for it. It was proposed earlier
that day with the calibration off unless asked for.

It does not cover a cube that is not a recorded capture, and it does not say that
the recipe is IUMA's: that is still not confirmed.

## Context

- IUMA's app sends the raw uint16 cube. UC1 and UC2 need the calibrated float32
  one. IUMA announced on 2026-09-23 that the app will send it; no version read by
  2026-12-15 does.
- The recipe worked out from IUMA's 16 captures gives their calibrated cubes to
  within 2.4e-7, except in the last line and the last sample
  (`docs/development/calibration.md`).
- It uses `DR` and `DR_WR`. IUMA answered on 2026-12-11 that the method uses
  `DR_DC`. The delivered cubes were not made that way.
- `docs/hardware/acquisition_app_and_hardware.md` section 6 keeps white and dark
  references out of the live link.
- The app can load uint16 cubes only (`HSCubeLoader.cpp`), so it cannot send a
  delivered calibrated cube. It sends a loaded cube as the file holds it
  (measured on 2026-09-27): the values tell which capture it is.

## Decision

1. The distributor may calibrate a raw cube, before giving it a capture ID, so
   that Slicer, UC1 and UC2 get one and the same cube.
2. **With recorded captures it is the normal way.** `uc1_start`, `uc2_start` and
   `stratum_start` give the distributor the folder `input/`. A raw cube equal to a
   capture's `raw_data`, in every value, is calibrated with that capture's own
   references. The variant is that of the cube IUMA delivered with it: 1301 samples
   with band averaging, 1080 without. A cube that equals none, that equals several and
   is not told apart by the sender's name, that may also be in a folder that cannot be
   compared, or whose capture's files do not agree in
   types, sizes and wavelengths goes on raw, with the reason, and UC1 and UC2 refuse it. References are never guessed.
3. For any other raw cube it is off unless the references, the capture or session
   they belong to, the crop width and the band averaging are all given. None has a
   default. These references hold for one connection to the app. A lost connection, or a cube
   that names another capture, ends them until they are named again. So does a refused
   message that names another, or whose capture cannot be told.
4. UC1 and UC2 are not changed: they take the calibrated cube already.
5. The cube and every result carry the recipe, its version, the variant, whose
   references they are, whether that was checked, and the files' SHA-256. Only the
   distributor writes this: the same field from a sender is not passed on.
6. When the app sends the calibrated cube, this is removed.

## What is left to decide

- IUMA: is this the recipe? Above all `DR_DC`, and when the bands are averaged.
- The owner: how a new capture, taken with the camera, gets its references.

## Alternatives considered

- **In Slicer.** UC1 and UC2 do not get their cube from Slicer (`ADR-0008`).
- **In UC1 and UC2, each on its own.** Twice the work and memory, and nothing
  would ensure that both used the same references.
- **Wait for the app.** Nothing would run on what the camera delivers today.

## Consequences

- With references given by hand and the app's own header, nothing can tell whose
  cube it is: a wrong reference gives a plausible image. The detail says that the
  match was not checked.
- The distributor changes pixels in this one case, where `ADR-0008` has it pass
  them on unchanged.
- The simulation needs the capture's whole folder in `input/`.
- The references take about 0.6 GB of memory beside the cubes.
