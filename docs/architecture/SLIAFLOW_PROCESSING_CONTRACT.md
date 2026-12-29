# SLIAFlow processing contract

**Version 1.1.** 1.1 adds two optional fields, `SLIAFlow.RecordedCapture` and
`SLIAFlow.CalibrationDetail` (`SLIA-051`); a reader of 1.0 may ignore them.
Version 1.0 was written in `SLIA-046` with `ADR-0008`, and accepted with it
by the project owner on 2026-12-21. Nothing implements this contract yet
(`SLIA-047` to `SLIA-049`). A change to the
meaning, required fields or delivery guarantees raises the major version.
Minor versions may add ignorable optional fields. Receivers reject missing
or unsupported major versions on the processing links before using the data.

This document says what travels between IUMA's acquisition app (or its
stand-in), the distributor, the UC1 process, the UC2 process and Slicer. It
does not say how each process is built.

Prototype software, not clinically validated. Nothing in these messages is a
clinical result.

## 1. Processes and ports

```text
app or stand-in --18944 LiveView--> relay --18957--> Slicer
                                         --18958--> combined window
app or stand-in --18945 stereo--> Slicer
app or stand-in --18946 cube--> distributor <--18951 cube and control--> Slicer
                                           --18952 cube--> UC1 --18954 results, status--> Slicer
                                           --18953 cube--> UC2 --18956 results, status--> Slicer
```

| Port | Server | Client | Content |
| --- | --- | --- | --- |
| 18944 | App or stand-in | LiveView relay | LiveView, as the app sends it |
| 18945 | App or stand-in | Slicer | Stereo, as today |
| 18946 | App or stand-in | Distributor | HS cube, as the app sends it |
| 18951 | Distributor | Slicer | Cube, distributor status, capture reply; Slicer's capture request in the reverse direction |
| 18952 | Distributor | UC1 | Cube and work ID |
| 18953 | Distributor | UC2 | Cube and work ID |
| 18954 | UC1 | Slicer | UC1 results and status |
| 18956 | UC2 | Slicer | UC2 results and status |
| 18957 | LiveView relay | Slicer | LiveView, each frame unchanged |
| 18958 | LiveView relay | Combined window | The relay's token, then LiveView, each frame unchanged after its age |

- The relay (`ADR-0009`, `SLIA-058`) runs in a session started with `uc1_start`,
  `uc2_start` or `stratum_start`. Without it Slicer reads 18944 itself, as before.
  It keeps only the newest frame for each viewer, sends none to one that connects
  later, and disconnects both when the app's LiveView connection is lost. Its links
  carry the app's own messages, so sections 2 and 3 do not apply to them.
- On 18958 the relay's first message is one STRING, device name `LiveRelay`, whose text
  is the session's token (`-` for a relay started by hand). The combined window takes no
  frame from a sender whose first message is not that. Slicer's link has no such message.
- The relay passes on no frame older than 2 seconds, counted from its first byte from the
  app. On 18958 a STRING, device name `LiveAge`, goes before each frame with its age in
  seconds, and the window calls no picture live beyond 2 seconds in all. An age without a
  frame after it belongs to one that was left out. Slicer's link has no ages.

- Each port serves one active client. The existing transport serializes
  clients and can leave an additional connection waiting (`SLIA-018`).
- 18948 and 18949 stay reserved (`contract.RESERVED_PORTS`). 18947 and 18950
  were used by the producers that `SLIA-028` retired and are left unused, so
  that an old script cannot reach a new process by mistake.
- For the new links, server bind address, client destination and port are
  settings. The default is loopback. Off-host operation is deferred to
  `SLIA-053`, including which interfaces and peers may exchange data.
- The default ports were checked against tracked repository content and the
  project directories in `SLIA-046`. Runtime binds still check for a port
  already held by another process.
- The local SlicerOpenIGTLink command round-trip test uses 18955. UC2 uses
  18956 to avoid the overlap.

## 2. Messages and metadata

