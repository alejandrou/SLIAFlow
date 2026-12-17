---
id: SLIA-051
title: Calibrate the app's raw cube in the distributor, so UC1 and UC2 run on what the app sends today
status: backlog
branch:
priority: medium
depends_on: SLIA-049
required_skills: []
optional_tools: []
related_adrs: [ADR-0004, ADR-0006]
---

# SLIA-051 - Calibrate the app's raw cube in the distributor, so UC1 and UC2 run on what the app sends today

## Goal

The stand-in sends a raw uint16 cube exactly as IUMA's app does today, the
distributor calibrates it with that capture's references, and UC1 and UC2 run on
the result. The simulation then starts from what the camera delivers.

## Context

*Created on 2026-12-17* at the project owner's request; one of the eight cards
listed in `SLIA-046`.

- The app sends the raw cube, 4096 x 2160 x 109 uint16, and no references. UC1
  and UC2 need the calibrated float32 one. SLIAFlow shows a raw cube and does
  not classify it.
- IUMA said on 2026-09-23 that the app will send the calibrated cube
  (`docs/hardware/acquisition_app_and_hardware.md` section 8). No branch of the
  app read on 2026-12-15 does. If it arrives first, this card is not needed.
- **The recipe is known.** Worked out on 2026-12-15 from the 16 captures, all
  109 bands, against IUMA's `LCTF_Calibrated_Cube_Single`; about 0.1 % of pixels
  differ by more than 0.01, cause not checked:
  1. Centre crop of `raw_data`, `WR`, `DR` and `DR_WR`: 2160 lines by twice the
     delivered samples.
  2. Half size with the kernel [1 3 3 1]/8 in both directions.
  3. `0.95 * (raw - DR) / (WR - DR_WR)`, with one dark band for all the bands,
     clipped to 0-1.5.
  4. In the 1080 x 1301 cubes only: the mean of bands b-5 to b+4. The two
     1080 x 1080 cubes (`S-N-002-04`, `S-N-003-01`) have none.
- **It contradicts IUMA's answer** of 2026-12-11, that the method uses `DR_DC`.
  UC1's final map from this recipe matched the one from IUMA's cube in 99.8 to
  100 % of pixels on five captures. With `DR_DC` for both darks it matched in 9
  to 76 %.
- **UC1 is sensitive to it.** Switching the band averaging the other way left 37
  to 67 % of the pixels of that map equal.
- `DR` is not dark in `S-N-002-01`, `-02` and `-03`: light reached the sensor.
- The raw stream names neither the capture nor its references, so the
  distributor has to be told which references to use.
- **The size of the references says nothing about whose they are.** In all 16
  captures `raw_data` and `WR` are 4096 x 2160 x 109, and `DR` and `DR_WR` are
  4096 x 2160 x 1. References of any capture fit the raw cube of any other.

## Requirements

### 1. Calibration in the distributor

- Given a folder with `WR`, `DR` and `DR_WR`, a raw cube is calibrated with the
  recipe and distributed as float32, with the LCTF wavelengths and a detail that
  says it was calibrated here, with which references and which variant.
- Without references, the raw cube is distributed as it is. Slicer shows it, and
  UC1 and UC2 refuse it with their reason, as today.
- A float32 cube is never calibrated again.
- Crop width and band averaging are explicit settings with no silent default:
  the raw cube does not say which variant applies.
- References whose size or bands do not fit the cube are refused, with the
  reason. Division by zero and saturated pixels have a stated result.
- **References belong to one capture or one acquisition session, named when they
  are given to the distributor.** They are never taken from the last folder used
  or chosen because they fit.
  - When the sender says which capture the cube is, another capture's references
    are refused.
  - With the app's own header it does not say. The cube is calibrated with the
    references named for the session, and the detail says that the match was
    declared by the operator and not checked.
  - Changing the capture in the stand-in, or starting another session in the app,
    ends the declaration. Until references are named again, cubes are
    distributed raw.
