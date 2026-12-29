import datetime
import importlib
import logging
import time
import uuid
from pathlib import Path

import numpy as np
import slicer
import vtk
from slicer.i18n import tr as _
from slicer.ScriptedLoadableModule import ScriptedLoadableModuleLogic
from vtk.util import numpy_support

from .SLIAFlowCalibratedCube import (
    CalibratedCube,
    CalibratedCubeError,
    loadCalibratedCube,
    nearestBand,
    readCalibratedCube,
)
from .SLIAFlowCaptures import DEFAULT_CAPTURE_ID, captureHeader, findCaptures
from .SLIAFlowConnections import SLIAFlowConnections
from .SLIAFlowParameterNode import (
    CAPTURE_ID_ATTRIBUTE,
    DATA_ORIGIN_ATTRIBUTE,
    OUTPUT_FILE_ATTRIBUTE,
    OWNER_ATTRIBUTE,
    RECEIVED_CUBE_NAME,
    RECEIVED_ORIGIN,
    RECORDED_CASE_ATTRIBUTE,
    SIMULATED_ORIGIN,
    SIMULATION_DETAIL_ATTRIBUTE,
    UC2_PARAMETERS_ATTRIBUTE,
    WAVELENGTHS_ASSUMED_ATTRIBUTE,
    WAVELENGTHS_ATTRIBUTE,
    SLIAFlowParameterNode,
    appLiveViewDetail,
    calibratedCubeDetail,
    receivedCubeDetail,
    uc1ResultDetail,
    uc2ResultDetail,
)
from .SLIAFlowResults import provenanceText
from .SLIAFlowUc1Input import LCTF_WAVELENGTHS_NM, Uc1Input, describeUc1Input
from .SLIAFlowUc1Run import (
    OUTPUT_FILE_NAMES,
    Uc1Build,
    Uc1Run,
    Uc1RunError,
    assertUc1PathsFit,
    assertUc1SizeFits,
    findRepositoryRoot,
)
from .SLIAFlowUc2Run import (
    Uc2Build,
    Uc2Run,
    uc2ParametersText,
)
from .SLIAFlowWorkCube import (
    ASSUMED_WAVELENGTHS_TEXT,
    NO_WAVELENGTHS_REFUSAL,
    RAW_REFUSAL,
    removeWorkCube,
    writeWorkCube,
)

# SLIA-048: the run and work a map received from the UC2 process came from
# (contract sections 6 and 8).
RUN_ID_ATTRIBUTE = "SLIAFlow.RunId"
WORK_ID_ATTRIBUTE = "SLIAFlow.WorkId"


