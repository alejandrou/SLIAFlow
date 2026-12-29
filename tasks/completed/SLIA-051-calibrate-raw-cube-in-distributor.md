---
id: SLIA-051
title: Calibrate the app's raw cube in the distributor, so UC1 and UC2 run on what the app sends today
status: completed
branch: feature/SLIA-051-calibrate-raw-cube-in-distributor
priority: medium
depends_on: SLIA-049
required_skills: []
optional_tools: []
related_adrs: [ADR-0004, ADR-0006, ADR-0008, ADR-0010]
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

## Specification (2026-12-28)

Measured before writing it, on all 16 captures (first bands) and on every band
of `S-N-002-04` and `S-N-005-01`:

- Outside the last line and the last sample, the recipe gives IUMA's cube to
  within 2.4e-7. The "0.1 % of pixels" of the Context are all in that last line
  and last sample (0.17 to 0.19 % of the cube). Five rules for the border
  (repeat, mirror, zero, renormalise, extrapolate) and halving before cropping
  were tried; none gives IUMA's values there. The cause stays unknown.
- Pixels whose white is not above its dark exist (2 in `S-N-002-04`, 59,595 in
  `S-N-005-01`, of 153 million). IUMA's values there are those of the plain
  division, then the clip: 0/0 is 0, and the sign of the divisor is kept.
- No pixel of those two captures is saturated (4095).

Decisions taken here, inside the card's requirements:

1. **Off unless asked for** (open decision 2). `ADR-0010` is written as
   *proposed*; making it the normal way of working stays the owner's decision.
2. **Provenance has a key of its own**, `SLIAFlow.CalibrationDetail`, as contract
   section 3 asks. It travels with the cube to UC1, UC2 and Slicer and with every
   result; the sender's origin and simulation detail stay unchanged. It is an
   optional field: contract 1.1. Slicer has to read, show and check it, so four
   files of `extensions/` join the list below.
3. **The sender names its capture in a key of its own**, `SLIAFlow.RecordedCapture`,
   sent by the stand-in except with `--app-header`. The free text of the
   simulation detail is not parsed for it.
4. **A cube that is not calibrated says why** in the same key, when calibration
   was asked for. It is then distributed raw.
5. **The declaration ends** when the connection to the app is lost, or when a cube
   names another capture. The references are named again by starting the
   distributor again. A new session in the app on the same connection cannot be
   seen: the operator has to restart the distributor then.
6. Division and clip as measured above; saturated pixels are calibrated as any
   other.

## Scope change (owner, 2026-12-28)

Trying the branch, the project owner still got UC1's and UC2's refusal of a uint16
cube, and asked for the algorithms to run on the captures we have, on the
calibrated cube, from `stratum_start.cmd`, changing the ADR and whatever else is
needed. The partners' final algorithms will replace these.

- Cause: `stratum_start` gave the distributor no references, so the raw cube
  went on as it came. The app loads uint16 only, so it cannot send another.
- UC1 and UC2 already run on the calibrated cube; they are not changed.
- The start commands now give the distributor `input/`. It finds which capture the
  cube is by comparing its values, and calibrates it with that capture's references
  and variant (`--captures`). This replaces decision 1 for recorded captures only,
  and requirement 1's "no silent default" there: the variant comes from the cube
  delivered with the capture. Any other cube is as before.
- UC1 and UC2 give the reason a raw cube was not calibrated, when there is one.
- `ADR-0010` is accepted for that scope.

## Files allowed