All messages on the new processing links in section 1 use OpenIGTLink header
version 2 with message metadata. Only two message types are used:

- **IMAGE** for cubes and result images.
- **STRING** for status and requests. Its text is one line for a person to
  read. Programs use the metadata for decisions.

STRING rather than STATUS, checked during `SLIA-046`: pyigtl, which the
stand-in and `igtl_transport` use, has no STATUS message (its types are
TRANSFORM, IMAGE, STRING, POINT and POSITION), and `igtl_transport` already
sends and receives STRING. OpenIGTLinkIF makes a `vtkMRMLTextNode` from an
incoming STRING and a `vtkMRMLIGTLStatusNode` from a STATUS. It copies the
metadata to `OpenIGTLink.<key>` node attributes. These attributes can keep
values absent from a later message. The stock connector also buffers by
device, and pyigtl's latest-message API coalesces messages under one device
name. New processing links therefore need ordered, message-level reads
with fresh metadata per message. Validate the frames before publishing
them to MRML. The existing HS Cube socket reader is the starting point;
it needs to retain the capture ID, handle status and send requests on
the same socket for 18951. The existing STRING helper needs version 2
metadata support.

Metadata keys are in the `SLIAFlow.` namespace, so that nobody mistakes them
for IUMA's. Values are text. A receiver ignores keys it does not know.

| Key | Value | On |
| --- | --- | --- |
| `SLIAFlow.ContractVersion` | This document's version, for example `1.0` | Every message |
| `SLIAFlow.CaptureId` | 32 lowercase hexadecimal characters (`uuid4().hex`) | Every message about a cube |
| `SLIAFlow.WorkId` | Capture ID for automatic work, request ID for a rerun | Bands on 18952/18953, worker status and results about that work, and distributor reports about that work |
| `SLIAFlow.Consumer` | `Slicer`, `UC1` or `UC2` | Distributor status about a delivery skipped for one consumer |
| `SLIAFlow.RequestId` | 32 lowercase hexadecimal characters (`uuid4().hex`) | CaptureRequest and CaptureReply |
| `SLIAFlow.RunId` | 32 lowercase hexadecimal characters (`uuid4().hex`) | Results, and status of a run |
| `SLIAFlow.SenderCaptureId` | The sender's own ID, as sent | Cube bands, when the sender declared one |
| `SLIAFlow.BandNumber` | 1 to N | Cube bands |
| `SLIAFlow.WavelengthNm` | Decimal number | Cube bands, when the sender declared it |
| `SLIAFlow.DataOrigin` | `simulated` or `received` | Every image |
| `SLIAFlow.SimulationDetail` | Free text, as the sender declared it | Every image, when declared |
| `SLIAFlow.RecordedCapture` | The recorded capture the cube is, for example `S-N-005-01` | Bands on 18946, from the stand-in without `--app-header` |
| `SLIAFlow.CalibrationDetail` | How the distributor calibrated the cube, or why it did not | Cube bands and result images, when calibration was asked for |
| `SLIAFlow.OutputFile` | File name the algorithm wrote, for example `svm.bmp` | Result images |
| `SLIAFlow.OutputIndex` | 1 to `OutputCount` | Result images |
| `SLIAFlow.OutputCount` | Number of images in the result | Result images |
| `SLIAFlow.State` | One word of section 8 or 9 | Status and CaptureReply |
| `SLIAFlow.Reason` | Free text | Status, when there is one |
| `SLIAFlow.RunSeconds` | Nonnegative finite decimal number | Status `finished` or `failed` for a started run |

Use the fields and device names defined for each message on its link. A
receiver rejects missing or invalid required fields and discards the
affected incomplete cube or result. The exceptions to requiring a capture
ID are connection-level status and status about app input before a complete
cube has been assigned its ID.

## 3. The cube

On 18951, 18952 and 18953 the distributor sends the cube in the app's own
form (`docs/hardware/acquisition_app_and_hardware.md` section 4.1): one IMAGE
per band, each declaring the whole cube and carrying one band as a sub-volume
at offset (0, 0, band - 1), with the pixel type the app sent. Bands are sent
in order, 1 to N.