class SLIAFlowLogic(ScriptedLoadableModuleLogic):
    """Own the camera, the capture snapshot, the UC1 and UC2 runs, their output nodes and the
    connections."""

    OPENCV_REQUIREMENT = "opencv-python-headless==5.0.0.93"
    CAMERA_WIDTH_PX = 640
    CAMERA_HEIGHT_PX = 480
    CAMERA_TIMER_INTERVAL_MS = 66
    # The panels show a volume by name, so the name is the thing itself and
    # nothing else: the camera, or the output file it was decoded from. Not
    # "LiveView": an OpenIGTLink connector receiving the app's LiveView device
    # adopts the first vector volume of that name and writes into it (SLIA-035).
    LIVE_VOLUME_NAME = "Laptop camera"
    # SLIA-037: the app's LiveView frames are copied here, never into the camera
    # volume, so that neither source can write into the other's picture.
    APP_LIVE_VIEW_NAME = "LiveView from the app"
    APP_LIVE_VIEW_OWNER = "AppLiveView"
    # Row-major IJK-to-RAS directions. See _applyLiveVolumeGeometry.
    LIVE_VOLUME_DIRECTIONS = ((-1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, 1.0))

    # Where a capture's files live, relative to the repository root.
    CAPTURES_RELATIVE_PATH = Path("workspace") / "captures"
    # IUMA's recorded captures (ADR-0006): Capture shows the chosen one's
    # calibrated float32 cube in HS Cube and runs UC1 on it, mapped onto the
    # model's bands (SLIA-033, `SLIAFlowUc1Input`), and UC2.
    INPUT_RELATIVE_PATH = Path("input")
    SNAPSHOT_PREFIX = "output_laptop_camera_"
    APP_SNAPSHOT_PREFIX = "output_app_liveview_"
    SNAPSHOT_TIME_FORMAT = "%Y%m%d-%H%M%S"

    OUTPUT_OWNER = "Uc1Output"
    OUTPUT_VOLUME_NAME_FORMAT = "{fileName}"
    OUTPUT_COMPONENTS = 3

    CUBE_OWNER = "RecordedCube"

    # SLIA-036: the last complete cube received from the app's HS Cube port, and
    # where Capture writes it for UC1 and UC2 (owner decision 3). One of each.
    RECEIVED_CUBE_OWNER = "ReceivedCube"
    # SLIA-047: the distributor's capture ID of a received cube. Capture gives
    # its own run a new capture ID; this one stays, so that the cube can still
    # be matched to the distributor's and to the messages about it (contract
    # section 4).
    DISTRIBUTOR_CAPTURE_ID_ATTRIBUTE = "SLIAFlow.DistributorCaptureId"
    # SLIA-049: the simulation detail as the cube's sender declared it, absent
    # when it declared none. SIMULATION_DETAIL_ATTRIBUTE adds the reception to
    # it, so a result's own detail cannot be compared with that one.
    DECLARED_DETAIL_ATTRIBUTE = "SLIAFlow.DeclaredSimulationDetail"
    # SLIA-051: the distributor's calibration detail of the cube, absent when it
    # sent none. Apart from the one above, so that a result is compared with each.
    CALIBRATION_DETAIL_ATTRIBUTE = "SLIAFlow.CalibrationDetail"
    RECEIVED_RUN_RELATIVE_PATH = Path("workspace") / "received-cube"
    # Written when no wavelengths are sent: a 109-band cube is taken to be on
    # IUMA's LCTF grid (ADR-0004 context), and nothing else is assumed.
    # SLIA-048: the rule and the texts are SLIAFlowWorkCube's, shared with the
    # UC2 process.
    ASSUMED_WAVELENGTHS_TEXT = ASSUMED_WAVELENGTHS_TEXT
    RAW_PIXEL_TYPE = "raw uint16"
    CALIBRATED_PIXEL_TYPE = "calibrated float32"
    RECEIVED_RAW_REFUSAL = RAW_REFUSAL
    RECEIVED_NO_WAVELENGTHS_REFUSAL = NO_WAVELENGTHS_REFUSAL

    # SLIA-021: the one map UC2 writes per capture, named as its file.
    VASCULAR_OWNER = "Uc2Output"

    # The colour preview: the bands nearest these wavelengths as R, G and B,
    # on one fixed scale where this reflectance is full brightness. A display
    # mapping of a derived picture, never of the cube's stored values.
    PREVIEW_OWNER = "CalibratedCubePreview"
    PREVIEW_WAVELENGTHS_NM = (650.0, 550.0, 470.0)
    PREVIEW_FULL_SCALE_REFLECTANCE = 1.0
    PREVIEW_WAVELENGTHS_ATTRIBUTE = "SLIAFlow.PreviewWavelengthsNm"
    PREVIEW_VOLUME_NAME_FORMAT = "{cube} colour preview"

    # One pixel's stored values against wavelength, for the module panel's plot.
    SPECTRUM_OWNER = "PixelSpectrum"
    SPECTRUM_WAVELENGTH_COLUMN = _("Wavelength (nm)")
    SPECTRUM_VALUE_COLUMN = _("Reflectance (stored value)")
    SPECTRUM_RAW_VALUE_COLUMN = _("Raw count (uncalibrated)")
    SPECTRUM_TITLE_FORMAT = _("{cube}, pixel column {column}, row {row}")

    CAMERA_UNAVAILABLE_MESSAGE = _(
        "No camera could be opened. Check the camera index, Windows camera "
        "permissions, and whether another application is using the camera."
    )
    CAMERA_READ_ERROR_MESSAGE = _(
        "The camera stopped providing valid frames. Check the device connection "
        "and whether another application is using the camera."
    )
    CAMERA_DISPLAY_ERROR_MESSAGE = _(
        "The camera frame could not be drawn, so LiveView was stopped. The "
        "camera itself is fine. Reload the module, or switch to the SLIAFlow "
        "layout and start LiveView again."
    )
    CAMERA_SUPPORT_MISSING_MESSAGE = _(
        "Camera support is not installed. Choose Install Camera Support, then "
        "restart Slicer."
    )

    def __init__(self) -> None:
        super().__init__()
        self._cameraCapture = None
        self._cameraTimer = None
        self._cameraTimeoutCallback = None
        self._frameCallback = None
        self._errorCallback = None
        # SLIA-037: LiveView from the app, polled from the connections.
        self._appLiveTimer = None
        self._appLivePoll = None
        self._appLiveCallback = None
        self._appLiveTimeoutCallback = None
        # The run environment. None means the repository this module is in and
        # a real QProcess; a test points both somewhere else.
        self._repositoryRootOverride = None
        self._processFactory = None
        # SLIA-035: the client connectors to IUMA's acquisition app.
        self.connections = SLIAFlowConnections()
        # SLIA-036: a received cube is assembled straight into a volume's image.
        self.connections.allocateCube = self.allocateReceivedCube
        # SLIA-047: the distributor's cube sent again after a reconnection is
        # not received again, so its preview and spectrum stay.
        self.connections.isCubeAlreadyReceived = self.holdsReceivedCube
        self._calibratedCubeHeaderOverride = None
        # ADR-0006: the recorded capture Capture reads, by ID. It is kept here
        # and not in the parameter node, so a saved scene does not carry it
        # into another session (SLIA-040 owner decision 1). The widget sets
        # captureIdChanged to keep its list on the capture Capture reads.
        self.captureIdChanged = None
        self._captureId = DEFAULT_CAPTURE_ID
        self.currentRun: Uc1Run | None = None
        self.currentUc2Run: Uc2Run | None = None

    @staticmethod
    def openCVAvailable(importer=importlib.import_module) -> bool:
        try:
            importer("cv2")
        except (ImportError, OSError):
            return False
        return True

    @staticmethod
    def frameToRGBKJI(bgrFrame):
        frame = np.asarray(bgrFrame)
        if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError("OpenCV camera frames must be HxWx3 uint8 arrays")
        return np.ascontiguousarray(frame[:, :, ::-1][np.newaxis, ...])

    @property
    def cameraActive(self) -> bool:
        return self._cameraCapture is not None and self._cameraTimer is not None

    def startCamera(
        self,
        cameraIndex,
        frameCallback,
        errorCallback,
        *,
        cv2Module=None,
        captureFactory=None,
        timerFactory=None,
    ) -> bool:
        self.stopCamera()

        if cv2Module is None:
            try:
                cv2Module = importlib.import_module("cv2")
            except (ImportError, OSError):
                errorCallback(self.CAMERA_SUPPORT_MISSING_MESSAGE)
                return False
        if captureFactory is None:
            captureFactory = cv2Module.VideoCapture

        capture = None
        for backend in (
            cv2Module.CAP_MSMF,
            cv2Module.CAP_DSHOW,
            None,
        ):
            try:
                candidate = (
                    captureFactory(cameraIndex, backend)
                    if backend is not None
                    else captureFactory(cameraIndex)
                )
            except Exception:
                continue
            try:
                opened = bool(candidate.isOpened())
            except Exception:
                opened = False
            if opened:
                capture = candidate
                break
            try:
                candidate.release()
            except Exception:
                pass

        if capture is None:
            errorCallback(self.CAMERA_UNAVAILABLE_MESSAGE)
            return False

        try:
            capture.set(cv2Module.CAP_PROP_FRAME_WIDTH, self.CAMERA_WIDTH_PX)
            capture.set(cv2Module.CAP_PROP_FRAME_HEIGHT, self.CAMERA_HEIGHT_PX)
            if timerFactory is None:
                import qt

                timer = qt.QTimer()
            else:
                timer = timerFactory()

            self._cameraCapture = capture
            self._cameraTimer = timer
            self._frameCallback = frameCallback
            self._errorCallback = errorCallback
            self._cameraTimeoutCallback = self._onCameraTimeout
            timer.connect("timeout()", self._cameraTimeoutCallback)
            timer.setInterval(self.CAMERA_TIMER_INTERVAL_MS)
            timer.start()
        except Exception:
            try:
                capture.release()
            except Exception:
                pass
            self._cameraCapture = None
            self._cameraTimer = None
            self._cameraTimeoutCallback = None
            self._frameCallback = None
            self._errorCallback = None
            errorCallback(self.CAMERA_UNAVAILABLE_MESSAGE)
            return False
        return True

    def _onCameraTimeout(self) -> None:
        capture = self._cameraCapture
        frameCallback = self._frameCallback
        errorCallback = self._errorCallback
        if capture is None or frameCallback is None or errorCallback is None:
            return

        try:
            frameRead, bgrFrame = capture.read()
            if not frameRead or bgrFrame is None:
                raise RuntimeError("Camera read failed")
            rgbFrame = self.frameToRGBKJI(bgrFrame)
        except Exception:
            logging.exception("SLIAFlow: the camera stopped providing valid frames")
            self.stopCamera()
            errorCallback(self.CAMERA_READ_ERROR_MESSAGE)
            return

        try:
            frameCallback(rgbFrame)
        except Exception:
            # Drawing the frame is not reading it. A closed view, a removed
            # node or a VTK error reported as a camera fault sends the operator
            # to the device, and none of the advice that comes with that
            # message can fix it. The traceback is logged because this branch
            # is the only record of what actually failed.
            logging.exception("SLIAFlow: the camera frame could not be displayed")
            self.stopCamera()
            errorCallback(self.CAMERA_DISPLAY_ERROR_MESSAGE)

    def stopCamera(self) -> None:
        timer = self._cameraTimer
        capture = self._cameraCapture
        timeoutCallback = self._cameraTimeoutCallback
        self._cameraTimer = None
        self._cameraCapture = None
        self._cameraTimeoutCallback = None
        self._frameCallback = None
        self._errorCallback = None

        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass
            if timeoutCallback is not None:
                try:
                    timer.disconnect("timeout()", timeoutCallback)
                except Exception:
                    pass
        if capture is not None:
            try:
                capture.release()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # LiveView from the app (SLIA-037)
    # ------------------------------------------------------------------

    @property
    def appLiveViewActive(self) -> bool:
        return self._appLiveTimer is not None

    @property
    def liveActive(self) -> bool:
        """Whether a live source, the laptop camera or the app's LiveView, runs."""
        return self.cameraActive or self.appLiveViewActive

    def startAppLiveView(self, updateCallback, *, poll=None, timerFactory=None) -> bool:
        """Hand `updateCallback` each LiveViewUpdate of the app's LiveView, on a timer.

        `poll` defaults to the connections' `takeLiveViewFrame`; it may return
        None for nothing new. Opens no camera.
        """
        self.stopAppLiveView()
        if timerFactory is None:
            import qt

            timer = qt.QTimer()
        else:
            timer = timerFactory()
        self._appLiveTimer = timer
        self._appLivePoll = poll or self.connections.takeLiveViewFrame
        self._appLiveCallback = updateCallback
        self._appLiveTimeoutCallback = self._onAppLiveViewTimeout
        timer.connect("timeout()", self._appLiveTimeoutCallback)
        timer.setInterval(self.CAMERA_TIMER_INTERVAL_MS)
        timer.start()
        return True

    def _onAppLiveViewTimeout(self) -> None:
        self.pollAppLiveView()

    def pollAppLiveView(self) -> None:
        """Hand the callback the app's LiveView as it is now, without waiting for the timer."""
        poll, callback = self._appLivePoll, self._appLiveCallback
        if poll is None or callback is None:
            return
        update = poll()
        if update is not None:
            callback(update)

    def stopAppLiveView(self) -> None:
        timer, timeoutCallback = self._appLiveTimer, self._appLiveTimeoutCallback
        self._appLiveTimer = None
        self._appLivePoll = None
        self._appLiveCallback = None
        self._appLiveTimeoutCallback = None
        if timer is not None:
            try:
                timer.stop()
                timer.disconnect("timeout()", timeoutCallback)
            except Exception:
                pass

    @classmethod
    def appLiveViewNode(cls):
        """The module-owned volume showing the app's LiveView, or None."""
        for node in slicer.util.getNodesByClass("vtkMRMLVectorVolumeNode"):
            if node.GetAttribute(OWNER_ATTRIBUTE) == cls.APP_LIVE_VIEW_OWNER:
                return node
        return None

    @classmethod
    def acceptAppLiveViewFrame(cls, frame):
        """Put a LiveViewFrame into the module-owned volume, with its provenance.

        The frame keeps SLIAFlow's upright geometry, as the camera's does. A
        frame whose message said it was simulated (the stand-in) keeps that,
        with the stand-in's own detail first.
        """
        node = cls.appLiveViewNode()
        if node is None:
            node = slicer.mrmlScene.AddNewNodeByClass(
                "vtkMRMLVectorVolumeNode",
                slicer.mrmlScene.GenerateUniqueName(cls.APP_LIVE_VIEW_NAME))
            node.SetAttribute(OWNER_ATTRIBUTE, cls.APP_LIVE_VIEW_OWNER)
            node.SetSaveWithScene(False)
            node.CreateDefaultDisplayNodes()
        slicer.util.updateVolumeFromArray(node, frame.pixels)
        cls._applyLiveVolumeGeometry(node)
        received = appLiveViewDetail(frame.host, frame.port, frame.receivedAt)
        if frame.simulated:
            origin = SIMULATED_ORIGIN
            detail = f"{frame.simulationDetail or 'simulated'}; {received}"
        else:
            origin, detail = RECEIVED_ORIGIN, received
        node.SetAttribute(DATA_ORIGIN_ATTRIBUTE, origin)
        node.SetAttribute(SIMULATION_DETAIL_ATTRIBUTE, detail)
        return node

    @classmethod
    def removeAppLiveViewNode(cls) -> None:
        node = cls.appLiveViewNode()
        if node is not None:
            cls._removeVolumeNode(node)

    @staticmethod
    def _applyLiveVolumeGeometry(liveNode) -> None:
        """Give an image volume upright, unmirrored directions.

        OpenCV row 0 is the top of the picture, and so is row 0 of a decoded UC1
        output image. An Axial slice draws +R to the screen left and +A to the
        screen top, so identity directions show the image rotated 180 degrees.
        RAS directions diag(-1, -1, 1) draw i left to right and j top to bottom,
        upright and unmirrored (SLIA-026). Set only when different, because this
        runs for every camera frame.
        """
        directions = SLIAFlowLogic.LIVE_VOLUME_DIRECTIONS
        current = vtk.vtkMatrix4x4()
        liveNode.GetIJKToRASDirectionMatrix(current)
        if all(
            current.GetElement(row, column) == directions[row][column]
            for row in range(3)
            for column in range(3)
        ):
            return
        liveNode.SetIJKToRASDirections(*(value for line in directions for value in line))

    @staticmethod
    def getOrCreateLiveVolume(parameterNode):
        try:
            liveNode = parameterNode.liveVolume
        except TypeError:
            parameterNode.parameterNode.SetNodeReferenceID("liveVolume", None)
            liveNode = None
        if liveNode is not None and liveNode.IsA("vtkMRMLVectorVolumeNode"):
            # A node created before SLIA-026 still has identity directions.
            SLIAFlowLogic._applyLiveVolumeGeometry(liveNode)
            return liveNode

        liveNode = slicer.mrmlScene.AddNewNodeByClass(
            "vtkMRMLVectorVolumeNode",
            slicer.mrmlScene.GenerateUniqueName(SLIAFlowLogic.LIVE_VOLUME_NAME),
        )
        liveNode.SetAttribute("SLIAFlow.Owner", "LaptopCamera")
        liveNode.SetSaveWithScene(False)
        SLIAFlowLogic._applyLiveVolumeGeometry(liveNode)
        liveNode.CreateDefaultDisplayNodes()
        parameterNode.liveVolume = liveNode
        return liveNode

    def getParameterNode(self) -> SLIAFlowParameterNode:
        return SLIAFlowParameterNode(super().getParameterNode())

    # ------------------------------------------------------------------
    # Run environment (SLIA-027)
    # ------------------------------------------------------------------

    def setRunEnvironment(self, repositoryRoot=None, processFactory=None) -> None:
        """Point runs at another repository tree and process type, or back.

        Any run in progress is cancelled first, and the calibrated cube and the
        chosen capture return to the new environment's default, so nothing from
        the previous environment carries over.
        """
        self.cancelRun()
        self._repositoryRootOverride = None if repositoryRoot is None else Path(repositoryRoot)
        self._processFactory = processFactory
        self._calibratedCubeHeaderOverride = None
        self.captureId = DEFAULT_CAPTURE_ID

    @property
    def repositoryRoot(self) -> Path:
        if self._repositoryRootOverride is not None:
            return self._repositoryRootOverride
        return findRepositoryRoot(Path(__file__))

    @property
    def capturesDirectory(self) -> Path:
        return self.repositoryRoot / self.CAPTURES_RELATIVE_PATH

    @property
    def inputDirectory(self) -> Path:
        return self.repositoryRoot / self.INPUT_RELATIVE_PATH

    def captures(self) -> tuple:
        """The recorded captures in `input/` now, in ID order (ADR-0006 decision 1)."""
        return findCaptures(self.inputDirectory)

    @property
    def captureId(self) -> str:
        """The recorded capture the next Capture reads, by ID (S-N-002-04 at first)."""
        return self._captureId

    @captureId.setter
    def captureId(self, captureId: str) -> None:
        changed = captureId != self._captureId
        self._captureId = captureId
        if changed and self.captureIdChanged is not None:
            self.captureIdChanged()

    @property
    def calibratedCubeHeader(self) -> Path:
        """The header of the cube the next Capture shows in HS Cube and runs UC1 and UC2 on.

        The chosen capture's (`captureId`, S-N-002-04 by default); assigning a
        header replaces it and assigning None restores the chosen capture's.
        """
        if self._calibratedCubeHeaderOverride is not None:
            return self._calibratedCubeHeaderOverride
        return captureHeader(self.inputDirectory, self.captureId)

    @calibratedCubeHeader.setter
    def calibratedCubeHeader(self, header) -> None:
        self._calibratedCubeHeaderOverride = None if header is None else Path(header)

    def loadConfiguredCalibratedCube(self) -> CalibratedCube:
        """Describe the configured calibrated cube, or say why it cannot be shown.

        Read at every Capture, so a cube repaired or replaced on disk is picked
        up by the next one without restarting Slicer. The reason names the file
        and the defect only, so it can be written on the panel; the full path
        is `calibratedCubeHeader`.
        """
        try:
            return loadCalibratedCube(self.calibratedCubeHeader)
        except OSError as error:
            raise CalibratedCubeError(
                _("{file} could not be read: {reason}").format(
                    file=self.calibratedCubeHeader.name, reason=error.strerror or error)
            ) from error

    def loadConfiguredUc1Input(self) -> Uc1Input:
        """Describe what UC1 runs on, or say which cube it is and why it cannot be used.

        The configured calibrated cube, checked as for the HS Cube panel and
        then against the band mapping UC1 is run with (ADR-0004 decisions 4
        and 6), with the paths UC1 is given short enough for it, and no larger
        than UC1 was measured to run on the build in use (SLIA-042). Nothing
        is written until the run starts.
        """
        header = self.calibratedCubeHeader
        try:
            uc1Input = describeUc1Input(self.loadConfiguredCalibratedCube(),
                                        self.uc1Build.inputDirectory)
            assertUc1PathsFit(uc1Input)
            assertUc1SizeFits(self.uc1Build, uc1Input.name, uc1Input.samples, uc1Input.lines)
            return uc1Input
        except (CalibratedCubeError, Uc1RunError) as error:
            raise CalibratedCubeError(
                _("The configured cube {header} cannot be used: {reason}").format(
                    header=header, reason=error)
            ) from error

    @property
    def uc1Build(self) -> Uc1Build:
        return Uc1Build.forRepository(self.repositoryRoot)

    @property
    def uc2Build(self) -> Uc2Build:
        return Uc2Build.forRepository(self.repositoryRoot)

    @staticmethod
    def newCaptureId() -> str:
        """One opaque ID per capture, in the form contract.newCaptureId makes."""
        return uuid.uuid4().hex

    # ------------------------------------------------------------------
    # Capture snapshot
    # ------------------------------------------------------------------

    def saveSnapshot(self, rgbKjiFrame, now=None, prefix=None) -> Path:
        """Save the frozen LiveView frame as a PNG, top row first.

        `prefix` names the source, the laptop camera's by default. The name
        carries the second the capture was taken. A second capture in
        the same second gets `-2`, then `-3`, so no snapshot is overwritten.
        The snapshot records the simulated acquisition; UC1 never reads it.
        """
        frame = np.asarray(rgbKjiFrame)
        if frame.ndim == 4 and frame.shape[0] == 1:
            frame = frame[0]
        if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError(_("A snapshot must be an HxWx3 uint8 RGB frame."))

        directory = self.capturesDirectory
        directory.mkdir(parents=True, exist_ok=True)
        stamp = (now or datetime.datetime.now()).strftime(self.SNAPSHOT_TIME_FORMAT)
        prefix = prefix or self.SNAPSHOT_PREFIX
        path = directory / f"{prefix}{stamp}.png"
        suffix = 2
        while path.exists():
            path = directory / f"{prefix}{stamp}-{suffix}.png"
            suffix += 1

        height, width = frame.shape[:2]
        # vtkPNGWriter writes image row y = 0 as the bottom of the picture, and
        # the frame's row 0 is its top, so the rows are reversed for VTK.
        pixels = np.ascontiguousarray(frame[::-1]).reshape(-1, 3)
        scalars = numpy_support.numpy_to_vtk(pixels, deep=True, array_type=vtk.VTK_UNSIGNED_CHAR)
        scalars.SetNumberOfComponents(3)
        image = vtk.vtkImageData()
        image.SetDimensions(width, height, 1)
        image.GetPointData().SetScalars(scalars)
        writer = vtk.vtkPNGWriter()
        writer.SetFileName(str(path))
        writer.SetInputData(image)
        writer.Write()
        if writer.GetErrorCode() != 0 or not path.is_file():
            raise OSError(_("The capture snapshot could not be written to {path}.").format(path=path))
        return path

    # ------------------------------------------------------------------
    # UC1 run
    # ------------------------------------------------------------------

    def startUc1Run(self, case, onFinished, onStage=None) -> Uc1Run:
        """Start UC1 on the configured cube (a Uc1Input). Raises Uc1RunError if refused.

        `onFinished` receives the Uc1RunResult after `currentRun` is cleared.
        """
        if self.currentRun is not None:
            raise RuntimeError(_("A UC1 run is already in progress."))

        def finished(result) -> None:
            self.currentRun = None
            onFinished(result)

        run = Uc1Run(
            self.uc1Build,
            case,
            finished,
            processFactory=self._processFactory,
            onStage=onStage,
        )
        self.currentRun = run
        try:
            run.start()
        except Exception:
            self.currentRun = None
            raise
        return run

    def startUc2Run(self, cube, onFinished) -> Uc2Run:
        """Start UC2 on the configured cube (a CalibratedCube). Raises Uc2RunError if refused.

        Independent of the UC1 run: its own build, lock and process.
        `onFinished` receives the Uc2RunResult after `currentUc2Run` is cleared.
        """
        if self.currentUc2Run is not None:
            raise RuntimeError(_("A UC2 run is already in progress."))

        def finished(result) -> None:
            self.currentUc2Run = None
            onFinished(result)

        run = Uc2Run(self.uc2Build, cube, finished, processFactory=self._processFactory)
        self.currentUc2Run = run
        try:
            run.start()
        except Exception:
            self.currentUc2Run = None
            raise
        return run

    def cancelRun(self) -> None:
        """Kill and wait for the owned UC1 and UC2 processes, and release their build locks."""
        run, self.currentRun = self.currentRun, None
        if run is not None:
            run.cancel()
        uc2Run, self.currentUc2Run = self.currentUc2Run, None
        if uc2Run is not None:
            uc2Run.cancel()

    # ------------------------------------------------------------------
    # Output nodes
    # ------------------------------------------------------------------

    @classmethod
    def outputNode(cls, fileName: str):
        """The module-owned volume holding one output image, or None."""
        for node in slicer.util.getNodesByClass("vtkMRMLVectorVolumeNode"):
            if (
                node.GetAttribute(OWNER_ATTRIBUTE) == cls.OUTPUT_OWNER
                and node.GetAttribute(OUTPUT_FILE_ATTRIBUTE) == fileName
            ):
                return node
        return None

    @classmethod
    def acceptOutputs(cls, case, captureId: str, outputs: dict, provenance=None) -> dict:
        """Put the five validated images of one run into the output nodes.

        All five are checked, then written into five new nodes. Only when all
        five are complete do they replace the previous result's nodes, so an
        error at any point leaves the previous result whole. Pixels are copied
        exactly as decoded; the volume is given LiveView's upright directions.
        `provenance` is the (origin, detail) of the cube the run read; by
        default the configured cube on disk, a simulated acquisition.
        """
        if not captureId:
            raise ValueError(_("An output set needs a capture ID."))
        if set(outputs) != set(OUTPUT_FILE_NAMES):
            raise ValueError(_("An output set needs exactly {expected}, got {actual}.").format(
                expected=", ".join(OUTPUT_FILE_NAMES), actual=", ".join(outputs)
            ))
        expectedShape = (case.lines, case.samples, cls.OUTPUT_COMPONENTS)
        images = {}
        for fileName in OUTPUT_FILE_NAMES:
            image = np.asarray(outputs[fileName])
            if image.dtype != np.uint8 or image.shape != expectedShape:
                raise ValueError(_("{file} is {shape} {dtype}, not {expected} uint8.").format(
                    file=fileName, shape=image.shape, dtype=image.dtype, expected=expectedShape
                ))
            images[fileName] = np.ascontiguousarray(image[np.newaxis, ...])

        origin, cubeDetail = provenance or (SIMULATED_ORIGIN, None)
        return cls._replaceOutputs(images, {
            DATA_ORIGIN_ATTRIBUTE: origin,
            RECORDED_CASE_ATTRIBUTE: case.name,
            SIMULATION_DETAIL_ATTRIBUTE: uc1ResultDetail(case.name, cubeDetail),
            CAPTURE_ID_ATTRIBUTE: captureId,
        })

    @classmethod
    def acceptReceivedUc1Result(cls, outcome, cubeNode) -> dict:
        """Put UC1's five images, received from the UC1 process, into the output nodes (SLIA-049).

        `outcome` is a whole, checked WorkerOutcome (SLIAFlowResults) and
        `cubeNode` the received cube it is about: the images must have its
        capture ID, its size and its provenance. The nodes keep the run and work
        IDs they came with, and name the cube as the cube node does. As with
        acceptOutputs, the previous result is replaced only once all five nodes
        are complete.
        """
        refusal = cls.receivedUc1ResultRefusal(outcome, cubeNode)
        if refusal is not None:
            raise ValueError(refusal)
        images = {image.outputFile: np.ascontiguousarray(np.asarray(image.pixels)[np.newaxis, ...])
                  for image in outcome.images}
        cubeDetail = cubeNode.GetAttribute(SIMULATION_DETAIL_ATTRIBUTE)
        return cls._replaceOutputs(images, {
            DATA_ORIGIN_ATTRIBUTE: cubeNode.GetAttribute(DATA_ORIGIN_ATTRIBUTE),
            RECORDED_CASE_ATTRIBUTE: RECEIVED_CUBE_NAME,
            SIMULATION_DETAIL_ATTRIBUTE: uc1ResultDetail(RECEIVED_CUBE_NAME, cubeDetail),
            CAPTURE_ID_ATTRIBUTE: outcome.captureId,
            RUN_ID_ATTRIBUTE: outcome.runId,
            WORK_ID_ATTRIBUTE: outcome.workId,
        })

    @classmethod
    def _receivedProvenanceRefusal(cls, outcome, cubeNode) -> str | None:
        """Why the images of `outcome` are not of the source of `cubeNode`, or None.

        UC1 and UC2 pass on the cube's origin, simulation detail and calibration
        detail unchanged (contract section 14), and each is compared on its own.
        Every image is checked, not only the first: one mislabelled image is
        enough to show simulated data as received, or the reverse.
        """
        provenance = tuple(cubeNode.GetAttribute(name) for name in (
            DATA_ORIGIN_ATTRIBUTE, cls.DECLARED_DETAIL_ATTRIBUTE,
            cls.CALIBRATION_DETAIL_ATTRIBUTE))
        for image in outcome.images:
            if image.provenance != provenance:
                return _("{file} of run {run} does not have the provenance of the cube on HS "
                         "Cube: it says {declared}, the cube {cube}.").format(
                    file=image.outputFile, run=outcome.runId,
                    declared=provenanceText(*image.provenance),
                    cube=provenanceText(*provenance))
        return None

    @classmethod
    def receivedUc1ResultRefusal(cls, outcome, cubeNode) -> str | None:
        """Why UC1's received result cannot be shown with `cubeNode`, or None (SLIA-049).

        Asked before the result replaces the one shown, so a result that does
        not fit never removes a good one.
        """
        if cubeNode is None or cubeNode.GetImageData() is None:
            return _("There is no cube on HS Cube for the UC1 result of capture {result}.").format(
                result=outcome.captureId)
        cubeCaptureId = cubeNode.GetAttribute(cls.DISTRIBUTOR_CAPTURE_ID_ATTRIBUTE)
        if outcome.captureId != cubeCaptureId:
            return _("The UC1 result is of capture {result}, not of the cube on HS Cube, "
                     "{cube}.").format(result=outcome.captureId, cube=cubeCaptureId)
        files = tuple(image.outputFile for image in outcome.images)
        if files != tuple(OUTPUT_FILE_NAMES):
            return _("UC1 sent {files}, not {expected} in that order.").format(
                files=", ".join(files) or _("no image"), expected=", ".join(OUTPUT_FILE_NAMES))
        refusal = cls._receivedProvenanceRefusal(outcome, cubeNode)
        if refusal is not None:
            return refusal
        samples, lines, _bands = cubeNode.GetImageData().GetDimensions()
        expectedShape = (lines, samples, cls.OUTPUT_COMPONENTS)
        for image in outcome.images:
            pixels = np.asarray(image.pixels)
            if pixels.dtype != np.uint8 or pixels.shape != expectedShape:
                return _("{file} of run {run} is {shape} {dtype}, not {expected} uint8: it does "
                         "not fit the cube on HS Cube.").format(
                    file=image.outputFile, run=outcome.runId, shape=pixels.shape,
                    dtype=pixels.dtype, expected=expectedShape)
        return None

    @classmethod
    def _replaceOutputs(cls, images: dict, attributes: dict) -> dict:
        """Five new output nodes with these attributes; the previous ones go once all are complete."""
        nodes = {}
        try:
            for fileName, values in images.items():
                # Not yet owned: outputNode() keeps finding the previous result.
                node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLVectorVolumeNode")
                nodes[fileName] = node
                node.SetSaveWithScene(False)
                slicer.util.updateVolumeFromArray(node, values)
                cls._applyLiveVolumeGeometry(node)
                node.SetAttribute(OUTPUT_FILE_ATTRIBUTE, fileName)
                for name, value in attributes.items():
                    node.SetAttribute(name, value)
                if node.GetDisplayNode() is None:
                    node.CreateDefaultDisplayNodes()
                displayNode = node.GetDisplayNode()
                if displayNode is not None:
                    displayNode.SetSaveWithScene(False)
        except Exception:
            for node in nodes.values():
                cls._removeVolumeNode(node)
            raise

        cls.removeOutputNodes()
        for fileName, node in nodes.items():
            # The previous nodes are gone, so the plain name is free again;
            # GenerateUniqueName would count up with every capture.
            node.SetName(cls.OUTPUT_VOLUME_NAME_FORMAT.format(fileName=fileName))
            node.SetAttribute(OWNER_ATTRIBUTE, cls.OUTPUT_OWNER)
        return nodes

    # ------------------------------------------------------------------
    # The recorded cube behind a capture
    # ------------------------------------------------------------------

    @classmethod
    def cubeNode(cls):
        """The module-owned volume holding the displayed cube, or None."""
        for node in slicer.util.getNodesByClass("vtkMRMLScalarVolumeNode"):
            if node.GetAttribute(OWNER_ATTRIBUTE) == cls.CUBE_OWNER:
                return node
        return None

    @classmethod
    def acceptCube(cls, cube: CalibratedCube, captureId: str):
        """Put the calibrated cube into the module-owned volume, values as stored.

        The volume's third axis is the band, so a slice view scrolls the cube
        band by band. The file is read straight into the volume's own float32
        buffer: no conversion, and no second copy of a cube that is about half a
        gigabyte. The cube is read from disk, so the acquisition is simulated
        and the node says so (ADR-0004 decision 7), with the wavelengths it
        was recorded at.
        """
        if not captureId:
            raise ValueError(_("A cube needs a capture ID."))
        started = time.perf_counter()
        node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLScalarVolumeNode")
        try:
            node.SetSaveWithScene(False)
            image = vtk.vtkImageData()
            image.SetDimensions(cube.samples, cube.lines, cube.bands)
            image.AllocateScalars(vtk.VTK_FLOAT, 1)
            node.SetAndObserveImageData(image)
            readCalibratedCube(cube, out=slicer.util.arrayFromVolume(node))
            slicer.util.arrayFromVolumeModified(node)
            cls._applyLiveVolumeGeometry(node)
            cls._setCubeProvenance(node, cube.name, captureId)
            node.SetAttribute(WAVELENGTHS_ATTRIBUTE,
                              ",".join(f"{value:g}" for value in cube.wavelengths))
            if node.GetDisplayNode() is None:
                node.CreateDefaultDisplayNodes()
            displayNode = node.GetDisplayNode()
            if displayNode is not None:
                displayNode.SetSaveWithScene(False)
                # Band brightness varies over the spectrum; one window and level
                # for the whole cube keeps the bands comparable as they scroll.
                displayNode.AutoWindowLevelOn()
        except Exception:
            cls._removeVolumeNode(node)
            raise

        cls.removeCubeNode()
        # The previous node is gone, so the plain name is free again.
        node.SetName(cube.dataPath.name)
        node.SetAttribute(OWNER_ATTRIBUTE, cls.CUBE_OWNER)
        logging.info("SLIAFlow: cube %s (%d x %d x %d float32) read in %.2f s from %s",
                     cube.name, cube.samples, cube.lines, cube.bands,
                     time.perf_counter() - started, cube.dataPath)
        return node

    @staticmethod
    def _setCubeProvenance(node, cubeName: str, captureId: str) -> None:
        node.SetAttribute(DATA_ORIGIN_ATTRIBUTE, SIMULATED_ORIGIN)
        node.SetAttribute(RECORDED_CASE_ATTRIBUTE, cubeName)
        node.SetAttribute(SIMULATION_DETAIL_ATTRIBUTE, calibratedCubeDetail(cubeName))
        node.SetAttribute(CAPTURE_ID_ATTRIBUTE, captureId)

    @classmethod
    def removeCubeNode(cls) -> None:
        """Remove the cube and everything derived from it: preview and spectrum."""
        cls.removeColourPreviewNode()
        cls.removeSpectrumNodes()
        node = cls.cubeNode()
        if node is not None:
            cls._removeVolumeNode(node)

    @staticmethod
    def cubeWavelengths(node) -> tuple:
        """The wavelengths in nm a cube volume was recorded at, one per band."""
        text = node.GetAttribute(WAVELENGTHS_ATTRIBUTE) if node is not None else None
        if not text:
            return ()
        return tuple(float(value) for value in text.split(","))

    @staticmethod
    def cubeBandAt(node, ras) -> int | None:
        """The band a slice through RAS point `ras` shows, or None outside the cube."""
        if node is None or node.GetImageData() is None:
            return None
        rasToIjk = vtk.vtkMatrix4x4()
        node.GetRASToIJKMatrix(rasToIjk)
        band = int(round(rasToIjk.MultiplyPoint((*ras, 1.0))[2]))
        bands = node.GetImageData().GetDimensions()[2]
        return band if 0 <= band < bands else None

    # ------------------------------------------------------------------
    # The colour preview of the calibrated cube
    # ------------------------------------------------------------------

    @classmethod
    def colourPreviewNode(cls):
        """The module-owned colour preview of the cube, or None."""
        for node in slicer.util.getNodesByClass("vtkMRMLVectorVolumeNode"):
            if node.GetAttribute(OWNER_ATTRIBUTE) == cls.PREVIEW_OWNER:
                return node
        return None

    @classmethod
    def previewWavelengths(cls, previewNode) -> tuple:
        """The wavelengths in nm of the preview's R, G and B bands."""
        text = previewNode.GetAttribute(cls.PREVIEW_WAVELENGTHS_ATTRIBUTE) if previewNode else None
        return tuple(float(value) for value in text.split(",")) if text else ()

    @classmethod
    def acceptColourPreview(cls, cubeNode):
        """Build the cube's colour preview: three bands as R, G and B.

        Each channel is the band nearest its target wavelength. All three share
        one fixed display scale, reflectance 0 to PREVIEW_FULL_SCALE_REFLECTANCE,
        rounded half up to 0-255, so the colours compare across channels and
        across captures. It is a band composite, not a photograph, and it
        changes no stored value: the cube volume is only read.
        """
        wavelengths = cls.cubeWavelengths(cubeNode)
        if not wavelengths:
            raise ValueError(_("The cube carries no wavelengths to choose preview bands from."))
        bands = [nearestBand(wavelengths, target) for target in cls.PREVIEW_WAVELENGTHS_NM]
        cube = slicer.util.arrayFromVolume(cubeNode)
        fullScale = cls.previewFullScale(cube)
        channels = [
            np.floor(np.clip(cube[band].astype(np.float64), 0.0, fullScale)
                     * (255.0 / fullScale) + 0.5).astype(np.uint8)
            for band in bands
        ]
        rgb = np.stack(channels, axis=-1)[np.newaxis, ...]

        node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLVectorVolumeNode")
        try:
            node.SetSaveWithScene(False)
            slicer.util.updateVolumeFromArray(node, rgb)
            cls._applyLiveVolumeGeometry(node)
            for attribute in (DATA_ORIGIN_ATTRIBUTE, RECORDED_CASE_ATTRIBUTE,
                              SIMULATION_DETAIL_ATTRIBUTE, CAPTURE_ID_ATTRIBUTE):
                node.SetAttribute(attribute, cubeNode.GetAttribute(attribute))
            node.SetAttribute(cls.PREVIEW_WAVELENGTHS_ATTRIBUTE,
                              ",".join(f"{wavelengths[band]:g}" for band in bands))
            if node.GetDisplayNode() is None:
                node.CreateDefaultDisplayNodes()
            displayNode = node.GetDisplayNode()
            if displayNode is not None:
                displayNode.SetSaveWithScene(False)
        except Exception:
            cls._removeVolumeNode(node)
            raise

        cls.removeColourPreviewNode()
        node.SetName(cls.PREVIEW_VOLUME_NAME_FORMAT.format(cube=cubeNode.GetName()))
        node.SetAttribute(OWNER_ATTRIBUTE, cls.PREVIEW_OWNER)
        return node

    @classmethod
    def previewFullScale(cls, cube) -> float:
        """Full brightness: reflectance 1.0, or the brightest count of a raw cube (SLIA-036)."""
        if np.issubdtype(cube.dtype, np.floating):
            return cls.PREVIEW_FULL_SCALE_REFLECTANCE
        return float(max(int(cube.max()), 1))

    @classmethod
    def removeColourPreviewNode(cls) -> None:
        node = cls.colourPreviewNode()
        if node is not None:
            cls._removeVolumeNode(node)

    # ------------------------------------------------------------------
    # One pixel's spectrum
    # ------------------------------------------------------------------

    @classmethod
    def pixelSpectrum(cls, cubeNode, column: int, row: int):
        """Return (wavelengths in nm, stored values) of one pixel of the cube.

        The values are copied out of the volume exactly as stored. A pixel
        outside the cube raises IndexError rather than wrapping around.
        """
        cube = slicer.util.arrayFromVolume(cubeNode)
        _bands, lines, samples = cube.shape
        if not (0 <= column < samples and 0 <= row < lines):
            raise IndexError(f"Pixel ({column}, {row}) is outside a {samples} x {lines} cube.")
        wavelengths = np.array(cls.cubeWavelengths(cubeNode), dtype=np.float64)
        if wavelengths.size != cube.shape[0]:
            raise ValueError("The cube carries no wavelength for each band.")
        return wavelengths, np.array(cube[:, row, column], copy=True)

    @classmethod
    def _ownedNode(cls, className: str, owner: str):
        for node in slicer.util.getNodesByClass(className):
            if node.GetAttribute(OWNER_ATTRIBUTE) == owner:
                return node
        node = slicer.mrmlScene.AddNewNodeByClass(className)
        node.SetSaveWithScene(False)
        node.SetAttribute(OWNER_ATTRIBUTE, owner)
        return node

    @classmethod
    def showPixelSpectrum(cls, cubeNode, column: int, row: int):
        """Put one pixel's stored values into the module-owned plot, and return its chart."""
        wavelengths, values = cls.pixelSpectrum(cubeNode, column, row)
        table = vtk.vtkTable()
        wavelengthColumn = numpy_support.numpy_to_vtk(wavelengths, deep=True)
        wavelengthColumn.SetName(cls.SPECTRUM_WAVELENGTH_COLUMN)
        valueColumn = numpy_support.numpy_to_vtk(values.astype(np.float32), deep=True)
        valueTitle = (cls.SPECTRUM_VALUE_COLUMN if np.issubdtype(values.dtype, np.floating)
                      else cls.SPECTRUM_RAW_VALUE_COLUMN)
        valueColumn.SetName(valueTitle)
        table.AddColumn(wavelengthColumn)
        table.AddColumn(valueColumn)

        tableNode = cls._ownedNode("vtkMRMLTableNode", cls.SPECTRUM_OWNER)
        tableNode.SetAndObserveTable(table)
        for attribute in (DATA_ORIGIN_ATTRIBUTE, RECORDED_CASE_ATTRIBUTE,
                          SIMULATION_DETAIL_ATTRIBUTE, CAPTURE_ID_ATTRIBUTE):
            tableNode.SetAttribute(attribute, cubeNode.GetAttribute(attribute))
        title = cls.SPECTRUM_TITLE_FORMAT.format(
            cube=cubeNode.GetAttribute(RECORDED_CASE_ATTRIBUTE), column=column, row=row)
        tableNode.SetName(title)

        seriesNode = cls._ownedNode("vtkMRMLPlotSeriesNode", cls.SPECTRUM_OWNER)
        seriesNode.SetName(title)
        seriesNode.SetAndObserveTableNodeID(tableNode.GetID())
        seriesNode.SetXColumnName(cls.SPECTRUM_WAVELENGTH_COLUMN)
        seriesNode.SetYColumnName(valueTitle)
        seriesNode.SetPlotType(slicer.vtkMRMLPlotSeriesNode.PlotTypeScatter)
        seriesNode.SetMarkerStyle(slicer.vtkMRMLPlotSeriesNode.MarkerStyleNone)

        chartNode = cls._ownedNode("vtkMRMLPlotChartNode", cls.SPECTRUM_OWNER)
        chartNode.SetName(title)
        if chartNode.GetPlotSeriesNodeID() != seriesNode.GetID():
            chartNode.RemoveAllPlotSeriesNodeIDs()
            chartNode.AddAndObservePlotSeriesNodeID(seriesNode.GetID())
        chartNode.SetTitle(title)
        chartNode.SetXAxisTitle(cls.SPECTRUM_WAVELENGTH_COLUMN)
        chartNode.SetYAxisTitle(valueTitle)
        chartNode.SetLegendVisibility(False)
        return chartNode

    @classmethod
    def spectrumPlotViewNode(cls):
        """The module-owned plot view the module panel's plot widget shows."""
        return cls._ownedNode("vtkMRMLPlotViewNode", cls.SPECTRUM_OWNER)

    @classmethod
    def removeSpectrumNodes(cls) -> None:
        """Remove the spectrum's chart, series and table; the plot view stays."""
        for className in ("vtkMRMLPlotChartNode", "vtkMRMLPlotSeriesNode", "vtkMRMLTableNode"):
            for node in list(slicer.util.getNodesByClass(className)):
                if node.GetAttribute(OWNER_ATTRIBUTE) == cls.SPECTRUM_OWNER:
                    slicer.mrmlScene.RemoveNode(node)

    # ------------------------------------------------------------------
    # The cube received from the app (SLIA-036)
    # ------------------------------------------------------------------

    @staticmethod
    def allocateReceivedCube(bands: int, lines: int, samples: int, dtype):
        """The image a received cube is assembled in, and a numpy view of it.

        Called on the reader's thread. A vtkImageData is a plain data object
        until a node observes it, which happens only on the main thread once
        the cube is complete, so the cube is never copied.
        """
        image = vtk.vtkImageData()
        image.SetDimensions(samples, lines, bands)
        scalarType = vtk.VTK_FLOAT if np.dtype(dtype).kind == "f" else vtk.VTK_UNSIGNED_SHORT
        image.AllocateScalars(scalarType, 1)
        values = numpy_support.vtk_to_numpy(image.GetPointData().GetScalars())
        return image, values.reshape(bands, lines, samples)

    @classmethod
    def receivedCubeNode(cls):
        """The module-owned volume holding the last complete received cube, or None."""
        for node in slicer.util.getNodesByClass("vtkMRMLScalarVolumeNode"):
            if node.GetAttribute(OWNER_ATTRIBUTE) == cls.RECEIVED_CUBE_OWNER:
                return node
        return None

    @classmethod
    def holdsReceivedCube(cls, cube) -> bool:
        """Whether the received cube is already the distributor's capture `cube` carries.

        The distributor sends its newest cube, under its capture ID, to a
        client that connects again (contract section 10). That ID is kept in
        `DISTRIBUTOR_CAPTURE_ID_ATTRIBUTE`, which a Capture leaves unchanged.
        A cube from the app itself has no such ID and is always new.
        """
        if not cube.captureId:
            return False
        node = cls.receivedCubeNode()
        return (node is not None
                and node.GetAttribute(cls.DISTRIBUTOR_CAPTURE_ID_ATTRIBUTE) == cube.captureId)

    @classmethod
    def acceptReceivedCube(cls, cube):
        """Put a complete received cube (an AssembledCube) into the module-owned volume.

        The cube keeps its received type, uint16 or float32, and SLIAFlow's own
        geometry: the app's spacing 1 and centred origin say nothing physical.
        A 109-band cube is given the LCTF grid, marked as assumed; any other
        band count has no wavelengths. A cube whose messages said it was
        simulated (the stand-in) keeps that, with the stand-in's own detail.
        A cube from the distributor keeps the distributor's capture ID, also in
        `DISTRIBUTOR_CAPTURE_ID_ATTRIBUTE`, which a Capture leaves unchanged.
        The previous received cube is replaced, and freed, once this one is in.
        """
        node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLScalarVolumeNode")
        try:
            node.SetSaveWithScene(False)
            if isinstance(cube.owner, vtk.vtkImageData):
                node.SetAndObserveImageData(cube.owner)
            else:
                slicer.util.updateVolumeFromArray(node, np.ascontiguousarray(cube.values))
            cls._applyLiveVolumeGeometry(node)
            raw = not np.issubdtype(cube.dtype, np.floating)
            pixelType = cls.RAW_PIXEL_TYPE if raw else cls.CALIBRATED_PIXEL_TYPE
            received = receivedCubeDetail(cube.host, cube.port, cube.receivedAt, pixelType)
            if cube.simulated:
                origin = SIMULATED_ORIGIN
                detail = f"{cube.simulationDetail or 'simulated'}; {received}"
            else:
                origin, detail = RECEIVED_ORIGIN, received
            if cube.calibrationDetail:
                # What the distributor did to it (SLIA-051), in its own words.
                detail = f"{detail}; {cube.calibrationDetail}"
            node.SetAttribute(DATA_ORIGIN_ATTRIBUTE, origin)
            node.SetAttribute(RECORDED_CASE_ATTRIBUTE, RECEIVED_CUBE_NAME)
            node.SetAttribute(SIMULATION_DETAIL_ATTRIBUTE, detail)
            if cube.simulationDetail:
                node.SetAttribute(cls.DECLARED_DETAIL_ATTRIBUTE, cube.simulationDetail)
            if cube.calibrationDetail:
                node.SetAttribute(cls.CALIBRATION_DETAIL_ATTRIBUTE, cube.calibrationDetail)
            # The distributor's capture ID names the cube (SLIA-047, contract
            # section 4). From the app directly, the cube is its own reception.
            # A Capture then gives the cube its run's ID; the distributor's
            # stays in its own attribute.
            node.SetAttribute(CAPTURE_ID_ATTRIBUTE,
                              cube.captureId or cls.newCaptureId())
            if cube.captureId:
                node.SetAttribute(cls.DISTRIBUTOR_CAPTURE_ID_ATTRIBUTE, cube.captureId)
            if cube.bands == len(LCTF_WAVELENGTHS_NM):
                node.SetAttribute(WAVELENGTHS_ATTRIBUTE,
                                  ",".join(f"{value:g}" for value in LCTF_WAVELENGTHS_NM))
                node.SetAttribute(WAVELENGTHS_ASSUMED_ATTRIBUTE, cls.ASSUMED_WAVELENGTHS_TEXT)
            if node.GetDisplayNode() is None:
                node.CreateDefaultDisplayNodes()
            displayNode = node.GetDisplayNode()
            if displayNode is not None:
                displayNode.SetSaveWithScene(False)
                displayNode.AutoWindowLevelOn()
        except Exception:
            cls._removeVolumeNode(node)
            raise
        cls.removeReceivedCubeNode()
        node.SetName(RECEIVED_CUBE_NAME)
        node.SetAttribute(OWNER_ATTRIBUTE, cls.RECEIVED_CUBE_OWNER)
        logging.info("SLIAFlow: received cube %d x %d x %d %s from %s:%s",
                     cube.samples, cube.lines, cube.bands, cube.dtype.name, cube.host, cube.port)
        return node

    @classmethod
    def removeReceivedCubeNode(cls) -> None:
        """Remove the received cube, and the preview and spectrum made from it."""
        node = cls.receivedCubeNode()
        if node is None:
            return
        captureId = node.GetAttribute(CAPTURE_ID_ATTRIBUTE)
        preview = cls.colourPreviewNode()
        if preview is not None and preview.GetAttribute(CAPTURE_ID_ATTRIBUTE) == captureId:
            cls.removeColourPreviewNode()
        for className in ("vtkMRMLTableNode",):
            for table in list(slicer.util.getNodesByClass(className)):
                if (table.GetAttribute(OWNER_ATTRIBUTE) == cls.SPECTRUM_OWNER
                        and table.GetAttribute(CAPTURE_ID_ATTRIBUTE) == captureId):
                    cls.removeSpectrumNodes()
        cls._removeVolumeNode(node)

    @property
    def receivedRunFolder(self) -> Path:
        """Where Capture writes a received cube for UC1 and UC2."""
        return self.repositoryRoot / self.RECEIVED_RUN_RELATIVE_PATH / RECEIVED_CUBE_NAME

    def writeReceivedCubeForRun(self, node) -> CalibratedCube:
        """Write a received float32 cube where UC1 and UC2 read it, or say why it cannot be.

        Owner decision 3 of SLIA-036: one ENVI float32 cube under the names UC2
        reads, in a gitignored workspace folder that the next one overwrites
        (`SLIAFlowWorkCube`, shared with the UC2 process since SLIA-048).
        """
        values = slicer.util.arrayFromVolume(node)
        if not np.issubdtype(values.dtype, np.floating):
            raise CalibratedCubeError(self.RECEIVED_RAW_REFUSAL)
        wavelengths = self.cubeWavelengths(node)
        if len(wavelengths) != values.shape[0]:
            raise CalibratedCubeError(self.RECEIVED_NO_WAVELENGTHS_REFUSAL.format(
                bands=values.shape[0]))
        return writeWorkCube(
            self.receivedRunFolder, values, wavelengths,
            f"{RECEIVED_CUBE_NAME}, a cube received from the app and written by SLIAFlow for "
            f"UC1 and UC2. Wavelengths {self.ASSUMED_WAVELENGTHS_TEXT}")

    def assertReceivedCubeFitsUc1(self, node) -> None:
        """Refuse a received cube larger than UC1 was measured to run, before Capture freezes.

        SLIA-042. Read from the volume's dimensions, without copying the cube.
        Raises Uc1RunError, saying why.
        """
        samples, lines, _bands = node.GetImageData().GetDimensions()
        assertUc1SizeFits(self.uc1Build, RECEIVED_CUBE_NAME, samples, lines)

    def removeReceivedRunCube(self) -> None:
        """Delete the received cube written for a run, if there is one."""
        removeWorkCube(self.receivedRunFolder)

    def uc1InputFor(self, cube: CalibratedCube) -> Uc1Input:
        """What UC1 runs on for a given calibrated cube, checked against the band mapping."""
        return describeUc1Input(cube, self.uc1Build.inputDirectory)

    # ------------------------------------------------------------------
    # The UC2 blood-vessel map (SLIA-021)
    # ------------------------------------------------------------------

    @classmethod
    def vascularMapNode(cls):
        """The module-owned volume holding the displayed UC2 map, or None."""
        for node in slicer.util.getNodesByClass("vtkMRMLVectorVolumeNode"):
            if node.GetAttribute(OWNER_ATTRIBUTE) == cls.VASCULAR_OWNER:
                return node
        return None

    @classmethod
    def acceptVascularMap(cls, cube, captureId: str, image, provenance=None):
        """Put one validated UC2 map into the module-owned volume, pixels as UC2 wrote them.

        `cube` is the CalibratedCube UC2 ran on. The map is a display
        enhancement, normalised per channel within this one image, so it is
        never compared with another capture's. Its node names the component,
        the cube and the fixed parameters, and that the acquisition is
        simulated (ADR-0004 decision 7). The previous map is replaced only
        once the new node is complete. `provenance` is as for acceptOutputs.
        """
        if not captureId:
            raise ValueError(_("A blood-vessel map needs a capture ID."))
        origin, cubeDetail = provenance or (SIMULATED_ORIGIN, None)
        image = cls._checkedVascularMap(image, cube.lines, cube.samples)
        fileName = Uc2Build.outputFileName(cube)
        return cls._replaceVascularMap(image, fileName, {
            OUTPUT_FILE_ATTRIBUTE: fileName,
            DATA_ORIGIN_ATTRIBUTE: origin,
            RECORDED_CASE_ATTRIBUTE: cube.name,
            SIMULATION_DETAIL_ATTRIBUTE: uc2ResultDetail(cube.name, cubeDetail),
            UC2_PARAMETERS_ATTRIBUTE: uc2ParametersText(),
            CAPTURE_ID_ATTRIBUTE: captureId,
        })

    @classmethod
    def acceptReceivedVascularMap(cls, outcome, cubeNode):
        """Put UC2's map, received from the UC2 process, into the module-owned volume (SLIA-048).

        `outcome` is a whole, checked WorkerOutcome (SLIAFlowResults) and
        `cubeNode` the received cube it is about: the map must have its capture
        ID, its size and its provenance. The node keeps the run and work IDs it
        came with, and names the cube as the cube node does.
        """
        refusal = cls.receivedVascularMapRefusal(outcome, cubeNode)
        if refusal is not None:
            raise ValueError(refusal)
        (result,) = outcome.images
        samples, lines, _bands = cubeNode.GetImageData().GetDimensions()
        image = cls._checkedVascularMap(result.pixels, lines, samples)
        cubeDetail = cubeNode.GetAttribute(SIMULATION_DETAIL_ATTRIBUTE)
        return cls._replaceVascularMap(image, result.outputFile, {
            OUTPUT_FILE_ATTRIBUTE: result.outputFile,
            DATA_ORIGIN_ATTRIBUTE: cubeNode.GetAttribute(DATA_ORIGIN_ATTRIBUTE),
            RECORDED_CASE_ATTRIBUTE: RECEIVED_CUBE_NAME,
            SIMULATION_DETAIL_ATTRIBUTE: uc2ResultDetail(RECEIVED_CUBE_NAME, cubeDetail),
            UC2_PARAMETERS_ATTRIBUTE: uc2ParametersText(),
            CAPTURE_ID_ATTRIBUTE: outcome.captureId,
            RUN_ID_ATTRIBUTE: outcome.runId,
            WORK_ID_ATTRIBUTE: outcome.workId,
        })

    @classmethod
    def receivedVascularMapRefusal(cls, outcome, cubeNode) -> str | None:
        """Why UC2's received map cannot be shown with `cubeNode`, or None (SLIA-048).

        Asked before the map replaces the one shown, so a map that does not fit
        never removes a good one.
        """
        if cubeNode is None or cubeNode.GetImageData() is None:
            return _("There is no cube on HS Cube for the map of capture {map}.").format(
                map=outcome.captureId)
        cubeCaptureId = cubeNode.GetAttribute(cls.DISTRIBUTOR_CAPTURE_ID_ATTRIBUTE)
        if outcome.captureId != cubeCaptureId:
            return _("The map is of capture {map}, not of the cube on HS Cube, {cube}.").format(
                map=outcome.captureId, cube=cubeCaptureId)
        if len(outcome.images) != 1:
            return _("UC2 sent {count} images, not its one map.").format(
                count=len(outcome.images))
        refusal = cls._receivedProvenanceRefusal(outcome, cubeNode)
        if refusal is not None:
            return refusal
        samples, lines, _bands = cubeNode.GetImageData().GetDimensions()
        try:
            cls._checkedVascularMap(outcome.images[0].pixels, lines, samples)
        except ValueError as error:
            return _("The map of run {run} does not fit the cube on HS Cube: {error}").format(
                run=outcome.runId, error=error)
        return None

    @classmethod
    def _checkedVascularMap(cls, image, lines: int, samples: int):
        image = np.asarray(image)
        expectedShape = (lines, samples, cls.OUTPUT_COMPONENTS)
        if image.dtype != np.uint8 or image.shape != expectedShape:
            raise ValueError(_("The blood-vessel map is {shape} {dtype}, not {expected} uint8.").format(
                shape=image.shape, dtype=image.dtype, expected=expectedShape))
        return image

    @classmethod
    def _replaceVascularMap(cls, image, fileName: str, attributes: dict):
        """A new map volume with these attributes; the previous one goes once it is complete."""
        node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLVectorVolumeNode")
        try:
            node.SetSaveWithScene(False)
            slicer.util.updateVolumeFromArray(node, np.ascontiguousarray(image[np.newaxis, ...]))
            cls._applyLiveVolumeGeometry(node)
            for name, value in attributes.items():
                node.SetAttribute(name, value)
            if node.GetDisplayNode() is None:
                node.CreateDefaultDisplayNodes()
            displayNode = node.GetDisplayNode()
            if displayNode is not None:
                displayNode.SetSaveWithScene(False)
        except Exception:
            cls._removeVolumeNode(node)
            raise

        cls.removeVascularMapNode()
        # The previous node is gone, so the plain name is free again.
        node.SetName(fileName)
        node.SetAttribute(OWNER_ATTRIBUTE, cls.VASCULAR_OWNER)
        return node

    @classmethod
    def removeVascularMapNode(cls) -> None:
        node = cls.vascularMapNode()
        if node is not None:
            cls._removeVolumeNode(node)

    @classmethod
    def removeOutputNodes(cls) -> None:
        for fileName in OUTPUT_FILE_NAMES:
            node = cls.outputNode(fileName)
            if node is not None:
                cls._removeVolumeNode(node)

    @staticmethod
    def _removeVolumeNode(node) -> None:
        displayNodes = [node.GetNthDisplayNode(index) for index in range(node.GetNumberOfDisplayNodes())]
        for displayNode in displayNodes:
            if displayNode is not None:
                slicer.mrmlScene.RemoveNode(displayNode)
        slicer.mrmlScene.RemoveNode(node)