- **Provenance.** The calibrated cube and every result from it carry the recipe's
  name and version, the variant (crop, band averaging), the capture or session
  the references belong to, and the SHA-256 of each reference file.
- Nothing is written in `input/`.

### 2. The stand-in sends raw captures

- `--cube ...\raw_data.hdr --app-header` already does. The session script gains
  an option that sends a capture's raw cube and gives the distributor that
  capture's references. One parameter names the capture for both, so they cannot
  differ.

### 3. The check against IUMA's cubes

- For the 16 captures, the calibrated cube is compared with IUMA's, and UC1's
  and UC2's outputs from both are compared. The table gives the differences; it
  makes no claim of accuracy.

### 4. Measurements

- Time and memory of calibrating one cube (1.93 GB in, 0.5 to 0.6 GB out).

## Open decisions for the owner

**Owner, 2026-12-17:** who calibrates is still not decided. We may do it here
first, to see how it looks and to show it. So:

1. **A demonstration does not wait for IUMA.** The check of requirement 3 needs
   neither the distributor nor the separate processes, and can be done earlier as
   a card of its own if the owner asks for it. Everything it produces says that
   the calibration is ours, provisional and not confirmed by IUMA.
2. **Using it as the normal way of working does wait**: for IUMA's answer on the
   recipe, above all `DR_DC` and when the bands are averaged, written here with
   its date, and for the owner's decision that calibration belongs in this
   project. So far SLIAFlow's documents keep it outside the live link, because
   IUMA announced that the app would do it. It needs `ADR-0008` or an ADR of its
   own. Until then calibration in the distributor is off unless it is asked for.

## Out of scope

- Acquiring references, or driving the lamp or the filters.
- Correcting the stray light in `S-N-002-01`, `-02` and `-03`.
- Calibrating inside Slicer.

## Files allowed

Proposed; confirmed at specification.

- `tools/processing/`
- `scripts/development/run-separated-session.ps1`
- `scripts/development/check-calibration.py` (new)
- `docs/architecture/decisions/` (the ADR of open decision 2)
- `docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md`
- `docs/hardware/acquisition_app_and_hardware.md`
- `docs/development/` (a page with the recipe and its check)

## Relevant skills and references

- `SLIA-030` and `SLIA-036` (the raw stream), `SLIA-033` (UC1's float32 input).

## Implementation plan

To be written at specification.

## Acceptance criteria

To be written at specification. At least:

1. The calibrated cube of each of the 16 captures agrees with IUMA's within a
   tolerance fixed at specification from the figures above.
2. UC1 and UC2 run on a raw cube sent with the app's exact header, and Slicer
   shows the calibrated cube and both results.
3. Without references, with the wrong ones, or with a float32 cube, the behaviour
   is requirement 1's.
4. The detail on every result says who calibrated the cube, and how, with the
   recipe, variant and reference identifiers of requirement 1.
5. References of another capture with the same size: refused when the sender names
   the capture. With the app's header, the result says that the match is declared
   and not checked.
6. A change of capture or session without naming references again gives a raw
   cube, never one calibrated with the old ones.

## Test plan

To be written at specification. Proposed:

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `check-calibration.py` on the 16 captures | scripted |
| 2 | Manual step with the stand-in | manual |
| 3-6 | Tests with small placeholder cubes, two sets of references of one size | automated |

## Manual verification

To be written at specification: a raw capture sent by the stand-in, and the same
raw cube sent by IUMA's app with Send Capture if it is available.

## Risks

- The recipe was deduced from the delivered files. It fits them; IUMA may change
  its method.
- A wrong variant gives plausible images and a different UC1 map. That is why
  there is no default.
- The same is possible with another capture's references, and with the app's
  header nothing can detect it. The session script prevents it in the
  simulation; with the real app it depends on the operator.
- Memory: a raw cube and its references are several GB. It may have to be done
  band by band.

## Documentation impact

The contract, the hardware document and a page with the recipe and its check.

## Completion evidence

## Review findings

## Human approval