- Device name `HsCube`, as on the app's port. Preserve the pixel values and
  IMAGE geometry when repacking for header version 2.
- Metadata on every band: `SLIAFlow.CaptureId`, `SLIAFlow.BandNumber`,
  `SLIAFlow.DataOrigin`, and `SLIAFlow.WavelengthNm`,
  `SLIAFlow.SimulationDetail` and `SLIAFlow.SenderCaptureId` when the sender
  declared them. Today's stand-in sends band number, wavelength and
  simulation provenance unless run with `--app-header`. Adding a sender
  capture ID to its metadata mode belongs to `SLIA-047`.
- Every band on a worker link carries the offer's work ID. Receivers require
  consecutive bands on one connection with matching capture and work IDs.
  Slicer uses the distributor's ID when publishing the received cube.
- A band without a declared wavelength has no `SLIAFlow.WavelengthNm`. It is
  omitted on the wire. Both workers keep the current input checks, including
  the existing wavelength fallback for a 109-band cube without wavelengths.
  If wavelengths are declared, validate the full grid for the worker;
  incomplete metadata does not qualify for the fallback.
  Raw uint16 stays viewable in Slicer and is refused for processing until
  suitable calibrated input is available.
- **Calibration** (`SLIA-051`, `ADR-0010`). Given one capture's references, or a
  folder of recorded captures among which the cube is found by its values, as the
  start commands do, the distributor sends a raw cube calibrated: float32,
  the crop at half the size, the references' wavelengths, twice the pixel spacing
  about the same centre. `SLIAFlow.CalibrationDetail` says so on every band, apart
  from the sender's origin and simulation detail. A raw cube it did not calibrate
  goes on unchanged, with the reason in that field; so does one that declares
  wavelengths on some bands only, which the references' never complete. A float32 cube is never
  changed and gets no such field. The field is the distributor's alone: one that came from the
  sender is never passed on.

## 4. Capture ID

- The distributor assigns a new `uuid4().hex` to each complete upstream
  reception. Downstream forwarding, replay and rerun keep that ID. A new
  upstream acquisition or resend receives a new ID, even with identical pixels.
- Every message derived from that cube carries it: the cube on all three
  ports, the status and the results of every run on it.
- It says which cube a message belongs to. It does not prove that the cube
  came from one capture: section 5 says what can be established.
- A distributor that was restarted makes new IDs. An ID is never derived from
  the pixels, the time or the sender's own ID.

## 5. Where a capture begins and ends

The app's stream marks neither the start nor the end of a cube. The
distributor applies this rule to the bands it receives on 18946:

| What arrives | What it establishes | What the distributor does |
| --- | --- | --- |
| Bands 1 to N, each one the next, on one connection | One cube, except for the last row | Gives it a capture ID and distributes it |
| A band that is not the next one | A band was lost, or another cube began | Drops the cube being received and reports its missing bands. A band 1 starts a new cube; any other band is dropped until a band 1 arrives |
| A change of size, pixel type, connection, or cube-level metadata, or 10 s without a band | The pending cube is invalid or incomplete | Drops and reports it. A valid band 1 may start a new cube |
| A capture that loses its last bands, then one that loses exactly the bands before them (A1, A2, B3) | Nothing: it looks like one cube | Cannot detect it. Known limit of `ADR-0008` |

- N is the third dimension of the size each band declares.
- 10 s is today's `CUBE_IDLE_SEC`. In the one measured cube the longest gap
  between bands was 0.16 s.
- A cube whose bands arrive out of order is dropped, although today's
  assembler accepts it. In the one measured cube the app sent its bands in
  order, 1 to 109. That could not be checked again with cameras during
  `SLIA-046`: none were connected. `SLIA-047` checks it with cameras if they
  are available, and the owner decides then if the rule holds.
