# Calibration of the app's raw cube

IUMA's app sends the raw uint16 cube. UC1 and UC2 need the calibrated float32
one. The distributor calibrates it (`SLIA-051`, `ADR-0010`): by itself when the cube
is one of the recorded captures in `input/`, and otherwise only when asked to.

**The calibration is ours and provisional.** It was deduced from IUMA's files and
IUMA has not confirmed it. Prototype software, not clinically validated.

## With the start commands

```powershell
.\stratum_start
```

Then, in IUMA's app, Load HS Cube with a capture's `raw_data.hdr`, and Send Capture.
Without the app:

```powershell
.\stratum_start -Cube input\S-N-005-01\S-N-005-01\raw_data.hdr
```

The distributor compares the cube with every `raw_data` in `input/`. The app sends a
cube as its file holds it, so the one that is equal in every value is the capture. It
is calibrated with that capture's references, and with the variant of the cube IUMA
delivered beside it (`LCTF_Calibrated_Cube_Single.hdr`: 1301 or 1080 samples). Any
capture can follow any other, and the app can be restarted in between.

- **A cube that is no recorded capture**, such as a new one from the camera, goes on
  raw, and UC1 and UC2 say why they do not run. Its references have to be given by
  hand, as below, or its whole folder put in `input/`.
- **Two folders with the same `raw_data`** can have different references. The sender's
  capture name decides, if it sends one and only one of them has it. Otherwise the
  cube goes on raw, with the folders named. The app sends no name.
- **A folder whose `raw_data` cannot be compared** (no header, a damaged one, or a file
  in use) may hold the same cube with other references. While it is there, **every** raw
  cube without a capture name goes on raw, and the detail names the folder: repair it or
  take it out of `input/`. A file with fewer bytes than the cube does not count.
- **The capture's files have to agree** before its variant is taken: `raw_data` and
  `WR` uint16 of one size, the delivered cube float32 with half the lines and the
  same bands, and the same wavelengths in the three. If not, the cube goes on raw.
- **Files replaced while the distributor runs are read again** for the next cube. A
  change is seen by the files' size, date and identity, taken before the cube is compared
  and again once its references are ready. If they changed in between, the cube goes on raw.
- **A calibrated cube is not calibrated again**, and needs no folder in `input/`: UC1 and
  UC2 run on it as it comes. IUMA's 1.0.0 cannot load one: it takes uint16 only.
  On the owner's laptop its exe was replaced on 2026-12-28 by a build of ours; the original is
  beside it, as `AcquisitionSystemApp.original-2026-09-21.exe`.
  The branch `send-calibrated-cube` of the owner's fork of the app loads float32 cubes
  (`.raw` or `.dat`, up to 2 GB) and Send Capture sends them as float32. The stand-in can
  send one too: `-Cube` with `LCTF_Calibrated_Cube_Single.hdr`. UC1 and UC2 run on it as it is.
- The same folder can be given to the distributor alone, with `--captures input`.

## The recipe

`lctf-flat-field`, version 1 (`tools/processing/stratum_processing/calibration.py`):

1. Take the central crop of `raw_data`, `WR`, `DR` and `DR_WR`: all the lines, by
   twice the samples delivered.
2. Halve it with the kernel [1 3 3 1]/8 in both directions, repeating the border
   pixel.
3. Compute `0.95 * (raw - DR) / (WR - DR_WR)`, with one dark band for all bands,
   and clip it to 0-1.5.
4. In the 1301-sample cubes only, replace each band by the mean of bands b-5 to
   b+4, fewer at the ends.

Where the white equals its dark, 0/0 gives 0 and a positive value over 0 gives
1.5. A white below its dark keeps its sign. IUMA's cubes have the same values
there. A saturated pixel is calibrated as any other.

| Captures | `--crop-samples` | `--band-averaging` |
| --- | --- | --- |
| `S-N-002-04`, `S-N-003-01` | 1080 | off |
| The other 14 | 1301 | on |

The raw cube does not say which variant applies, and a wrong one gives a
plausible image and another UC1 map. So neither setting has a default when the
references are given by hand.

**Open with IUMA.** On 2026-12-11 IUMA answered that the method uses `DR_DC`, the
dark with the camera covered. The delivered cubes use `DR` and `DR_WR`. When the
bands are averaged, and why, is not known either.

## With one recorded capture, named by hand

One parameter names the capture for the stand-in and for the references:

```powershell
.\scripts\development\run-separated-session.ps1 -RawCapture input\S-N-005-01\S-N-005-01 -CropSamples 1301 -BandAveraging on
```

Add `-StandInArguments "--app-header"` to send it exactly as the app does. The
cube then does not say which capture it is, and is not marked simulated. The
script therefore refuses another cube, port or calibration setting in
`-StandInArguments` and `-DistributorArguments`, and `-AppHost`. For another port,
use `-AppPort`. The distributor starts only after the stand-in has opened its
ports. If another sender holds the cube port, the session stops before connecting.

## With references given by hand

```powershell
cd tools\processing
..\..\.venv\Scripts\python.exe -m stratum_processing.distributor --references <folder with WR, DR and DR_WR> --references-of <capture or session> --crop-samples 1301 --band-averaging on
```

- **The references are the operator's responsibility.** References of any capture
  fit the raw cube of any other, and the app does not say which one it sends. The
  detail then says `match declared by the operator, not checked`.
- **Start the distributor again for each capture or session.** The references stop
  being used when the connection to the app is lost, or when a band names another
  capture, also if its cube is dropped or the band is refused. A refused message that is too
  damaged to tell which capture it named ends them too. A new session in the app on the same connection cannot be noticed.