- `tools/processing/`
- `tools/simulators/` (the stand-in's capture name, its ENVI header reader, tests, README)
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowReceivedCube.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowResults.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowLogic.py`
- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowTest.py`
- `scripts/development/run-separated-session.ps1`
- `scripts/development/check-calibration.py` (new)
- `docs/architecture/decisions/ADR-0010-calibration-in-the-distributor.md` (new, proposed)
- `docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md`
- `docs/hardware/acquisition_app_and_hardware.md`
- `docs/development/calibration.md` (new)
- this card

## Relevant skills and references

- `SLIA-030` and `SLIA-036` (the raw stream), `SLIA-033` (UC1's float32 input).

## Implementation plan

1. `stratum_processing/calibration.py`: the references (checks, hashes, white and
   dark reduced once) and the recipe, band by band on a few threads.
2. The distributor calibrates a complete raw cube into a buffer of its own budget
   before giving it a capture ID; four options, all or none.
3. The two metadata keys through reader, protocol, workers, windows and Slicer.
4. `-RawCapture`, `-CropSamples` and `-BandAveraging` in the session script.
5. `check-calibration.py`, the measurements, the documents.

## Acceptance criteria

1. On each of the 16 captures, outside the last line and last sample, every
   calibrated value is within 1e-6 of IUMA's. The last line and sample are
   reported, not judged. UC1's and UC2's differences are tabulated.
2. UC1 and UC2 run on a raw cube sent with the app's exact header, and Slicer
   shows the calibrated cube and both results.
3. Without references the raw cube is distributed as it is; with references that
   do not fit, raw with the reason; a float32 cube is never changed.
4. The cube and every result say who calibrated it, with recipe, version,
   variant, capture of the references and their SHA-256. Slicer shows it and
   refuses a result whose calibration is not the cube's.
5. References of another capture of the same size are refused when the sender
   names its capture. With the app's header the detail says the match was
   declared and not checked.
6. After a change of capture, or a lost connection to the app, cubes are raw.
7. The four options are required together; none has a default.
8. The session script names the capture once, for the stand-in and the distributor.
9. Time and memory of calibrating one full-size cube are measured and recorded.
10. (Scope change) `stratum_start.cmd` with no calibration option runs UC1 and UC2 on
    the raw cube of any capture in `input/`, sent with the app's header. A cube that
    is none of them goes on raw, and the windows say why.

## Test plan

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `check-calibration.py` on the 16 captures; `test_calibration.RecipeTests` against an oracle written from the recipe | scripted, automated |
| 2 | Manual steps 1 to 3 | manual |
| 3 | `test_calibration.DistributorCalibrationTests`, `ReferenceTests` | automated |
| 4 | the same, `test_uc2` (key on the result), `SLIAFlowTest` (`test_calibrationDetail...`); manual step 2 | automated, manual |
| 5, 6 | `test_calibration.DeclarationTests`, and `SessionScriptTests` for the simulation; manual step 4 | automated, manual |
| 7 | `test_calibration.CommandLineTests` | automated |
| 8 | `test_calibration.SessionScriptTests` | automated |
| 10 | `test_calibration.RecordedCaptureTests`, `test_stratum`, `test_uc2.test_aCubeLeftRawSaysWhyItWasNotCalibrated`; sessions on two captures; manual step 6 | automated, scripted, manual |
| 9 | The distributor's own lines in a full-size session: reading the references, calibrating, peak memory | scripted |

How each is shown to fail first: the tests are run with the change they cover
taken out (the key not passed on, the declaration not ended, the check of the
capture skipped, one step of the recipe altered), and the failure is recorded.

## Manual verification

Rebuild first with `build-sliaflow.ps1`. In Slicer: Separate processes, HS Cube
port 18951, UC1 18954, UC2 18956.

| # | Action | Expected observation | Result |
| --- | --- | --- | --- |
| 1 | `.\scripts\development\run-separated-session.ps1 -RawCapture input\S-N-005-01\S-N-005-01 -CropSamples 1301 -BandAveraging on -StandInArguments "--app-header"` | The distributor says the references are of S-N-005-01 and that the cube was calibrated | The distributor named S-N-005-01's references and calibrated the cube (10.5 s). The whole cube took about 3 minutes to arrive, with Slicer also receiving LiveView and Stereo |
| 2 | Look at HS Cube, Tumour and Vascular in Slicer | A 1301 x 1080 cube and both results; the details say calibrated by the distributor, provisional, match declared and not checked | 1301 x 1080 x 109 float32 and both results shown; the details say provisional and `match declared by the operator, not checked` |
| 3 | The same command without `-StandInArguments` | As step 2, but simulated, and the match was checked | As step 2, shown as simulated, and `the sender named the same capture` |
| 4 | Start the distributor and the stand-in by hand, as `docs/development/calibration.md` shows; stop the stand-in and start it on another capture's `raw_data.hdr` | The next cube is raw in Slicer, and its detail says why | First cube calibrated. After the stand-in changed to S-N-005-02, a raw 4096 x 2160 cube, its detail saying the connection to the app was lost; the old tumour map marked as previous. Run with `--band-interval 0 --frame-rate 1` |
| 5 | If IUMA's app is available: the distributor with that capture's references, then Send Capture | As step 2 | As step 2, with Load HS Cube and Send Capture; UC1 4.0 s, UC2 0.9 s |
| 6 | `.\stratum_start`; in IUMA's app, Load HS Cube with a capture's `raw_data.hdr`, then Send Capture. Without the app: `.\stratum_start -Cube input\S-N-005-01\S-N-005-01\raw_data.hdr` | The UC1 and UC2 panels show their images, with no uint16 refusal | S-N-005-01 from the app: both panels showed their images (UC1 2.9 s, UC2 0.5 s), no refusal |
| 7 | In the same session with the app, load and send another capture | Both panels change to it | S-N-002-04 sent next: both panels changed to it, 1080 samples without averaging (UC1 3.5 s, UC2 0.3 s) |

Performed on 2026-12-30 by Claude Code, at the project owner's request, not by a person.
Slicer, the start commands and the app ran with their real windows and controls, driven by
a script; the screenshots were then looked at. The app was a build of the installed app's
source that listens on 127.0.0.1 only, not the installed file, and no cameras were
connected, so its live view stayed empty. The screenshots are not in the repository: they
show captures that are not public.

Seen, not changed: the caption on HS Cube says that the wavelengths are assumed because
the app sends none, also when the distributor declared them. The value shown is right.
The text is older than this task.

The push of these results was stopped once by a test of `SLIA-058`,
`test_theThreePanelsWorkTogetherAndSlicerStillGetsAll`: it ran Qt's loop before creating
Qt's application when the relay's connection was slow. Reproduced with a forced delay and
fixed in `test_stratum.py`; the 190 processing tests then passed.

## Risks

- The recipe was deduced from the delivered files. It fits them; IUMA may change
  its method.
- A wrong variant gives plausible images and a different UC1 map. That is why
  there is no default.
- The same is possible with another capture's references, and with the app's
  header nothing can detect it. The session script prevents it in the
  simulation; with the real app it depends on the operator.
- Memory: the references stay in memory reduced (about 0.6 GB), beside the cubes.

## Documentation impact

The contract (1.1), the hardware document, `docs/development/calibration.md`,
`ADR-0010` (proposed) and the two tools' READMEs.

## Completion evidence

2026-12-28, on the code after the fixes of "Review findings". Not done: the manual
steps, the independent review of the fixed code, IUMA's own app.

| Check | Result |
| --- | --- |
| `tools/processing` tests, two parts in parallel | 164 passed (63 + 101), exit 0 |
| `tools/simulators` tests | 77 passed, exit 0 |
| `run-python-quality.ps1`; `git diff --check` | exit 0; exit 0 |
| `run-slicer-tests.ps1` | 211 run, 18 skipped, none failed, exit 0 |
| `build-sliaflow.ps1` | exit 0, the build matches the working tree |
| `run-slicer-tests.ps1 -Target Build -Headful` | 211 run, 1 skipped, none failed, exit 0 |
| `check-calibration.py --cubes-only`, 16 captures, all bands | 0 failures, largest difference 1.2e-07, none not finite, exit 0 |
| `check-calibration.py` with UC1 and UC2, before the fixes | 16 captures tabulated in `docs/development/calibration.md`; the recipe did not change since |

`run-fast-checks.ps1` was not run as one command; its three steps are the first
three rows.

**Full-size session** (criterion 9, and criterion 2 without Slicer): the session
script with `-RawCapture` on `S-N-005-01`, `--app-header`, one cube, UC1 and UC2
without their windows. References read in 5.1 s, cube calibrated in 5.91 s, UC2's
map and UC1's five images made. Peak of the distributor: working set 4021 MB,
private 4615 MB. The session ended with code 1 because the distributor was
given `--duration 75`, and the script counts its end as an early one.

**Shown to fail first.** Twelve changes to a scratch copy of the processing code,
each taking out one behaviour, made its test fail: the averaging window, 0/0, the
darks' size, the detail not sent, the fit check, the float cube, the capture check,
the declaration's end, the four options, the raw cube released, the result's
detail, the script's capture name. With the calibration detail taken out of
the extension, its three tests failed. The tests of the review's findings were run
on the code before the fixes and failed, as below.

## Review findings

Findings the project owner passed on, 2026-12-28, before the card was moved to review.
All four were reproduced by a test that failed, then fixed.

| # | Finding | Fix | Test that failed before it |
| --- | --- | --- | --- |
| 1, high | `-StandInArguments --cube` replaced the named capture; with `--app-header` nothing noticed | With `-RawCapture` the script refuses the cube and base port in `-StandInArguments`, `=` forms and abbreviations included. Also refused, for the same reason: the app's address, port and calibration options in `-DistributorArguments`, and `-AppHost` | `test_noPassedOnArgumentChangesTheCaptureOrItsSender`: all 8 cases started the session |
| 2, high | Wavelengths on some bands only were completed from the references; a grid with NaN was accepted | Such a cube goes on raw with the reason. References whose `WR` wavelengths are not finite, positive and rising are refused | `test_wavelengthsOnSomeBandsOnlyAreNotCompleted`; `test_unusableReferencesSayWhy`: "CalibrationError not raised", 5 grids |
| 3, high | Simulation and calibration detail were joined before they were compared | Origin, simulation detail and calibration detail are compared one by one, and joined only to be shown. UC2's map had the same fault | `test_uc1CalibrationInTheSimulationDetailIsNotTheSame`: "unexpectedly None"; `test_calibrationDetailIsShownAndCheckedOnTheMap`: the map was shown |
| 4, medium | A NaN inside gave a largest difference of 0.0 and passed | A difference that is not finite is a failure, with the capture and the bands | `ComparisonScriptTests`, on the function taken out of the script for it; before, it did not exist, so the old code's own failure is the reviewer's |

### Second review

| Criterion | Reproduced before the fix | Change and regression test |
| --- | --- | --- |
| 5, 8 | With the app header and a placeholder listener already on the cube port, the distributor connected to it while the stand-in was reporting that its port was taken. | Wait for the session's stand-in to open all three ports. `SessionScriptTests` holds the cube port and checks that the distributor never starts. |
| 6 | `AssertionError: unexpectedly None` after a connect, disconnect and reconnect before the first poll. | The reader remembers a disconnect until polled. `DeclarationTests` also checks that a failed initial connection attempt leaves the declaration available. |
| 1 | `ValueError not raised` for a single row compared with a full cube or map and for shifted wavelengths in the raw or delivered header. | `ComparisonScriptTests` requires equal shapes and checks both grids against WR. |
| 1 | `AssertionError: False is not true` after a cubes-only check removed a pre-existing placeholder header. | The cubes-only path skips worker setup and cleanup. Full checks use their own temporary case name. |

The revised `check-calibration.py --cubes-only` passed on all 16 captures with
exit 0. The largest interior difference was 1.2e-07. The new workspace was
also exercised with UC1 and UC2 on both cubes of one capture (exit 0).
The table in `docs/development/calibration.md` retains the original 16 pairs
of worker runs. The calibration formula did not change.

The six regression tests are in `tools/processing/tests/test_calibration.py`:

- `test_occupiedCubePortStopsBeforeStartingTheDistributor`
- `test_disconnectBeforeTheFirstPollEndsTheDeclaration`
- `test_aSingleLineCannotStandForAnEntireCube`
- `test_aMapMustHaveTheSameShapeOnBothRuns`
- `test_comparisonChecksTheRawAndDeliveredGridsAgainstTheWhite`
- `test_cubesOnlyLeavesExistingWorkerFilesAlone`

In the first joint run two Slicer stand-ins found a port occupied and two
worker window tests failed. The Slicer source suite with `-Headful` then
passed alone (211 run, 1 skipped, exit 0). The complete processing suite also
passed alone. The following commands ran from the repository root, exit 0 each:

| Command | Result |
| --- | --- |
| `run-python-quality.ps1` | All four targets, 69 Python files |
| `python -B tools/processing/tests/run_tests.py` | 170 passed, including the six cases above |
| `python -B tools/simulators/tests/run_tests.py` | 77 passed |
| `run-slicer-tests.ps1` against the revised source | 211 run, 18 skipped, no failures |
| `run-slicer-tests.ps1 -Headful` against the revised source | 211 run, 1 skipped, no failures |
| `git diff --check` | Clean apart from the existing line-ending warning |

Python is the repository's virtual environment and the PowerShell scripts are
under `scripts/development/`. The prior build evidence predates the reader
change. Rebuild and run `run-slicer-tests.ps1 -Target Build -Headful` before
the owner's manual verification above.

### After the scope change

2026-12-28. Before it, `stratum_start.cmd` with the raw cube of `S-N-005-01` and the
app's header distributed 4096 x 2160 uint16.

| Check | Result |
| --- | --- |
| `stratum_start.cmd -Cube` with `raw_data.hdr` of `S-N-005-01`, app header, real UC1 and UC2, window off screen | Found by its values, calibrated to 1301 x 1080 float32 with averaging; UC1 finished in 6.0 s, UC2 in 0.8 s, both shown in the window |
| The same with `S-N-002-04` | 1080 x 1080 without averaging; UC1 4.6 s, UC2 0.6 s, both shown |
| First band of the 16 `raw_data` files | 16 different ones |
| `tools/processing` tests, three parts in parallel | 177 (70 + 56 + 51) passed, exit 0 each |
| `run-python-quality.ps1` | exit 0 |
| `tools/simulators` tests; `build-sliaflow.ps1` | 77 passed, exit 0; the build matches the working tree, exit 0 |
| `run-slicer-tests.ps1 -Target Build -Headful` | 211 run, 1 skipped, none failed, exit 0 |

Not run: IUMA's own app, and the other 14 captures through `stratum_start`.

### Third review

Findings the project owner passed on, 2026-12-28, on the code after the scope change.
All four were reproduced by a test that failed, then fixed. The tests are in
`tools/processing/tests/test_calibration.py`.

| # | Finding | Fix | Test that failed before it |
| --- | --- | --- | --- |
| 1, high | Of two folders with the same `raw_data`, the first by name was used, and a sender naming the second was refused | All matches are looked for. The sender's name decides if it fits one only; otherwise the cube goes on raw and the folders are named | `test_twoFoldersWithOneRawCubeNeedTheSendersName`, `test_oneNameOnTwoEqualFoldersIsStillAmbiguous` |
| 2, high | A dropped cube that named another capture did not end the declaration | The reader keeps every capture named by a band until it is polled, also of a cube that was dropped or only began | `test_aDroppedCubeOfAnotherCaptureEndsTheDeclaration` |
| 3, high | The live path read only the delivered cube's width | `calibration.captureVariant` checks types, sizes and wavelengths of `raw_data`, `WR` and the delivered cube; `check-calibration.py` uses the same function | `test_aCaptureWhoseHeadersDisagreeIsNotUsed` |
| 4, medium | References replaced in place stayed cached | The files' size, date and identity are compared for each cube. Files that change while they are read are not used | `test_filesReplacedInPlaceAreReadAgain`, `test_filesThatChangeWhileTheyAreReadAreNotUsed` |

With references given by hand, a capture named between two polls now also ends the
declaration for a cube completed just before it: that cube goes on raw.

| Check on the fixed code, 2026-12-28 | Result |
| --- | --- |
| `tools/processing` tests, three parts in parallel | 183 (68 + 36 + 79) passed, exit 0 each; `test_calibration` again after a lint fix in it, 39 passed |
| `tools/simulators` tests | 77 passed |
| `run-python-quality.ps1` | exit 0 |
| `check-calibration.py --cubes-only`, 16 captures | 0 failures, largest difference 1.2e-07, exit 0 |
| `build-sliaflow.ps1`, then `run-slicer-tests.ps1 -Target Build -Headful` | the build matches the working tree; 211 run, 1 skipped, none failed, exit 0 |
| Header checks on the 16 captures in `input/` | all agree; 16 different first bands |

Not run: the headless Slicer source suite, IUMA's own app, UC1 and UC2 in the
comparison script (the recipe did not change).

### A calibrated cube from the app itself

2026-12-28, on the owner's request to press Send Capture on a calibrated cube. The change is
in the owner's fork of the app, outside this repository, uncommitted on its branch
`send-calibrated-cube` (from `main`, `bc7b7ed`). Nothing in this repository's code changed for it.

Run with the app's own buttons and `stratum_start.cmd`, real UC1 and UC2, on a build
listening on 127.0.0.1 only: the delivered calibrated cubes of `S-N-006-01` (UC1 4.9 s, UC2
0.5 s) and `S-N-002-04` (4.1 s, 0.5 s), received as float32 and not calibrated again, and the
raw cube of `S-N-005-01`, calibrated as before (4.2 s, 0.7 s). Not run: a capture with the
cameras.

### Fourth review

Findings the project owner passed on, 2026-12-29, on commit `6839f26`. All four were
reproduced by a test that failed, then fixed. UC1, UC2 and IUMA's app were not changed.
The tests are in `tools/processing/tests/test_calibration.py`.

| # | Finding | Fix | Test that failed before it |
| --- | --- | --- | --- |
| 1, high | A refused band that named another capture did not end the declaration | The reader also reports the capture a refused message names. If that cannot be told, the declaration ends too | `test_aRefusedBandOfAnotherCaptureEndsTheDeclaration` |
| 2, high | A folder replaced after the comparison gave one capture's cube another's references | The files' state is taken before the comparison and checked once the references are ready, also when they were cached | `test_aFolderReplacedAfterThePixelsWereComparedIsNotUsed`, `test_aFolderChangedWhileItsReferencesAreCachedIsNotUsed` |
| 3, high | A folder that could not be compared was skipped, so an ambiguous match looked unique | Such a folder leaves the match in doubt, and the cube goes on raw with the folder named, unless the sender names another capture that matches | `test_aFolderThatCannotBeComparedLeavesTheMatchInDoubt` |
| 4, medium | The sender's own `SLIAFlow.CalibrationDetail` was passed on | It is removed from every cube, with or without calibration | `test_theSendersOwnCalibrationClaimIsNotPassedOn` |

Consequence of 3: one damaged `raw_data` folder in `input/`, of at least the cube's size,
keeps every raw cube without a capture name from being calibrated until it is repaired or
taken out.

| Check on the fixed code, 2026-12-29 | Result |
| --- | --- |
| `tools/processing` tests, three parts in parallel | 190 (69 + 62 + 59) passed, exit 0 each |
| `tools/simulators` tests | 77 passed, exit 0 |
| `run-python-quality.ps1`; `git diff --check` | exit 0; exit 0 |
| Each `raw_data` of the 16 captures in `input/`, looked for among them | Each found as its own capture only, none in doubt |
| `build-sliaflow.ps1`, then `run-slicer-tests.ps1 -Target Build -Headful` | the build matches the working tree; 211 run, 1 skipped, none failed, exit 0 |

Not run: a session with the real UC1 and UC2, IUMA's app, and `check-calibration.py`
(the recipe did not change).

## Human approval

*Closed at the project owner's request on 2026-12-29, who asked to commit, push, move the
card to completed and open a pull request.*

The manual steps were performed on 2026-12-30, as recorded above.

Not done: a recheck of the fourth review's fixes by the reviewer; a capture taken with the
cameras; and IUMA's confirmation of the recipe.
