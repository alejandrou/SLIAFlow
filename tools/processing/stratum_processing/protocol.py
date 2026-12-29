"""What the distributor sends and reads, by the processing contract.

The contract is docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md, version 1.1
(SLIA-046, ADR-0008). The keys the reader already knows are taken from it, so
that one name is never spelled twice.
"""

from __future__ import annotations

from .shared import receivedCube, results

CONTRACT_VERSION = "1.1"

# Section 1: the ports. The app's HS cube port is its base port + 2.
APP_CUBE_PORT = 18946
# LiveView: the app's port, and the relay's for each viewer (SLIA-058, ADR-0009).
APP_LIVE_PORT = 18944
LIVE_SLICER_PORT = 18957
LIVE_WINDOW_PORT = 18958
# The STRING the relay sends the combined window before any frame: its text is the
# session's token, or "-" for a relay and a window started by hand.
LIVE_RELAY_DEVICE_NAME = "LiveRelay"
NO_LIVE_TOKEN = "-"
# The STRING before each frame on that link: the frame's age then, in seconds.
LIVE_AGE_DEVICE_NAME = "LiveAge"
# A picture is live for this long from the arrival of its first byte from the app.
LIVE_SEC = 2.0
SLICER_PORT = 18951
UC1_PORT = 18952
UC2_PORT = 18953
# The UC1 and UC2 processes' own ports, which Slicer reads (SLIA-049, SLIA-048).
UC1_RESULT_PORT = results.UC1_PORT
UC2_RESULT_PORT = results.UC2_PORT
DEFAULT_HOST = "127.0.0.1"

# The consumers, as `SLIAFlow.Consumer` names them.
SLICER = "Slicer"
UC1 = "UC1"
UC2 = "UC2"
WORKERS = (UC1, UC2)

# Device names (sections 3, 8 and 9).
CUBE_DEVICE_NAME = "HsCube"
STATUS_DEVICE_NAME = "DistributorStatus"
REQUEST_DEVICE_NAME = "CaptureRequest"
REPLY_DEVICE_NAME = "CaptureReply"
UC1_STATUS_DEVICE_NAME = results.UC1_STATUS_DEVICE
UC1_RESULT_DEVICE_NAME = results.UC1_RESULT_DEVICE
UC2_STATUS_DEVICE_NAME = results.UC2_STATUS_DEVICE
UC2_RESULT_DEVICE_NAME = results.UC2_RESULT_DEVICE

# Section 2: metadata keys.
CONTRACT_VERSION_KEY = receivedCube.CONTRACT_VERSION_KEY
CAPTURE_ID_KEY = receivedCube.CAPTURE_ID_KEY
WORK_ID_KEY = receivedCube.WORK_ID_KEY
SENDER_CAPTURE_ID_KEY = receivedCube.SENDER_CAPTURE_ID_KEY
BAND_NUMBER_KEY = receivedCube.BAND_NUMBER_KEY
WAVELENGTH_KEY = receivedCube.WAVELENGTH_KEY
DATA_ORIGIN_KEY = receivedCube.DATA_ORIGIN_KEY
SIMULATION_DETAIL_KEY = receivedCube.SIMULATION_DETAIL_KEY
CALIBRATION_DETAIL_KEY = receivedCube.CALIBRATION_DETAIL_KEY
CONSUMER_KEY = "SLIAFlow.Consumer"
REQUEST_ID_KEY = "SLIAFlow.RequestId"
STATE_KEY = "SLIAFlow.State"
REASON_KEY = "SLIAFlow.Reason"
RUN_ID_KEY = results.RUN_ID_KEY
RUN_SECONDS_KEY = results.RUN_SECONDS_KEY
OUTPUT_FILE_KEY = results.OUTPUT_FILE_KEY
OUTPUT_INDEX_KEY = results.OUTPUT_INDEX_KEY
OUTPUT_COUNT_KEY = results.OUTPUT_COUNT_KEY

# Section 14: the origin of a cube whose sender declared none.
RECEIVED_ORIGIN = "received"

# Sections 8 and 9: states.
STATE_WAITING = "waiting"
STATE_RECEIVING = "receiving"
STATE_SKIPPED = "skipped"
STATE_ACCEPTED = "accepted"
STATE_RUNNING = results.STATE_RUNNING
STATE_FINISHED = results.STATE_FINISHED
STATE_FAILED = results.STATE_FAILED


def bandMetadata(cube, captureId: str, bandIndex: int, workId: str | None) -> dict[str, str]:
    """Section 3: the metadata of one band of a distributed cube.

    `cube` is the reader's `AssembledCube`. The origin and the simulation
    detail are the sender's, unchanged (section 14), and so is the wavelength
    as the sender wrote it (SLIA-047 review); a band without a declared
    wavelength has none.
    """
    metadata = {
        CONTRACT_VERSION_KEY: CONTRACT_VERSION,
        CAPTURE_ID_KEY: captureId,
        BAND_NUMBER_KEY: str(bandIndex + 1),
        DATA_ORIGIN_KEY: cube.dataOrigin or RECEIVED_ORIGIN,
    }
    wavelength = cube.wavelengths[bandIndex] if cube.wavelengths else None
    if wavelength is not None:
        metadata[WAVELENGTH_KEY] = wavelength
    if cube.simulationDetail is not None:
        metadata[SIMULATION_DETAIL_KEY] = cube.simulationDetail
    if cube.calibrationDetail is not None:
        metadata[CALIBRATION_DETAIL_KEY] = cube.calibrationDetail
    if cube.senderCaptureId is not None:
        metadata[SENDER_CAPTURE_ID_KEY] = cube.senderCaptureId
    if workId is not None:
        metadata[WORK_ID_KEY] = workId
    return metadata


def statusMetadata(state: str, reason: str | None = None, **ids) -> dict[str, str]:
    """Section 8: a status, with the IDs it is about (CaptureId=..., WorkId=..., Consumer=...).

    A worker's status may also say its RunId=... and RunSeconds=... (text).
    """
    metadata = {CONTRACT_VERSION_KEY: CONTRACT_VERSION, STATE_KEY: state}
    keys = {"CaptureId": CAPTURE_ID_KEY, "WorkId": WORK_ID_KEY, "Consumer": CONSUMER_KEY,
            "RequestId": REQUEST_ID_KEY, "RunId": RUN_ID_KEY, "RunSeconds": RUN_SECONDS_KEY}
    for name, value in ids.items():
        if value is not None:
            metadata[keys[name]] = value
    if reason:
        metadata[REASON_KEY] = reason
    return metadata