- A raw cube that is not calibrated is passed on raw, with the reason. Slicer
  shows it; UC1 and UC2 refuse it.
- So is one that declares wavelengths on some bands only: they are not known, and
  the references' do not replace them. References whose own wavelengths do not
  rise from band to band as positive numbers are refused at the start.
- A float32 cube is never changed.

The cube and every result carry `SLIAFlow.CalibrationDetail`: the recipe and its
version, the variant, whose references they are, whether that was checked, and the
SHA-256 of `WR.raw`, `DR.raw` and `DR_WR.raw`. Slicer shows it with the origin and
refuses a result whose own is not the cube's, field by field. Nothing is written in `input/`.

## The check against IUMA's cubes

```powershell
.\.venv\Scripts\python.exe scripts\development\check-calibration.py
```

The check of the capture's files is the distributor's own. It also requires equal
dimensions for each pair of cubes and each pair of result images.
`--cubes-only` skips the workers and their files. A full run uses a temporary
folder under `build/` with a distinct case name for each invocation.

Run on 2026-12-28, all 16 captures, all 109 bands. "Largest difference" leaves out
the last line and the last sample; a difference there that is not finite is a
failure, named with its bands. The image columns are the share of pixels whose
colour differs between a run on our cube and one on IUMA's. They say how close the
two calibrations are, never how right a classification is.

| Capture | Samples | Largest difference | Last line and sample off | White not above dark | pca.bmp | svm.bmp | knn.bmp | kmeans.bmp | imageRGB.bmp | UC2 map |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| S-N-002-01 | 1301 | 1.2e-07 | 90% | 258 | 0.508% | 0.046% | 0.018% | 0.387% | 0.139% | 0.169% |
| S-N-002-02 | 1301 | 1.2e-07 | 98% | 258 | 0.217% | 0.062% | 0.038% | 0.383% | 0.164% | 0.169% |
| S-N-002-03 | 1301 | 1.2e-07 | 91% | 258 | 0.340% | 0.039% | 0.032% | 0.183% | 0.039% | 0.170% |
| S-N-002-04 | 1080 | 1.2e-07 | 96% | 2 | 0.371% | 0.017% | 0.003% | 0.117% | 0.018% | 0.186% |
| S-N-003-01 | 1080 | 1.2e-07 | 96% | 2554 | 4.887% | 0.082% | 0.076% | 0.242% | 0.119% | 0.186% |
| S-N-003-02 | 1301 | 1.2e-07 | 100% | 11722 | 2.721% | 0.059% | 0.036% | 0.191% | 0.044% | 0.170% |
| S-N-003-03 | 1301 | 1.2e-07 | 100% | 173 | 0.780% | 0.054% | 0.031% | 0.465% | 0.096% | 0.178% |
| S-N-005-01 | 1301 | 1.2e-07 | 100% | 59595 | 2.141% | 0.066% | 0.031% | 0.182% | 0.069% | 0.171% |
| S-N-005-02 | 1301 | 1.2e-07 | 100% | 161 | 0.666% | 0.041% | 0.027% | 0.577% | 0.231% | 0.171% |
| S-N-005-03 | 1301 | 1.2e-07 | 98% | 161 | 0.074% | 0.039% | 0.011% | 0.222% | 0.030% | 0.170% |
| S-N-006-01 | 1301 | 1.2e-07 | 100% | 53608 | 1.441% | 0.054% | 0.035% | 2.055% | 0.170% | 0.170% |
| S-N-006-02 | 1301 | 1.2e-07 | 95% | 53608 | 0.310% | 0.061% | 0.035% | 0.250% | 0.082% | 0.169% |
| S-N-006-03 | 1301 | 1.2e-07 | 98% | 53608 | 0.841% | 0.051% | 0.024% | 1.624% | 0.430% | 0.170% |
| S-N-007-01 | 1301 | 1.2e-07 | 98% | 386947 | 0.139% | 0.063% | 0.028% | 0.211% | 0.117% | 0.170% |
| S-N-007-02 | 1301 | 1.2e-07 | 99% | 386947 | 0.459% | 0.066% | 0.056% | 0.256% | 0.035% | 0.170% |
| S-N-007-03 | 1301 | 1.2e-07 | 80% | 386947 | 0.133% | 0.031% | 0.009% | 0.150% | 0.025% | 0.152% |

- **The last line and the last sample differ, and the cause is not known.** Five
  rules for the border, and halving before cropping, were tried without success.
  They are 0.17 to 0.19 % of the pixels.
- `kmeans.bmp` and `imageRGB.bmp` also change between two runs on one cube, by
  less than 0.01 % in the runs recorded in `uc1_changes.md`. Most of the
  difference shown is therefore not that. `kmeans.bmp` moved most, 2.1 % on
  `S-N-006-01`.
- `DR` is not dark in `S-N-002-01`, `-02` and `-03`: light reached the sensor. The
  recipe gives IUMA's cubes there too; neither corrects it.

## Time and memory

One session on 2026-12-28, `S-N-005-01` sent once with the app's header, UC1 and
UC2 connected and running on the result:

| What | Measured |
| --- | --- |
| Reading and reducing the references, once at the start | 5.1 s, 590 MB kept |
| Calibrating the cube, 4096 x 2160 x 109 to 1301 x 1080 x 109 | 5.91 s |
| Cubes in the distributor at once, raw and calibrated | 2424 MB |
| The distributor's peak: working set, private memory | 4021 MB, 4615 MB |

One run on the development computer, so not a guarantee. The raw cube is released
once it is calibrated.