- The IMAGE offset determines band number. If a band number is declared, it
  must agree with the offset. Validate IMAGE framing, CRC, slab dimensions,
  geometry, component count and pixel type before accepting a band.
  An invalid HsCube band drops any partial cube and reception resumes at a
  valid band 1. Close the connection if framing cannot be recovered.
- **A sender's own capture ID.** If used, it must be present on every band,
  constant within the capture, and distinct for different captures. Mixed
  presence also invalidates the partial cube. Whether IUMA is asked for
  such an ID is pending (owner, 2026-12-17).
- A dropped cube is reported on 18951 (section 8) with its missing bands, and
  is sent to nobody.

## 6. Results

Each file in the table is sent as one full-depth-one IMAGE with interleaved
uint8 RGB pixels, three components, samples across and lines down, in
decoded file order from the top left. The result dimensions must match the
run's input grid under the existing output checks.

| Process | Port | Device name | Images, in this order |
| --- | --- | --- | --- |
| UC1 | 18954 | `UC1Result` | `pca.bmp`, `svm.bmp`, `knn.bmp`, `kmeans.bmp`, `imageRGB.bmp` |
| UC2 | 18956 | `UC2Result` | `<folder>-BVMap.png` |

- The UC1 process applies the output checks of `ADR-0003` decision 5 before it
  sends anything, and sends the five images together or none of them.
  `CalibratedImage_BIP.bmp` is never sent.
- Metadata on every image: `SLIAFlow.CaptureId` and `SLIAFlow.DataOrigin`
  copied from the cube, `SLIAFlow.SimulationDetail` and
  `SLIAFlow.CalibrationDetail` when the cube had one,
  `SLIAFlow.WorkId`, `SLIAFlow.RunId`, `SLIAFlow.OutputFile`, `SLIAFlow.OutputIndex` and
  `SLIAFlow.OutputCount`.
- The pixels are the decoded file, bottom-up rows reversed and BGR turned to
  RGB for a BMP, with nothing resampled, recoloured or thresholded.
- One result is all the validated images of one worker, capture, work ID
  and run ID. Slicer checks required metadata, common provenance, dimensions,
  count and the expected file at each index before exposing the bundle.

## 7. Runs

- The process that runs the algorithm makes a new `uuid4().hex`, the run ID,
  for each run it starts.
- A run takes one cube for one work ID. Input refusal before a run starts
  carries the work ID and reason without a run ID or duration. If the
  worker disconnects mid-run, Slicer shows the connection loss.

## 8. Status and errors

Status is a STRING. Device names `DistributorStatus` on 18951, `UC1Status` on
18954 and `UC2Status` on 18956. It is sent at each change of state.

| `SLIAFlow.State` | Sent by | Means |
| --- | --- | --- |
| `waiting` | All | Connected, with no cube to work on |
| `receiving` | All | Bands of a cube are arriving |
| `running` | UC1, UC2 | A run has started on the cube with this capture ID |
| `finished` | UC1, UC2 | A validated result bundle follows on this connection |
| `failed` | All | The run, or the cube, failed; `SLIAFlow.Reason` says why |
| `skipped` | All | A cube was passed over, or dropped; `SLIAFlow.Reason` says why |

- Every status about an identified cube carries `SLIAFlow.CaptureId`.
  Status of a started run carries `SLIAFlow.RunId`. Its terminal status
  carries `SLIAFlow.RunSeconds`. `finished` introduces a result bundle.
  Slicer reports success only after validating that complete bundle.
- A cube dropped by section 5 has no capture ID. Its `skipped` status says
  which bands arrived and which are missing.
- Slicer shows the reason on screen. A failed run leaves the previous result
  shown and marked as previous, never fabricated output.

## 9. Capture in Slicer

In separated mode, Capture asks UC1 and UC2 to process the displayed cube
again. It leaves LiveView running and saves no frame (owner, 2026-12-17).

- Slicer sends a version 2 STRING named `CaptureRequest` with that capture ID
  and a fresh request ID on its existing 18951 socket. Allow one outstanding
  request. The distributor replies on that connection with a version 2
  STRING named `CaptureReply`, echoing both IDs and state `accepted` or
  `skipped`. A skipped reply includes the reason.
