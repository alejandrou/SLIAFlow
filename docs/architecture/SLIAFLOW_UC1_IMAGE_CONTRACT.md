# SLIAFlow UC1 image contract

> The earlier OpenIGTLink contract (result roles, wire metadata, ports 18944,
> 18945, 18947 and 18950, demo mode, precedence, banners and the `UC1_RGB`
> background) was removed from this document: the module no longer implements
> it (`ADR-0003`, `ADR-0004`, `SLIA-028`).

## SLIA-027 in-Slicer UC1 outputs

SLIAFlow runs `stratum.opt.intermediate.exe` on one cube per Capture - the
calibrated LCTF cube of the IUMA capture chosen under Recorded capture, read
from disk (`ADR-0006`), or the last cube received from IUMA's app, mapped onto
the model's 93 bands (`ADR-0004`) - and shows five of the images it writes, by
exact file name, each at the cube's own lines and samples:

| File | Stage |
| --- | --- |
| `pca.bmp` | PCA |
| `svm.bmp` | SVM |
| `knn.bmp` | KNN filtering |
| `kmeans.bmp` | K-means |
| `imageRGB.bmp` | majority-voting map, the default selection |

`CalibratedImage_BIP.bmp` is never read: `saveBIPtoBMP` writes it without row
padding.

`writeKNNBMP` paints `svm.bmp` and `knn.bmp` from `FOUR_COLORS_MAP` in
`BitmapWriter.hpp`, indexed by class:

| Class | Meaning | `FOUR_COLORS_MAP` |
| --- | --- | --- |
| 0 | Pixel Not Labeled | white |
| 1 | Normal Tissue | green |
| 2 | Tumor Tissue | red |
| 3 | Hypervascularized Tissue | blue |
| 4 | Background | black |

`kmeans.bmp` is painted from `COLOR_MAP` with arbitrary cluster numbers and
`pca.bmp` is not a classification, so neither shares this legend. The
ground-truth overlay that once drew a case's `gtMap` with this legend was
retired by `ADR-0005`.

### Validation

A run's outputs are accepted together or not at all. Each file must:

- exist in `build/uc1/UC1/gpu_single_bsq/source/output/<cube>/`;
- be no older than the build lock's timestamp, taken immediately before the
  process started (outputs are cleared before every run);
- start with `BM`, have its pixels at byte 54, a 40-byte info header, one plane,
  24 bits per pixel and no compression;
- be `samples x lines` of the cube, with a positive (bottom-up) height;
- be exactly `54 + lines * (3 * samples + padding)` bytes long. `bfSize` and
  `biSizeImage` are not read: UC1 writes `bfSize` without the padding.

The run itself fails on a nonzero exit, a crash, failure to start, a
`Path too long` line on either stream, or the 60 s timeout. Before it starts,
the executable, the SVM model file sizes, a free lock and path lengths under 128
characters are required.

A cube is used only when its ENVI header and data file agree (data type 4,
BSQ, byte order 0, size), its wavelengths are present, and they are IUMA's LCTF
grid, which the band mapping is defined for (`ADR-0004` decisions 4 and 6).

### Presentation and provenance

Each image is decoded losslessly (rows reversed to top-first, BGR to RGB) into a
module-owned `vtkMRMLVectorVolumeNode` with IJK-to-RAS directions
`diag(-1, -1, 1)`, the same upright directions as LiveView, and shown alone in
Tumour Delineation. Nothing is resampled, recoloured, thresholded or composited.
The nodes are not saved with the scene and are removed on scene close and module
exit.

| Attribute | Value |
| --- | --- |
| `SLIAFlow.Owner` | `Uc1Output` |
| `SLIAFlow.OutputFile` | the file name |
| `SLIAFlow.RecordedCase` | the cube's name: the capture ID, such as `S-N-002-04`, or `received-from-app` |
| `SLIAFlow.DataOrigin` | `simulated` |
| `SLIAFlow.SimulationDetail` | `real UC1 pipeline, recorded IUMA LCTF capture S-N-002-04, calibrated by IUMA (simulated acquisition)`, with the capture's ID |
| `SLIAFlow.CaptureId` | one `uuid4().hex` per Capture, shared by its five outputs, never reused |

While a Capture is processing, and after one fails, the previous result stays
on screen with `PREVIOUS RESULT - not from the current capture` at the top of
the view and in the result status.

Since `SLIA-036` a Capture can also run on the last cube received from IUMA's
acquisition app. Its outputs, and the received cube itself, carry
`SLIAFlow.DataOrigin = received`, `SLIAFlow.RecordedCase = received-from-app`
and a `SLIAFlow.SimulationDetail` that starts with the producer and names the
host and port, the reception time, and that the sender may have captured the
cube live or replayed a stored one. A cube from the stand-in, whose messages
say `SLIAFlow.DataOrigin = simulated`, keeps `simulated`
(`extensions/SLIAFlow/README.md`).

## SLIA-049 outputs received from the UC1 process

With **Processing** set to **Separate processes** (`ADR-0008`), the five images
come from the UC1 process, which runs the same build with the same
`SLIAFlowUc1Run` code, as `UC1Result` images after a `finished` status
(`docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md`, sections 6 to 8): RGB
uint8, top row first, numbered 1 to 5 in the order `pca.bmp`, `svm.bmp`,
`knn.bmp`, `kmeans.bmp`, `imageRGB.bmp`, decoded by the process as SLIAFlow
decodes the files. SLIAFlow puts them in the same five nodes, with:

| Attribute | Value |
| --- | --- |
| `SLIAFlow.CaptureId` | the distributor's capture ID of the cube |
| `SLIAFlow.RunId`, `SLIAFlow.WorkId` | the process's run and work IDs |
| `SLIAFlow.RecordedCase` | `received-from-app` |
| `SLIAFlow.DataOrigin` | the cube's, which every image must declare |
| `SLIAFlow.SimulationDetail` | `real UC1 pipeline, ` followed by the cube's own detail |

The five images must declare the same origin and simulation detail, and those
the cube on HS Cube was sent with; otherwise the result is refused. The received
cube's node keeps its sender's detail unchanged in
`SLIAFlow.DeclaredSimulationDetail` for that comparison.

A result is shown only with its own cube. When a new cube arrives, the result
shown stays, with `PREVIOUS RESULT - not from the current capture`, until a
whole result of that cube passes the checks. A failed run, or a refused result,
of the cube shown also marks it previous, with `PREVIOUS RESULT - a later run on
this cube failed` (`extensions/SLIAFlow/README.md`).

This contract is for prototype visualization and developer verification only.
It does not establish clinical validity, diagnostic meaning, or a safe use of
private or identifiable medical data.