- Accept only a request for the distributor's latest complete cube. Offer
  that cube to both workers with the request ID as the work ID. The capture
  ID stays the same. Acceptance means the work was offered, and the workers
  report whether it ran, failed or was passed over.
- If the reply is lost on disconnect or times out, Slicer reports that
  acceptance is unknown and does not retry automatically. A reply is applied
  only to its matching outstanding request ID.

## 10. Late clients and replays

- On connection, Slicer receives the distributor's latest complete cube and
  each worker's latest terminal outcome. Each worker receives the distributor's
  latest work offer from band 1, with its original work ID. Replay is bounded
  to these latest items.
- A worker that already has the replayed work ID running, waiting or
  completed does not enqueue it again. A worker retains its latest terminal
  outcome, including a failure, and replays it to Slicer with the original
  IDs. After worker restart, retained state is empty and the latest offer
  may start a fresh run with a new run ID.
- Slicer ignores duplicate cubes and run bundles. Results and terminal status
  may arrive before their cube. Retain at most the latest complete outcome per
  worker for matching when the cube arrives. Apply current status only when
  the capture ID matches. Use each worker's stream order for replacements;
  UUIDs do not encode order. A failure for the current capture marks the
  earlier successful result as previous, including for a rerun of that capture.
- A newer live offer supersedes an older offer that has yet to start
  streaming on that connection. The distributor reports the affected worker,
  capture and work IDs on 18951.
- A distributor that was restarted holds no cube, and waits for the app.

## 11. Partial results

A worker serializes its result bundles. Slicer discards an incomplete bundle
on disconnect, a receive timeout, or the start of another result bundle.
The next connection replays the latest terminal outcome whole. If it is the
same result, it keeps the original run ID. Every image must match the
bundle introduced by `finished`.

## 12. Overlaps

Each worker allows one running item and one waiting item. The newest offer
wins the waiting slot, including reruns of the same cube. Report displaced
work as `skipped`, with its capture and work IDs. A reconnect replay of the
current offer does not take a second slot.

## 13. Queues and memory

pyigtl queues at most 100 messages and drops the oldest without saying so. A
measured cube has 109 bands.

- A sender queues a band only after the one before was written
  (`writtenMessageCount`), as the stand-in does.
- The distributor holds at most three cube payloads, shared by all consumers:
  the one being received, the newest complete one, and one older one still
  being sent. That is about 1.84 GB for 1080 x 1301 x 109 float32 or 5.79 GB
  for 4096 x 2160 x 109 uint16. This excludes buffers, workers and Slicer.
- Bound allocation by a total payload budget checked before allocating, and
  enforce a finite send-progress timeout per consumer. If another reception
  would exceed the cube or byte limit, release the oldest in-flight send or
  skip the incoming cube. Close a stalled connection mid-frame, so no
  consumer can mistake the next bytes for part of that frame. Report the
  affected consumer and capture to Slicer.
- `SLIA-047` measures peak memory and sets the default byte and timeout
  limits for the laptop. `SLIA-052` checks the whole session under load.

## 14. Provenance

The origin the sender declared travels unchanged, from the first band to the
last result:

- `simulated` when declared, with the sender's detail if supplied.
- `received` when the sender declared nothing, as the app and the stand-in's
  `--app-header` mode do. This means provenance was unavailable on arrival.

The origin, simulation detail and calibration detail must agree across all bands
of a capture and on every image of its results. Slicer refuses a result whose own
are not those of the cube on HS Cube. Each field is compared on its own: a
calibration detail inside the simulation detail does not count as one.

No process after 18946 changes either value, and none decides it from which
sender it thinks is connected (`ADR-0008` decision 7).

## 15. Out of scope

- Changes to IUMA's app, to UC1 or to UC2.
- New outputs such as probability maps or StO2: the partners have not
  delivered them.
- The stereo stream, which stays as it is between the app and Slicer.
