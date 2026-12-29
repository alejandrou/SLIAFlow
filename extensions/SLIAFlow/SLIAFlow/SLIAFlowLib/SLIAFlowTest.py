import contextlib
import datetime
import importlib
import io
import os
import subprocess
import threading
import time
import types
import unittest
from pathlib import Path

import numpy as np
import slicer
import vtk
from slicer.ScriptedLoadableModule import ScriptedLoadableModuleTest

from .SLIAFlowLogic import SLIAFlowLogic

# The package re-exports the parameter-node class under the same name as its
# module, so `from . import SLIAFlowParameterNode` would bind the class.
parameterModule = importlib.import_module(".SLIAFlowParameterNode", __package__)


# The command-line runner, scripts/development/run-slicer-tests.ps1, calls
# runCommandLineTests from its --python-code. The fragments exist only in that
# code, so Reload and Test and a normal session can never see a selection.


def selectTestNames(testNames, fragments) -> list:
    """Return the names that contain any fragment, in the order given.

    Raises ValueError naming every fragment that matches no name, so a typo
    fails the run instead of giving a green run of fewer tests.
    """
    if not fragments or any(not fragment for fragment in fragments):
        raise ValueError(f"The test selection has an empty fragment: {list(fragments)!r}.")
    unmatched = [
        fragment for fragment in fragments if not any(fragment in name for name in testNames)
    ]
    if unmatched:
        raise ValueError(
            "These test-name fragments match no test: "
            + ", ".join(repr(fragment) for fragment in unmatched)
            + "."
        )
    return [name for name in testNames if any(fragment in name for fragment in fragments)]


def commandLineSuite(module, testCaseClass, fragments):
    """Return the suite to run and, for a partial run, the line that says so.

    Without fragments this loads the module as slicer.testing.runUnitTest does,
    so a full run counts exactly what it counted before.
    """
    loader = unittest.TestLoader()
    if not fragments:
        return loader.loadTestsFromModule(module), None
    allNames = loader.getTestCaseNames(testCaseClass)
    names = selectTestNames(allNames, fragments)
    partialRun = (
        f"Partial run: {len(names)} of {len(allNames)} {testCaseClass.__name__} tests "
        f"matching {', '.join(fragments)}"
    )
    return unittest.TestSuite(testCaseClass(name) for name in names), partialRun


class LiveTextTestResult(unittest.TextTestResult):
    """Name each test on a complete line before its body runs.

    unittest finishes its own line for a test only after the test, and the
    runner reads Slicer's output line by line, so a hung test would otherwise
    stay unnamed.
    """

    def startTest(self, test) -> None:
        self.stream.writeln(f"Started: {test.id()}")
        self.stream.flush()
        super().startTest(test)


def runCommandLineTests(module, testCaseClass, fragments) -> bool:
    """Run the module's tests, or the selected ones, and return whether all passed."""
    suite, partialRun = commandLineSuite(module, testCaseClass, fragments)
    if partialRun:
        print(partialRun, flush=True)
    result = unittest.TextTestRunner(verbosity=2, resultclass=LiveTextTestResult).run(suite)
    if partialRun:
        print(partialRun, flush=True)
    return result.wasSuccessful()


class VenvProcess:
    """A process of the repository .venv Python that a test started, and its output so far."""

    def __init__(self, process, description: str) -> None:
        self.process = process
        self.description = description
        self.lines = []
        self.ready = False
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.append(line)

    def printed(self, wholeLine: str) -> bool:
        return any(line.rstrip("\r\n") == wholeLine for line in list(self.lines))

    def report(self) -> str:
        """Whether the process still runs or how it ended, then its whole output."""
        exitCode = self.process.poll()
        if exitCode is None:
            state = "is still running"
        else:
            # The last lines may still be on their way to the reader.
            self._reader.join(timeout=5)
            state = f"has ended with exit code {exitCode}"
        output = "".join(self.lines) or "(no output)\n"
        return f"{self.description} {state}. Its output:\n{output}"

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
        self.process.wait(timeout=10)
        self._reader.join(timeout=5)


class SLIAFlowTest(ScriptedLoadableModuleTest):
    """Focused regression tests for the SLIAFlow presentation boundary."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.moduleTestNames = unittest.TestLoader().getTestCaseNames(type(self))

    def runTest(self, **kwargs) -> None:
        """Run every test through unittest, as the command-line runner does.

        Slicer's Reload and Test calls this on a single instance. The inherited
        loop called each test method directly, so the first ``skipTest`` left
        it as an exception and every later test silently did not run.
        """
        suite = unittest.TestSuite(type(self)(name) for name in self.moduleTestNames)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        if not result.wasSuccessful():
            raise AssertionError(
                f"{len(result.failures)} failed and {len(result.errors)} raised an "
                f"error out of {result.testsRun} tests; see the test output above."
            )

    WIDGET_STATE_FIELDS = (
        "_previousLayout",
        "_layoutBeforeSceneClose",
        "_presentationActive",
        "_cameraSupportAvailable",
        "_cameraRestartRequired",
    )
    EVENT_LOOP_TIMEOUT_SEC = 2.0

    def setUp(self) -> None:
        slicer.mrmlScene.Clear()
        self._widgetStateBackup = None
        widget = self._moduleWidgetOrNone()
        if widget is None:
            return
        backup = {name: getattr(widget, name) for name in self.WIDGET_STATE_FIELDS}
        backup["status"] = widget.ui.statusLabel.text
        self._widgetStateBackup = backup

    def tearDown(self) -> None:
        super().tearDown()
        backup = getattr(self, "_widgetStateBackup", None)
        widget = self._moduleWidgetOrNone()
        if backup is None or widget is None:
            return
        for name in self.WIDGET_STATE_FIELDS:
            setattr(widget, name, backup[name])
        widget._configureResultControls()
        widget._updateResultStatus()
        widget._setStatus(backup["status"])

    @staticmethod
    def _moduleRepresentationAndWidget():
        module = slicer.app.moduleManager().module("SLIAFlow")
        representation = module.widgetRepresentation()
        return representation, representation.self()

    @classmethod
    def _moduleWidgetOrNone(cls):
        try:
            widget = cls._moduleRepresentationAndWidget()[1]
        except (AttributeError, RuntimeError):
            return None
        return widget if getattr(widget, "ui", None) is not None else None

    def test_moduleMetadataAndUi(self) -> None:
        module = slicer.app.moduleManager().module("SLIAFlow")
        self.assertIsNotNone(module)
        self.assertEqual(module.title, "SLIAFlow")
        self.assertIn("STRATUM", module.categories)
        self.assertIn("non-clinical", module.helpText.lower())

        widget = module.widgetRepresentation()
        warning = slicer.util.findChild(widget, "prototypeWarningLabel")
        self.assertIsNotNone(warning)
        self.assertIn("not clinically validated", warning.text.lower())

    def test_presentationParametersAndControls(self) -> None:
        representation, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        parameters = widget._parameterNode
        self.assertIsNotNone(parameters)
        self.assertEqual(parameters.cameraIndex, 0)
        # SLIA-027: after a run the Tumour Delineation panel shows imageRGB.bmp,
        # the majority-voting map. The module's parameter node outlives setUp's
        # scene clear and carries whatever an earlier test wrote, so the
        # declared default is read from a freshly wrapped node.
        freshParameters = parameterModule.SLIAFlowParameterNode(
            slicer.mrmlScene.AddNewNodeByClass("vtkMRMLScriptedModuleNode")
        )
        self.assertEqual(freshParameters.resultOutput, "imageRGB.bmp")

        cameraIndex = slicer.util.findChild(representation, "cameraIndexSpinBox")
        startButton = slicer.util.findChild(representation, "startButton")
        stopButton = slicer.util.findChild(representation, "stopButton")
        captureButton = slicer.util.findChild(representation, "captureButton")
        installButton = slicer.util.findChild(
            representation, "installCameraSupportButton"
        )
        resultOutput = slicer.util.findChild(representation, "resultOutputSelector")
        status = slicer.util.findChild(representation, "statusLabel")

        for control in (cameraIndex, startButton, stopButton, captureButton,
                        installButton, resultOutput, status):
            self.assertIsNotNone(control)

        self.assertEqual(resultOutput.isEnabled(), widget._presentationActive)
        self.assertEqual(resultOutput.currentText, parameters.resultOutput)

        cameraSupportAvailable = widget.logic.openCVAvailable()
        self.assertEqual(cameraIndex.isEnabled(), cameraSupportAvailable)
        self.assertEqual(startButton.isEnabled(), cameraSupportAvailable)
        self.assertFalse(stopButton.isEnabled())
        self.assertFalse(captureButton.isEnabled())
        self.assertEqual(installButton.isEnabled(), not cameraSupportAvailable)
        self.assertEqual(cameraIndex.value, 0)
        if cameraSupportAvailable:
            self.assertIn("ready", status.text.lower())
        else:
            self.assertIn("install camera support", status.text.lower())

    def test_cameraFrameConversion(self) -> None:
        bgrFrame = np.array(
            [
                [[1, 2, 3], [4, 5, 6]],
                [[7, 8, 9], [10, 11, 12]],
            ],
            dtype=np.uint8,
        )
        rgbKjiFrame = SLIAFlowLogic.frameToRGBKJI(bgrFrame)
        self.assertEqual(rgbKjiFrame.shape, (1, 2, 2, 3))
        self.assertEqual(rgbKjiFrame.dtype, np.uint8)
        np.testing.assert_array_equal(
            rgbKjiFrame[0],
            np.array(
                [
                    [[3, 2, 1], [6, 5, 4]],
                    [[9, 8, 7], [12, 11, 10]],
                ],
                dtype=np.uint8,
            ),
        )
        self.assertTrue(rgbKjiFrame.flags.c_contiguous)

    def test_cameraBackendFallbackAndLifecycle(self) -> None:
        class FakeTimer:
            def __init__(self) -> None:
                self.callback = None
                self.interval = None
                self.started = False

            def connect(self, signal, callback) -> None:
                if signal != "timeout()":
                    raise AssertionError(f"Unexpected signal: {signal}")
                self.callback = callback

            def disconnect(self, signal, callback) -> None:
                if signal != "timeout()":
                    raise AssertionError(f"Unexpected signal: {signal}")
                if self.callback == callback:
                    self.callback = None

            def fire(self) -> None:
                if self.callback is not None:
                    self.callback()

            def setInterval(self, interval) -> None:
                self.interval = interval

            def start(self) -> None:
                self.started = True

            def stop(self) -> None:
                self.started = False

        class FakeCapture:
            def __init__(self, opened, frame=None) -> None:
                self.opened = opened
                self.frame = frame
                self.released = False
                self.settings = []

            def isOpened(self) -> bool:
                return self.opened

            def set(self, propertyId, value) -> None:
                self.settings.append((propertyId, value))

            def read(self):
                return self.frame is not None, self.frame

            def release(self) -> None:
                self.released = True

        class FakeCV2:
            CAP_MSMF = 10
            CAP_DSHOW = 20
            CAP_PROP_FRAME_WIDTH = 30
            CAP_PROP_FRAME_HEIGHT = 40

        createdCaptures = []
        openedStates = iter((False, False, True))
        bgrFrame = np.array([[[11, 22, 33]]], dtype=np.uint8)

        def captureFactory(*arguments):
            capture = FakeCapture(next(openedStates), bgrFrame)
            capture.arguments = arguments
            createdCaptures.append(capture)
            return capture

        timer = FakeTimer()
        frames = []
        errors = []
        logic = SLIAFlowLogic()
        self.assertTrue(
            logic.startCamera(
                2,
                frames.append,
                errors.append,
                cv2Module=FakeCV2,
                captureFactory=captureFactory,
                timerFactory=lambda: timer,
            )
        )
        self.assertEqual(
            [capture.arguments for capture in createdCaptures],
            [(2, FakeCV2.CAP_MSMF), (2, FakeCV2.CAP_DSHOW), (2,)],
        )
        self.assertTrue(createdCaptures[0].released)
        self.assertTrue(createdCaptures[1].released)
        self.assertFalse(createdCaptures[2].released)
        self.assertEqual(
            createdCaptures[2].settings,
            [
                (FakeCV2.CAP_PROP_FRAME_WIDTH, logic.CAMERA_WIDTH_PX),
                (FakeCV2.CAP_PROP_FRAME_HEIGHT, logic.CAMERA_HEIGHT_PX),
            ],
        )
        self.assertEqual(timer.interval, logic.CAMERA_TIMER_INTERVAL_MS)
        self.assertTrue(timer.started)
        timer.fire()
        self.assertEqual(errors, [])
        np.testing.assert_array_equal(frames[0], np.array([[[[33, 22, 11]]]]))
        logic.stopCamera()
        self.assertFalse(timer.started)
        self.assertTrue(createdCaptures[2].released)
        self.assertFalse(logic.cameraActive)

    def test_cameraSupportAndFailureStates(self) -> None:
        class MissingCV2Importer:
            def __call__(self, moduleName):
                raise ImportError(moduleName)

        class ClosedCapture:
            def isOpened(self) -> bool:
                return False

            def release(self) -> None:
                pass

        class FakeCV2:
            CAP_MSMF = 10
            CAP_DSHOW = 20
            CAP_PROP_FRAME_WIDTH = 30
            CAP_PROP_FRAME_HEIGHT = 40

        self.assertFalse(
            SLIAFlowLogic.openCVAvailable(importer=MissingCV2Importer())
        )

        errors = []
        logic = SLIAFlowLogic()
        self.assertFalse(
            logic.startCamera(
                99,
                lambda frame: None,
                errors.append,
                cv2Module=FakeCV2,
                captureFactory=lambda *arguments: ClosedCapture(),
            )
        )
        self.assertEqual(len(errors), 1)
        self.assertIn("camera", errors[0].lower())
        self.assertIn("permissions", errors[0].lower())

        representation, widget = self._moduleRepresentationAndWidget()
        installButton = slicer.util.findChild(
            representation, "installCameraSupportButton"
        )
        self.assertIsNotNone(installButton)
        widget._setCameraSupportState(False)
        self.assertTrue(installButton.isEnabled())
        self.assertFalse(
            slicer.util.findChild(representation, "startButton").isEnabled()
        )
        status = slicer.util.findChild(representation, "statusLabel")
        self.assertIn("install camera support", status.text.lower())

    def test_openCvRequirementMatchesExtensionManifest(self) -> None:
        requirementsPath = Path(__file__).resolve().parents[1] / "Resources" / "requirements.txt"
        pins = [
            line.strip()
            for line in requirementsPath.read_text(encoding="utf-8").splitlines()
            if line.strip().lower().startswith("opencv-python-headless==")
        ]
        self.assertEqual(pins, [SLIAFlowLogic.OPENCV_REQUIREMENT])

    def test_cameraFrameUpdatesOnlyLiveView(self) -> None:
        class FakeCompositeNode:
            def __init__(self) -> None:
                self.backgroundVolumeId = None
                self.foregroundVolumeId = None
                self.labelVolumeId = None

            def SetBackgroundVolumeID(self, nodeId) -> None:
                self.backgroundVolumeId = nodeId

            def SetForegroundVolumeID(self, nodeId) -> None:
                self.foregroundVolumeId = nodeId

            def SetLabelVolumeID(self, nodeId) -> None:
                self.labelVolumeId = nodeId

            def GetBackgroundVolumeID(self):
                return self.backgroundVolumeId

            def GetForegroundVolumeID(self):
                return self.foregroundVolumeId

            def GetLabelVolumeID(self):
                return self.labelVolumeId

        class FakeSliceLogic:
            def __init__(self) -> None:
                self.compositeNode = FakeCompositeNode()
                self.fitCount = 0

            def GetSliceCompositeNode(self):
                return self.compositeNode

            def FitSliceToBackground(self) -> None:
                self.fitCount += 1

        class FakeSliceView:
            def __init__(self) -> None:
                self.renderCount = 0

            def forceRender(self) -> None:
                self.renderCount += 1

        class FakeSliceWidget:
            def __init__(self) -> None:
                self.logic = FakeSliceLogic()
                self.view = FakeSliceView()

            def sliceLogic(self):
                return self.logic

            def sliceView(self):
                return self.view

        class FakeLayoutManager:
            def __init__(self, widgetUnderTest) -> None:
                self.widgets = {
                    widgetUnderTest.LIVE_VIEW_NAME: FakeSliceWidget(),
                    widgetUnderTest.RESULT_VIEW_NAME: FakeSliceWidget(),
                }

            def sliceWidget(self, viewName):
                return self.widgets.get(viewName)

        _, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        layoutManager = FakeLayoutManager(widget)
        waitingActor = widget._waitingAnnotationActor
        waitingRenderer = widget._waitingAnnotationRenderer
        rgbKjiFrame = np.array(
            [[[[255, 0, 0], [0, 255, 0]]]], dtype=np.uint8
        )
        try:
            widget._displayCameraFrame(rgbKjiFrame, layoutManager=layoutManager)
            liveNode = widget._parameterNode.liveVolume
            self.assertIsNotNone(liveNode)
            self.assertTrue(liveNode.IsA("vtkMRMLVectorVolumeNode"))
            self.assertEqual(
                widget._parameterNode.parameterNode.GetNodeReferenceID(
                    "liveVolume"
                ),
                liveNode.GetID(),
            )
            np.testing.assert_array_equal(
                slicer.util.arrayFromVolume(liveNode), rgbKjiFrame
            )

            liveWidget = layoutManager.sliceWidget(widget.LIVE_VIEW_NAME)
            resultWidget = layoutManager.sliceWidget(widget.RESULT_VIEW_NAME)
            liveComposite = liveWidget.sliceLogic().GetSliceCompositeNode()
            resultComposite = resultWidget.sliceLogic().GetSliceCompositeNode()
            self.assertEqual(liveComposite.GetBackgroundVolumeID(), liveNode.GetID())
            self.assertEqual(liveWidget.sliceLogic().fitCount, 1)
            self.assertIsNone(resultComposite.GetBackgroundVolumeID())
            self.assertIsNone(resultComposite.GetForegroundVolumeID())
            self.assertIsNone(resultComposite.GetLabelVolumeID())
            self.assertIs(widget._waitingAnnotationActor, waitingActor)
            self.assertIs(widget._waitingAnnotationRenderer, waitingRenderer)
        finally:
            widget._stopCamera(clearLiveView=True, layoutManager=layoutManager)

    def _waitForUi(self, predicate, description: str) -> None:
        deadline = time.monotonic() + self.EVENT_LOOP_TIMEOUT_SEC
        while time.monotonic() < deadline:
            slicer.app.processEvents()
            if predicate():
                return
        self.fail(
            f"Timed out after {self.EVENT_LOOP_TIMEOUT_SEC:.1f} s waiting for {description}."
        )

    def test_layoutDescriptionContract(self) -> None:
        from xml.etree import ElementTree

        widget = self._moduleRepresentationAndWidget()[1]
        layoutRoot = ElementTree.fromstring(widget.CUSTOM_LAYOUT_DESCRIPTION)
        # The operator screen: two rows of three named views.
        self.assertEqual(layoutRoot.attrib["type"], "vertical")
        rows = layoutRoot.findall("./item/layout")
        self.assertEqual(
            [row.attrib["type"] for row in rows], ["horizontal", "horizontal"]
        )
        expectedLabels = [
            ["LiveView", "Stereoscopic", "HS Cube"],
            ["Relative StO2", "Enhanced Vascularization", "Tumour Delineation"],
        ]
        observedLabels = []
        singletonTags = []
        for row in rows:
            rowLabels = []
            for view in row.findall("./item/view"):
                viewLabelProperty = view.find("property[@name='viewlabel']")
                if viewLabelProperty is None:
                    raise AssertionError("A custom view is missing its view label property")
                viewLabel = viewLabelProperty.text
                if not isinstance(viewLabel, str):
                    self.fail("A custom view label is empty")
                rowLabels.append(viewLabel)
                singletonTags.append(view.attrib["singletontag"])
            observedLabels.append(rowLabels)
        self.assertEqual(observedLabels, expectedLabels)
        self.assertEqual(len(set(singletonTags)), 6)
        # The pane-isolation guards are written against these two tags, so the
        # live and delineation views keep them.
        self.assertEqual(singletonTags[0], widget.LIVE_VIEW_NAME)
        self.assertEqual(singletonTags[5], widget.RESULT_VIEW_NAME)
        self.assertEqual(widget.LIVE_VIEW_LABEL, "LiveView")
        self.assertEqual(widget.RESULT_VIEW_LABEL, "Tumour Delineation")

    def test_headlessPresentationFallback(self) -> None:
        if slicer.app.layoutManager() is not None:
            self.skipTest("This test covers only Slicer's no-main-window fallback")
        widget = self._moduleRepresentationAndWidget()[1]
        self.assertFalse(widget._activatePresentation())
        self.assertFalse(widget._presentationActive)

    def test_layoutContractAndLifecycle(self) -> None:
        widget = self._moduleRepresentationAndWidget()[1]

        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            self.skipTest("Requires the maintained headful Slicer test target")

        layoutNode = layoutManager.layoutLogic().GetLayoutNode()
        if int(layoutNode.GetViewArrangement()) == widget.CUSTOM_LAYOUT_ID:
            layoutManager.setLayout(slicer.vtkMRMLLayoutNode.SlicerLayoutInitialView)
        previousLayout = int(layoutNode.GetViewArrangement())

        try:
            self.assertTrue(widget._activatePresentation())
            self.assertEqual(
                int(layoutNode.GetViewArrangement()), widget.CUSTOM_LAYOUT_ID
            )
            layoutIndices = list(layoutNode.GetLayoutIndices())
            self.assertTrue(widget._activatePresentation())
            self.assertEqual(list(layoutNode.GetLayoutIndices()), layoutIndices)

            for viewName, viewLabel in (
                (widget.LIVE_VIEW_NAME, widget.LIVE_VIEW_LABEL),
                (widget.RESULT_VIEW_NAME, widget.RESULT_VIEW_LABEL),
            ):
                sliceWidget = layoutManager.sliceWidget(viewName)
                self.assertIsNotNone(sliceWidget)
                self.assertEqual(sliceWidget.mrmlSliceNode().GetName(), viewName)
                self.assertEqual(
                    sliceWidget.mrmlSliceNode().GetLayoutLabel(), viewLabel
                )
                compositeNode = sliceWidget.sliceLogic().GetSliceCompositeNode()
                self.assertIsNone(compositeNode.GetBackgroundVolumeID())
                self.assertIsNone(compositeNode.GetForegroundVolumeID())
                self.assertIsNone(compositeNode.GetLabelVolumeID())

            resultWidget = layoutManager.sliceWidget(widget.RESULT_VIEW_NAME)
            liveWidget = layoutManager.sliceWidget(widget.LIVE_VIEW_NAME)
            resultRenderer = widget._sliceViewRenderer(resultWidget)
            liveRenderer = widget._sliceViewRenderer(liveWidget)
            self.assertIsNotNone(resultRenderer)
            actor = widget._waitingAnnotationActor
            self.assertIsNotNone(actor)
            self.assertEqual(actor.GetInput(), widget.WAITING_RESULT_MESSAGE)
            self.assertFalse(liveRenderer.HasViewProp(actor))

            resultWidget.mrmlSliceNode().Modified()
            resultWidget.sliceLogic().GetSliceCompositeNode().Modified()
            self._waitForUi(
                lambda: bool(resultRenderer.HasViewProp(actor)),
                "the waiting annotation actor to reach the result renderer",
            )
            self.assertTrue(resultRenderer.HasViewProp(actor))
            self.assertEqual(actor.GetInput(), widget.WAITING_RESULT_MESSAGE)

            widget._deactivatePresentation(restore=True)
            self.assertFalse(resultRenderer.HasViewProp(actor))
            self.assertFalse(widget._presentationActive)
            self.assertEqual(
                int(layoutNode.GetViewArrangement()),
                previousLayout,
                "Leaving the module must restore the previous Slicer layout",
            )
        finally:
            widget._deactivatePresentation(restore=True)
            if int(layoutNode.GetViewArrangement()) != previousLayout:
                layoutManager.setLayout(previousLayout)

    def test_reloadWhileSelectedKeepsThePresentation(self) -> None:
        """Reload with SLIAFlow selected leaves the six-panel presentation on.

        Slicer's Reload calls cleanup() on the old widget and setup() on the
        new one, but not enter(), although the module stays entered
        (`slicer.util.reloadScriptedModule`). The developer workflow reloads
        with the module selected, so the new widget has to take over.
        """
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None or slicer.util.mainWindow() is None:
            self.skipTest("Requires the maintained headful Slicer test target")
        layoutNode = layoutManager.layoutLogic().GetLayoutNode()
        previousModule = slicer.util.selectedModule() or "Data"
        previousLayout = int(layoutNode.GetViewArrangement())
        try:
            slicer.util.selectModule("SLIAFlow")
            widget = self._moduleRepresentationAndWidget()[1]
            self.assertTrue(widget._presentationActive)

            slicer.util.reloadScriptedModule("SLIAFlow")
            representation, reloaded = self._moduleRepresentationAndWidget()
            self.assertIsNot(reloaded, widget)
            self.assertTrue(representation.isEntered)
            self.assertFalse(widget._presentationActive)
            self.assertTrue(reloaded._presentationActive,
                            "The reloaded widget left the presentation off")
            self.assertEqual(int(layoutNode.GetViewArrangement()), reloaded.CUSTOM_LAYOUT_ID)
        finally:
            slicer.util.selectModule(previousModule)
            if previousModule != "SLIAFlow" and \
                    int(layoutNode.GetViewArrangement()) != previousLayout:
                layoutManager.setLayout(previousLayout)

    def test_layoutRestoreIgnoresTransientEmptyLayout(self) -> None:
        widget = self._moduleRepresentationAndWidget()[1]
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            self.skipTest("Requires the maintained headful Slicer test target")

        layoutNode = layoutManager.layoutLogic().GetLayoutNode()
        emptyLayout = slicer.vtkMRMLLayoutNode.SlicerLayoutNone
        conventionalLayout = slicer.vtkMRMLLayoutNode.SlicerLayoutConventionalView
        restoreLayout = int(layoutNode.GetViewArrangement())
        if restoreLayout in (emptyLayout, widget.CUSTOM_LAYOUT_ID):
            restoreLayout = conventionalLayout

        initialLayout = slicer.vtkMRMLLayoutNode.SlicerLayoutInitialView

        try:
            widget._deactivatePresentation(restore=False)
            widget._previousLayout = None
            widget._layoutBeforeSceneClose = None
            layoutManager.setLayout(emptyLayout)
            self.assertTrue(widget._activatePresentation())
            self.assertIsNone(widget._previousLayout)

            widget._deactivatePresentation(restore=True)
            self.assertEqual(int(layoutNode.GetViewArrangement()), conventionalLayout)

            widget._deactivatePresentation(restore=False)
            widget._previousLayout = None
            widget._layoutBeforeSceneClose = initialLayout
            layoutManager.setLayout(emptyLayout)
            self.assertTrue(widget._activatePresentation())
            self.assertEqual(widget._previousLayout, initialLayout)

            widget._deactivatePresentation(restore=True)
            self.assertEqual(int(layoutNode.GetViewArrangement()), initialLayout)
        finally:
            widget._deactivatePresentation(restore=True)
            if int(layoutNode.GetViewArrangement()) != restoreLayout:
                layoutManager.setLayout(restoreLayout)

    def test_parameterNodeStoresVolumeReferencesByID(self) -> None:
        logic = SLIAFlowLogic()
        parameters = logic.getParameterNode()

        decoy = slicer.mrmlScene.AddNewNodeByClass(
            "vtkMRMLVectorVolumeNode", "Shared volume name"
        )
        liveVolume = slicer.mrmlScene.AddNewNodeByClass(
            "vtkMRMLVectorVolumeNode", "Shared volume name"
        )
        parameters.liveVolume = liveVolume

        self.assertNotEqual(liveVolume.GetID(), decoy.GetID())
        parameterNode = parameters.parameterNode
        self.assertEqual(
            parameterNode.GetNodeReferenceID("liveVolume"), liveVolume.GetID()
        )
        self.assertEqual(parameters.liveVolume.GetID(), liveVolume.GetID())

        legacyScalarVolume = slicer.mrmlScene.AddNewNodeByClass(
            "vtkMRMLScalarVolumeNode", "Legacy live volume"
        )
        parameterNode.SetNodeReferenceID("liveVolume", legacyScalarVolume.GetID())
        migratedLiveVolume = logic.getOrCreateLiveVolume(parameters)
        self.assertTrue(migratedLiveVolume.IsA("vtkMRMLVectorVolumeNode"))
        self.assertNotEqual(migratedLiveVolume.GetID(), legacyScalarVolume.GetID())
        self.assertEqual(
            parameterNode.GetNodeReferenceID("liveVolume"), migratedLiveVolume.GetID()
        )

    def test_reloadAndTestRunsPastSkippedTests(self) -> None:
        # Slicer's Reload and Test calls runTest on a single instance rather
        # than going through a unittest runner. A skip must be reported and the
        # run must go on; a failure must still fail the run.
        ran = []

        class SkipThenPassProbe(ScriptedLoadableModuleTest):
            runTest = SLIAFlowTest.runTest

            def test_aSkips(self) -> None:
                ran.append("test_aSkips")
                self.skipTest("probe skip")

            def test_bPasses(self) -> None:
                ran.append("test_bPasses")

        class FailingProbe(ScriptedLoadableModuleTest):
            runTest = SLIAFlowTest.runTest

            def test_fails(self) -> None:
                self.fail("probe failure")

        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            try:
                SkipThenPassProbe().runTest()
            except unittest.SkipTest as error:
                self.fail(f"a skipped test ended the run early: {error}")
        self.assertEqual(ran, ["test_aSkips", "test_bPasses"], log.getvalue())
        self.assertIn("skipped 'probe skip'", log.getvalue())

        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(AssertionError):
            FailingProbe().runTest()

    @staticmethod
    def _commandLineProbeModule():
        # A stand-in for the SLIAFlow module namespace: the test class the
        # runner selects from, and a second TestCase the loader also finds.
        module = types.ModuleType("SLIAFlowCommandLineProbe")

        class ProbeTest(unittest.TestCase):
            def test_aCube(self) -> None:
                pass

            def test_bLink(self) -> None:
                pass

        class OtherProbe(unittest.TestCase):
            def test_cCube(self) -> None:
                pass

        module.ProbeTest = ProbeTest
        module.OtherProbe = OtherProbe
        return module

    @staticmethod
    def _testMethodNames(suite) -> list:
        names = []
        for test in suite:
            if isinstance(test, unittest.TestSuite):
                names += SLIAFlowTest._testMethodNames(test)
            else:
                names.append(test._testMethodName)
        return names

    def test_commandLineSelectionKeepsMatchingTestsInOrder(self) -> None:
        # run-slicer-tests.ps1 -Test: a name is kept when it contains any
        # fragment, case-sensitively, once, in the order it was given.
        names = ["test_aCube", "test_bLink", "test_cCubeLink", "test_dcube"]
        self.assertEqual(
            selectTestNames(names, ["Cube", "Link"]),
            ["test_aCube", "test_bLink", "test_cCubeLink"],
        )

    def test_commandLineSelectionNamesFragmentsMatchingNothing(self) -> None:
        # A typo must fail the run, never give a green run of fewer tests.
        names = ["test_aCube", "test_bLink"]
        with self.assertRaises(ValueError) as raised:
            selectTestNames(names, ["noSuch", "Cube", "cube"])
        message = str(raised.exception)
        self.assertIn("'noSuch'", message)
        self.assertIn("'cube'", message)
        self.assertNotIn("'Cube'", message)

        for fragments in ([], [""]):
            with self.subTest(fragments=fragments), self.assertRaises(ValueError):
                selectTestNames(names, fragments)

    def test_commandLineSuiteWithoutSelectionLoadsTheWholeModule(self) -> None:
        # Without -Test the runner must run what slicer.testing.runUnitTest
        # ran: every TestCase the loader finds in the module namespace.
        module = self._commandLineProbeModule()
        suite, partialRun = commandLineSuite(module, module.ProbeTest, [])
        self.assertEqual(
            sorted(self._testMethodNames(suite)), ["test_aCube", "test_bLink", "test_cCube"]
        )
        self.assertIsNone(partialRun)

    def test_commandLineSuiteSelectsOnlyFromTheTestClass(self) -> None:
        # OtherProbe stands for the imported ScriptedLoadableModuleTest base,
        # which a selection must not pull in.
        module = self._commandLineProbeModule()
        suite, partialRun = commandLineSuite(module, module.ProbeTest, ["Cube"])
        self.assertEqual(self._testMethodNames(suite), ["test_aCube"])
        self.assertEqual(partialRun, "Partial run: 1 of 2 ProbeTest tests matching Cube")

    def test_commandLineRunNamesEachTestBeforeItRuns(self) -> None:
        # unittest names a test on a line it finishes only after the test, and
        # the runner reads whole lines, so a hung test would stay unnamed.
        stream = io.StringIO()
        seen = {}

        class StartProbe(unittest.TestCase):
            def test_probe(self) -> None:
                seen["output"] = stream.getvalue()

        probe = StartProbe("test_probe")
        unittest.TextTestRunner(
            stream=stream, verbosity=2, resultclass=LiveTextTestResult
        ).run(probe)
        self.assertIn(f"Started: {probe.id()}\n", seen["output"])

    def test_reservedPanelIsBlackWithStatedReason(self) -> None:
        """A panel with nothing to show is black and says why.

        Black because nothing exists and black because something broke must
        never look alike, so the reason is asserted on the renderer rather than
        taken from the widget's own bookkeeping.
        """
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            self.skipTest("Requires the maintained headful Slicer test target")

        widget = self._moduleRepresentationAndWidget()[1]
        layoutNode = layoutManager.layoutLogic().GetLayoutNode()
        previousLayout = int(layoutNode.GetViewArrangement())
        try:
            self.assertTrue(widget._activatePresentation())
            for viewName, fragments in (
                (widget.STEREO_VIEW_NAME, ("waiting", "stereoscopic")),
                (widget.STO2_VIEW_NAME, ("waiting", "sto2")),
                # The cube panel is black until a capture chooses a case.
                (widget.CUBE_VIEW_NAME, ("waiting", "hyperspectral cube")),
                (widget.VASCULAR_VIEW_NAME, ("waiting", "enhanced vascularization")),
            ):
                with self.subTest(view=viewName):
                    sliceWidget = layoutManager.sliceWidget(viewName)
                    self.assertIsNotNone(sliceWidget)
                    compositeNode = sliceWidget.sliceLogic().GetSliceCompositeNode()
                    self.assertIsNone(compositeNode.GetBackgroundVolumeID())
                    self.assertIsNone(compositeNode.GetForegroundVolumeID())
                    self.assertIsNone(compositeNode.GetLabelVolumeID())

                    actor = widget._panelAnnotationActors.get(viewName)
                    self.assertIsNotNone(actor, "The panel carries no text")
                    sliceWidget.mrmlSliceNode().Modified()
                    self._waitForUi(
                        lambda sliceWidget=sliceWidget, actor=actor: bool(
                            widget._sliceViewRenderer(sliceWidget).HasViewProp(actor)
                        ),
                        f"the panel reason to reach {viewName}",
                    )
                    reason = (actor.GetInput() or "").lower()
                    for fragment in fragments:
                        self.assertIn(fragment, reason)
        finally:
            widget._deactivatePresentation(restore=True)
            if int(layoutNode.GetViewArrangement()) != previousLayout:
                layoutManager.setLayout(previousLayout)

    # ----------------------------------------------------------------------
    # SLIA-026: waiting links say why, and the laptop camera is upright
    # ----------------------------------------------------------------------

    UPRIGHT_LIVE_DIRECTIONS = ((-1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, 1.0))

    @staticmethod
    def _ijkToRasDirections(volumeNode):
        matrix = vtk.vtkMatrix4x4()
        volumeNode.GetIJKToRASDirectionMatrix(matrix)
        return tuple(
            tuple(matrix.GetElement(row, column) for column in range(3))
            for row in range(3)
        )

    def test_liveVolumeIsDisplayedUpright(self) -> None:
        """The camera volume carries the geometry the OpenIGTLink stream carries.

        OpenCV row 0 is the top of the picture. With identity directions an
        Axial slice draws i right to left and j bottom to top, which shows the
        frame rotated 180 degrees. diag(-1, -1, 1) draws both the right way.
        """
        logic = SLIAFlowLogic()
        parameterNode = logic.getParameterNode()

        created = logic.getOrCreateLiveVolume(parameterNode)
        self.assertEqual(self._ijkToRasDirections(created), self.UPRIGHT_LIVE_DIRECTIONS)

        # A node left in the scene by an earlier version is corrected on reuse.
        created.SetIJKToRASDirections(1, 0, 0, 0, 1, 0, 0, 0, 1)
        reused = logic.getOrCreateLiveVolume(parameterNode)
        self.assertIs(reused, created)
        self.assertEqual(self._ijkToRasDirections(reused), self.UPRIGHT_LIVE_DIRECTIONS)

        # A frame update keeps the geometry.
        frame = np.zeros((1, 4, 6, 3), dtype=np.uint8)
        slicer.util.updateVolumeFromArray(reused, frame)
        self.assertEqual(
            self._ijkToRasDirections(logic.getOrCreateLiveVolume(parameterNode)),
            self.UPRIGHT_LIVE_DIRECTIONS,
        )

    def test_operatorControlsHaveStatedReasons(self) -> None:
        representation, _ = self._moduleRepresentationAndWidget()
        operatorSection = slicer.util.findChild(representation, "operatorGroupBox")
        developerSection = slicer.util.findChild(representation, "developerCollapsibleButton")

        interactive = []
        for className in (
            "QPushButton",
            "QComboBox",
            "QSpinBox",
            "QCheckBox",
            "QSlider",
            "QTableWidget",
        ):
            interactive.extend(slicer.util.findChildren(operatorSection, className=className))
        # SLIA-027: Start, Stop, Capture and the five-output selector. The
        # links, demo mode, layers and band browser are gone (ADR-0003).
        # SLIA-032: what the HS Cube panel shows, bands or the colour preview.
        # SLIA-036: which cube HS Cube shows and Capture uses.
        # SLIA-037: which source the live pane shows.
        # SLIA-040: which recorded capture Cube on disk reads, and reading the
        # list again.
        self.assertEqual(
            sorted(control.objectName for control in interactive),
            sorted(("liveSourceSelector", "startButton", "stopButton", "captureButton",
                    "resultOutputSelector", "cubeDisplaySelector", "cubeSourceSelector",
                    "captureSelector", "captureRefreshButton")),
        )
        for control in interactive:
            with self.subTest(control=control.objectName):
                self.assertTrue(control.toolTip.strip(), "An operator control gives no reason")

        for name in ("cameraIndexSpinBox", "installCameraSupportButton"):
            with self.subTest(developerControl=name):
                self.assertIsNotNone(slicer.util.findChild(developerSection, name))

    # ----------------------------------------------------------------------
    # SLIA-027: capture and UC1 inside Slicer (ADR-0003)
    #
    # Every image and case folder below is a test fixture that stands for no
    # imagery, written to a temporary directory the test deletes. No test reads
    # input/ or the staged UC1 build.
    # ----------------------------------------------------------------------

    # The five images the intermediate build writes and SLIAFlow shows, from the
    # snprintf formats in gpu_single_bsq/source/functions_cuda.cu and main.cu,
    # in the order this task card lists them.
    UC1_OUTPUT_FILE_NAMES = ("pca.bmp", "svm.bmp", "knn.bmp", "kmeans.bmp", "imageRGB.bmp")
    # The staged SVM model's band count and file sizes, from uc1_runner.py
    # (UC1_MODEL_BAND_COUNT, MODEL_FILE_SIZES): six binary classifiers, float32
    # weights, int32 labels.
    UC1_MODEL_BAND_COUNT = 93
    UC1_MODEL_FILE_SIZES = {
        "w_vector.bin": 93 * 6 * 4,
        "ProbA.bin": 6 * 4,
        "ProbB.bin": 6 * 4,
        "rho.bin": 6 * 4,
        "label.bin": 4 * 4,
    }
    # SLIA-027: the run timeout and the wording.
    UC1_RUN_TIMEOUT_SEC = 60
    STALE_RESULT_LINE = "PREVIOUS RESULT - not from the current capture"
    STALE_STATUS_FRAGMENT = "not from the current capture"
    # ADR-0004 decision 7: the UC1 pipeline's producer name, then the cube's own
    # detail, in the wording the SLIA-032 card fixes for the cube.
    UC1_RESULT_DETAIL = ("real UC1 pipeline, recorded IUMA LCTF capture S-N-002-04, calibrated by "
                         "IUMA (simulated acquisition)")
    RESULT_STATUS_FORMAT = "Recorded cube {case} - simulated acquisition"
    # ADR-0004 decision 5: results on the LCTF cube are behavioural only.
    NOT_VALIDATED_FRAGMENT = "not validated"
    SNAPSHOT_NAME_PATTERN = r"^output_laptop_camera_\d{8}-\d{6}(-\d+)?\.png$"

    @staticmethod
    def _helperModule(name: str):
        """Import a SLIA-027 helper module lazily.

        A module-level import would stop the whole test class from loading if
        the module were missing; this way each test fails on its own.
        """
        return importlib.import_module(f".{name}", __package__)

    # The calibrated LCTF cube (SLIA-032). The layout, names and wavelength grid
    # are those of IUMA's LCTF_Calibrated_Cube_Single.hdr in the captures under
    # input/: ENVI data type 4, bsq, byte order 0, 460-1000 nm in 5 nm steps.
    # S-N-002-04 is the capture every session starts on (ADR-0006, SLIA-040
    # owner decision 1), in the nested folder IUMA delivers: input/<ID>/<ID>/.
    CALIBRATED_CUBE_NAME = "S-N-002-04"
    CALIBRATED_CUBE_STEM = "LCTF_Calibrated_Cube_Single"
    LCTF_WAVELENGTHS_NM = tuple(range(460, 1001, 5))
    # ADR-0004 decision 7, in the wording the SLIA-032 card fixes.
    CALIBRATED_DETAIL = (
        "recorded IUMA LCTF capture S-N-002-04, calibrated by IUMA (simulated acquisition)"
    )
    # The SLIA-032 card: the bands nearest 650, 550 and 470 nm, as R, G and B,
    # on one fixed scale where reflectance 1.0 is full brightness.
    PREVIEW_WAVELENGTHS_NM = (650, 550, 470)

    def _writeFixtureCalibratedCube(self, folder: Path, *, samples=4, lines=3,
                                    wavelengths=LCTF_WAVELENGTHS_NM, bands=None, dataType=4,
                                    interleave="bsq", byteOrder=0, headerOffset=0,
                                    units="Nanometers", dataBytes=None, dataSuffix=".dat"):
        """Write a placeholder float32 cube laid out like IUMA's calibrated cube.

        Returns the header path and the values written, as (bands, lines,
        samples) float32. Every voxel differs, and some exceed 1.0, as the real
        cube's clipped [0, 1.5] range does. The values stand for no imagery.
        """
        folder.mkdir(parents=True, exist_ok=True)
        if bands is None:
            bands = len(self.LCTF_WAVELENGTHS_NM) if wavelengths is None else len(wavelengths)
        entries = [
            "ENVI",
            f"bands = {bands}",
            f"data type = {dataType}",
            f"interleave = {interleave}",
            f"header offset = {headerOffset}",
        ]
        if units is not None:
            entries.append(f"wavelength units = {units}")
        entries.append(f"byte order = {byteOrder}")
        if wavelengths is not None:
            # Six values to a line and the brace closed on the last one, as the
            # real header writes it.
            rows = [", ".join(f"{value:>4}" for value in wavelengths[index:index + 6])
                    for index in range(0, len(wavelengths), 6)]
            entries.append("wavelength = {" + ", \n".join(rows) + "}")
        entries += [f"lines = {lines}", f"samples = {samples}"]
        header = folder / f"{self.CALIBRATED_CUBE_STEM}.hdr"
        header.write_text("\n".join(entries) + "\n", encoding="ascii")

        count = bands * lines * samples
        values = ((np.arange(count, dtype=np.int64) % 97) / 64.0).astype(np.float32)
        values = values.reshape(bands, lines, samples)
        if dataSuffix is not None:
            data = values.astype("<f4").tobytes()
            if dataBytes is not None:
                data = (data + b"\0" * dataBytes)[:dataBytes]
            (folder / f"{self.CALIBRATED_CUBE_STEM}{dataSuffix}").write_bytes(data)
        return header, values

    # SLIA-033: where SLIAFlow writes the cube UC1 reads, under the staged build.
    UC1_INPUT_RELATIVE_PATH = Path("build") / "uc1" / "UC1" / "input"
    # SLIA-042: the file build-uc1.ps1 writes beside the staged tree, and the
    # GPU the fixture's identity names, by its nvidia-smi UUID.
    UC1_BUILD_IDENTITY_FILE_NAME = "uc1-build-identity.txt"
    UC1_FIXTURE_DEVICE = "GPU-00000000-1111-2222-3333-444444444444"
    # The fixture cube is 4 samples x 3 lines.
    FIXTURE_CUBE_PIXELS = 12

    def _uc1SizeLimitBelow(self, pixels: int):
        """Patch UC1_SIZE_LIMIT, on the same build, to one pixel under `pixels`."""
        from unittest import mock

        uc1Run = self._helperModule("SLIAFlowUc1Run")
        lowered = uc1Run.Uc1SizeLimit(build=uc1Run.UC1_SIZE_LIMIT.build, maxPixels=pixels - 1,
                                      measured="a test measurement")
        return mock.patch.object(uc1Run, "UC1_SIZE_LIMIT", lowered)

    def _assertCaptureRefusedBeforeFreezing(self, session, fragments) -> None:
        widget = session["widget"]
        self.assertFalse(widget.captureInProgress, widget.ui.statusLabel.text)
        self.assertFalse(widget.liveViewFrozen)
        self.assertEqual(session["processes"], [], "A process was started for a refused capture")
        self.assertEqual(list(Path(session["captures"]).glob("*.png")), [], "A snapshot was saved")
        for fragment in fragments:
            self.assertIn(fragment, widget.ui.statusLabel.text)

    def _writeFixtureIdentity(self, buildRoot, *, build=None, device=None) -> None:
        """Write uc1-build-identity.txt as build-uc1.ps1 does, for the staged files as they are.

        `build` defaults to the build the size limit was measured on; `device=""`
        leaves the device line out.
        """
        import hashlib

        buildRoot = Path(buildRoot)
        source = buildRoot / "gpu_single_bsq" / "source"
        if build is None:
            build = self._helperModule("SLIAFlowUc1Run").UC1_SIZE_LIMIT.build
        if device is None:
            device = self.UC1_FIXTURE_DEVICE
        lines = [f"build = {build}", "source = test fixture", "target = sm_120"]
        if device:
            lines.append(f"device = {device}")
        for fileName in ("stratum.opt.intermediate.exe", "parameters.txt"):
            digest = hashlib.sha256((source / fileName).read_bytes()).hexdigest()
            lines.append(f"{fileName} = {digest}")
        (buildRoot / self.UC1_BUILD_IDENTITY_FILE_NAME).write_text(
            "\n".join(lines) + "\n", encoding="ascii")

    def _makeFixtureRepository(self, root: Path, *, cube=True) -> dict:
        """A repository-shaped placeholder tree: markers, the calibrated cube, staged build.

        The cube lies where the default capture does, input/S-N-002-04/S-N-002-04;
        `cube=False` writes no cube.
        """
        (root / "AGENTS.md").write_text("test fixture\n", encoding="ascii")
        (root / "extensions" / "SLIAFlow").mkdir(parents=True)
        cubeFolder = root / "input" / self.CALIBRATED_CUBE_NAME / self.CALIBRATED_CUBE_NAME
        calibratedHeader = cubeFolder / f"{self.CALIBRATED_CUBE_STEM}.hdr"
        calibratedValues = None
        if cube:
            calibratedHeader, calibratedValues = self._writeFixtureCalibratedCube(cubeFolder)
        buildRoot = root / "build" / "uc1" / "UC1"
        source = buildRoot / "gpu_single_bsq" / "source"
        (source / "output" / "rgb").mkdir(parents=True)
        (source / "stratum.opt.intermediate.exe").write_bytes(b"test fixture, never run")
        (source / "parameters.txt").write_text("test fixture\n", encoding="ascii")
        model = buildRoot / "svm_model"
        model.mkdir(parents=True)
        for fileName, size in self.UC1_MODEL_FILE_SIZES.items():
            (model / fileName).write_bytes(b"\0" * size)
        # SLIA-042: the build the size limit was measured on, as build-uc1.ps1
        # records it.
        self._writeFixtureIdentity(buildRoot)
        return {
            "root": root,
            "cubeFolder": cubeFolder,
            "buildRoot": buildRoot,
            "source": source,
            "executable": source / "stratum.opt.intermediate.exe",
            "lock": buildRoot / ".uc1-runner.lock",
            "captures": root / "workspace" / "captures",
            "calibratedHeader": calibratedHeader,
            "calibratedValues": calibratedValues,
            "runFolder": root / self.UC1_INPUT_RELATIVE_PATH / self.CALIBRATED_CUBE_NAME,
        }

    @staticmethod
    def _uc1BmpBytes(rgbTopFirst, *, padded=True) -> bytes:
        """Transcribe BitmapWriter.cpp writeBMP, header quirk included.

        writeBMP stores bfSize = 54 + 3 * w * h, which omits the row padding it
        then writes, and leaves every other info-header field but size, width,
        height, planes and bit count at zero. `padded=False` omits the padding,
        as saveBIPtoBMP does.
        """
        import struct

        rgb = np.asarray(rgbTopFirst, dtype=np.uint8)
        lines, samples = rgb.shape[:2]
        fileHeader = struct.pack("<2sIHHI", b"BM", 54 + 3 * samples * lines, 0, 0, 54)
        infoHeader = struct.pack("<IiiHHIIiiII", 40, samples, lines, 1, 24, 0, 0, 0, 0, 0, 0)
        padding = b"\0" * (((4 - (samples * 3) % 4) % 4) if padded else 0)
        rows = bytearray()
        for line in range(lines - 1, -1, -1):
            rows.extend(rgb[line, :, ::-1].tobytes())
            rows.extend(padding)
        return fileHeader + infoHeader + bytes(rows)

    @staticmethod
    def _fixtureImage(lines=3, samples=4, seed=0):
        # Distinct values per pixel and channel, so a flip or a channel swap
        # cannot go unnoticed. A test placeholder, not an algorithm output.
        values = (np.arange(lines * samples * 3, dtype=np.int64).reshape(lines, samples, 3) * 7
                  + seed * 13) % 256
        return values.astype(np.uint8)

    def _writeUc1Outputs(self, outputDirectory: Path, *, lines=3, samples=4, seed=0,
                         overrides=None) -> dict:
        outputDirectory.mkdir(parents=True, exist_ok=True)
        images = {}
        overrides = overrides or {}
        for index, fileName in enumerate(self.UC1_OUTPUT_FILE_NAMES):
            image = self._fixtureImage(lines, samples, seed + index)
            images[fileName] = image
            data = overrides.get(fileName, self._uc1BmpBytes(image))
            if data is not None:
                (outputDirectory / fileName).write_bytes(data)
        return images

    class _FakeUc1Process:
        """Records what a QProcess was asked to do, and plays back its signals."""

        NormalExit = 0
        CrashExit = 1
        FailedToStart = 0

        def __init__(self) -> None:
            self.slots = {}
            self.program = None
            self.arguments = None
            self.workingDirectory = None
            self.environment = None
            self.started = False
            self.killed = False
            self.waitedMs = None
            self.deleted = False
            self._stdout = b""
            self._stderr = b""
            self._exitCode = 0
            self._exitStatus = self.NormalExit
            self._running = False

        def connect(self, signal, slot) -> None:
            self.slots[signal] = slot

        def disconnect(self, signal, slot=None) -> None:
            self.slots.pop(signal, None)

        def setWorkingDirectory(self, directory) -> None:
            self.workingDirectory = directory

        def setProcessEnvironment(self, environment) -> None:
            self.environment = environment

        def setProcessChannelMode(self, mode) -> None:
            pass

        def start(self, program, arguments) -> None:
            self.program = program
            self.arguments = list(arguments)
            self.started = True
            self._running = True

        def state(self) -> int:
            return 2 if self._running else 0

        def kill(self) -> None:
            self.killed = True
            self._running = False

        def waitForFinished(self, milliseconds=30000) -> bool:
            self.waitedMs = milliseconds
            return True

        def readAllStandardOutput(self):
            data, self._stdout = self._stdout, b""
            return data

        def readAllStandardError(self):
            data, self._stderr = self._stderr, b""
            return data

        def exitCode(self) -> int:
            return self._exitCode

        def exitStatus(self) -> int:
            return self._exitStatus

        def deleteLater(self) -> None:
            self.deleted = True

        def emitOutput(self, stdout=b"", stderr=b"") -> None:
            self._stdout += stdout
            self._stderr += stderr
            for signal in ("readyReadStandardOutput()", "readyReadStandardError()"):
                slot = self.slots.get(signal)
                if slot is not None:
                    slot()

        def emitFinished(self, exitCode=0, crashed=False) -> None:
            self._running = False
            self._exitCode = exitCode
            self._exitStatus = self.CrashExit if crashed else self.NormalExit
            slot = self.slots.get("finished(int,QProcess::ExitStatus)")
            if slot is not None:
                slot(exitCode, self._exitStatus)

        def emitFailedToStart(self) -> None:
            self._running = False
            slot = self.slots.get("errorOccurred(QProcess::ProcessError)")
            if slot is not None:
                slot(self.FailedToStart)

    def _fakeProcessFactory(self):
        processes = []

        def factory():
            process = self._FakeUc1Process()
            processes.append(process)
            return process

        return factory, processes

    @contextlib.contextmanager
    def _fixtureDirectory(self):
        import shutil
        import tempfile

        # A short prefix: UC1 keeps at most 127 characters of a path, and the
        # cube UC1 reads lies at build/uc1/UC1/input/<cube> under this.
        root = Path(tempfile.mkdtemp(prefix="slia-fx-"))
        try:
            yield root
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def _describeUc1Input(self, header, buildRoot):
        """What Capture hands UC1: the calibrated cube behind `header`, on the model bands."""
        calibratedModule = self._helperModule("SLIAFlowCalibratedCube")
        inputModule = self._helperModule("SLIAFlowUc1Input")
        uc1Run = self._helperModule("SLIAFlowUc1Run")
        return inputModule.describeUc1Input(calibratedModule.loadCalibratedCube(header),
                                            uc1Run.Uc1Build(buildRoot).inputDirectory)

    def _startRun(self, fixture, header=None, **runOptions):
        """Prepare a Uc1Run on the fixture cube (or `header`) with a fake process."""
        uc1Run = self._helperModule("SLIAFlowUc1Run")
        case = self._describeUc1Input(header or fixture["calibratedHeader"], fixture["buildRoot"])
        build = uc1Run.Uc1Build(fixture["buildRoot"])
        factory, processes = self._fakeProcessFactory()
        results = []
        run = uc1Run.Uc1Run(build, case, results.append, processFactory=factory, **runOptions)
        return run, case, build, processes, results

    # --- BMP reader -------------------------------------------------------

    def test_bmpReaderAcceptsPaddedWriterOutput(self) -> None:
        reader = self._helperModule("SLIAFlowBmpReader")
        # Widths 4, 5, 6 and 7 need 0, 1, 2 and 3 padding bytes per row.
        for samples in (4, 5, 6, 7):
            with self.subTest(samples=samples):
                image = self._fixtureImage(lines=3, samples=samples)
                data = self._uc1BmpBytes(image)
                decoded = reader.decodeUc1Bmp(data, samples, 3)
                self.assertEqual(decoded.dtype, np.uint8)
                self.assertEqual(decoded.shape, (3, samples, 3))
                np.testing.assert_array_equal(decoded, image)

    def test_bmpReaderRejectsUnpaddedRows(self) -> None:
        reader = self._helperModule("SLIAFlowBmpReader")
        image = self._fixtureImage(lines=3, samples=5)
        with self.assertRaises(reader.BmpFormatError) as raised:
            reader.decodeUc1Bmp(self._uc1BmpBytes(image, padded=False), 5, 3)
        self.assertIn("bytes", str(raised.exception))

    def test_bmpReaderRejectsWrongFormat(self) -> None:
        import struct

        reader = self._helperModule("SLIAFlowBmpReader")
        valid = bytearray(self._uc1BmpBytes(self._fixtureImage(lines=2, samples=4)))

        def patched(offset, fmt, value):
            data = bytearray(valid)
            struct.pack_into(fmt, data, offset, value)
            return bytes(data)

        cases = {
            "signature": patched(0, "<2s", b"XX"),
            "pixel offset": patched(10, "<I", 58),
            "info header size": patched(14, "<I", 108),
            "planes": patched(26, "<H", 2),
            "bit depth": patched(28, "<H", 32),
            "compression": patched(30, "<I", 1),
            "top-down height": patched(22, "<i", -2),
            "truncated header": bytes(valid[:40]),
        }
        for label, data in cases.items():
            with self.subTest(defect=label), self.assertRaises(reader.BmpFormatError):
                reader.decodeUc1Bmp(data, 4, 2)

    def test_bmpReaderRejectsWrongDimensions(self) -> None:
        reader = self._helperModule("SLIAFlowBmpReader")
        data = self._uc1BmpBytes(self._fixtureImage(lines=3, samples=4))
        for samples, lines in ((5, 3), (4, 2)):
            with self.subTest(expected=(samples, lines)):
                with self.assertRaises(reader.BmpFormatError) as raised:
                    reader.decodeUc1Bmp(data, samples, lines)
                self.assertIn(f"{samples} x {lines}", str(raised.exception))

    # --- The configured cube (SLIA-031, SLIA-033, ADR-0004 decisions 1, 4, 6) -

    # ADR-0004 decision 4, restated from its text rather than from the module:
    # the staged model's 93 bands lie at 440-900 nm in 5 nm steps (the band
    # grid of the HSI Human Brain Database it was trained on). 460-900 nm feed
    # them one to one, 440-455 nm take the 460 nm band, 905-1000 nm are dropped.
    MODEL_WAVELENGTHS_NM = tuple(range(440, 901, 5))
    LOWEST_LCTF_WAVELENGTH_NM = 460

    def test_bandMappingFeedsEachModelBandFromTheDocumentedSource(self) -> None:
        """Each of the 93 model bands is fed from the source band ADR-0004 names."""
        inputModule = self._helperModule("SLIAFlowUc1Input")
        self.assertEqual(len(self.MODEL_WAVELENGTHS_NM), self.UC1_MODEL_BAND_COUNT)
        self.assertEqual(inputModule.UC1_MODEL_BAND_COUNT, self.UC1_MODEL_BAND_COUNT)
        sources = inputModule.modelBandSources(
            tuple(float(value) for value in self.LCTF_WAVELENGTHS_NM), "the cube")
        self.assertEqual(len(sources), self.UC1_MODEL_BAND_COUNT)
        for modelBand, modelWavelength in enumerate(self.MODEL_WAVELENGTHS_NM):
            expected = max(modelWavelength, self.LOWEST_LCTF_WAVELENGTH_NM)
            with self.subTest(modelBand=modelBand + 1, wavelength=modelWavelength):
                self.assertEqual(self.LCTF_WAVELENGTHS_NM[sources[modelBand]], expected)
        used = set(sources)
        self.assertEqual(
            [self.LCTF_WAVELENGTHS_NM[index] for index in range(len(self.LCTF_WAVELENGTHS_NM))
             if index not in used],
            list(range(905, 1001, 5)),
            "Exactly 905-1000 nm are dropped",
        )

    def test_bandMappingRefusesACubeOffTheLctfGrid(self) -> None:
        """The mapping is defined for the LCTF grid only; anything else is refused."""
        inputModule = self._helperModule("SLIAFlowUc1Input")
        calibratedModule = self._helperModule("SLIAFlowCalibratedCube")
        oneOff = list(self.LCTF_WAVELENGTHS_NM)
        oneOff[40] += 1
        grids = {
            "the HSI 440-900 nm grid": tuple(range(440, 901, 5)),
            "460-900 nm only": tuple(range(460, 901, 5)),
            "shifted by 5 nm": tuple(range(465, 1006, 5)),
            "one band 1 nm off": tuple(oneOff),
        }
        for label, wavelengths in grids.items():
            with self.subTest(grid=label):
                with self.assertRaises(inputModule.BandMappingError) as raised:
                    inputModule.modelBandSources(tuple(float(value) for value in wavelengths),
                                                 "cube.hdr")
                self.assertIsInstance(raised.exception, calibratedModule.CalibratedCubeError)
                self.assertIn("cube.hdr", str(raised.exception))
                self.assertIn("460", str(raised.exception))

    def test_uc1InputIsTheMappedCubeWrittenOutsideInput(self) -> None:
        """UC1 reads the mapped cube from the build, and input/ is left as it was.

        The oracle is the fixture's own values taken at the ADR-0004 source
        bands: raw.dat must be exactly those bytes, band after band, and raw.hdr
        must describe a 93-band float32 cube UC1 reads as calibrated.
        """
        cubeModule = self._helperModule("SLIAFlowCube")

        def snapshot(folder):
            return sorted((str(path.relative_to(folder)), path.stat().st_size,
                           path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else b"")
                          for path in folder.rglob("*"))

        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)
            inputFolder = root / "input"
            before = snapshot(inputFolder)
            run, case, build, processes, results = self._startRun(fixture)
            self.assertEqual(case.folder, fixture["runFolder"].resolve())
            run.start()
            try:
                self.assertEqual(processes[0].arguments, [str(fixture["runFolder"].resolve())])
                values = fixture["calibratedValues"]
                sourceBands = [self.LCTF_WAVELENGTHS_NM.index(
                    max(wavelength, self.LOWEST_LCTF_WAVELENGTH_NM))
                    for wavelength in self.MODEL_WAVELENGTHS_NM]
                expected = np.ascontiguousarray(values[sourceBands]).astype("<f4").tobytes()
                written = (fixture["runFolder"] / "raw.dat").read_bytes()
                self.assertEqual(len(written), len(expected))
                self.assertEqual(written, expected, "raw.dat is not the mapped cube")

                header = cubeModule.parseEnviHeader(
                    (fixture["runFolder"] / "raw.hdr").read_text(encoding="ascii"))
                self.assertEqual(
                    {key: header.get(key) for key in ("samples", "lines", "bands", "data type",
                                                      "interleave", "byte order",
                                                      "header offset")},
                    {"samples": "4", "lines": "3", "bands": "93", "data type": "4",
                     "interleave": "bsq", "byte order": "0", "header offset": "0"},
                )
            finally:
                run.cancel()
            self.assertEqual(snapshot(inputFolder), before, "Something was written into input/")

    def test_captureRunsUc1OnTheConfiguredCalibratedCube(self) -> None:
        """Every Capture runs UC1 on the configured calibrated cube, and no other.

        The cube is the one the HS Cube panel shows (ADR-0004 decision 1),
        handed to UC1 as the mapped copy in the staged build's input folder.
        With nothing chosen it is S-N-002-04, in the nested folder IUMA
        delivers (ADR-0006, SLIA-040 owner decision 1).
        """
        with self._captureSession() as session:
            widget = session["widget"]
            root = session["root"]
            self.assertEqual(widget.logic.calibratedCubeHeader,
                             root / "input" / self.DEFAULT_CAPTURE_ID / self.DEFAULT_CAPTURE_ID
                             / f"{self.CALIBRATED_CUBE_STEM}.hdr")
            other, _values = self._writeFixtureCalibratedCube(root / "input" / "other-cube")
            self._startFakeCamera(session)
            expectedFolders = [session["runFolder"]] * 2 + [
                root / self.UC1_INPUT_RELATIVE_PATH / "other-cube"] * 2
            for index, expectedFolder in enumerate(expectedFolders):
                if index == 2:
                    widget.logic.calibratedCubeHeader = other
                self._showFrame(session, 40)
                widget._onCaptureClicked()
                case, _ = self._finishCapture(session)
                self.assertEqual(case.folder, expectedFolder.resolve())
                self.assertEqual(session["processes"][-1].arguments,
                                 [str(expectedFolder.resolve())])
                self.assertTrue((expectedFolder / "raw.dat").is_file())
            self.assertEqual(len(session["processes"]), 4)

    def test_configuredCubeIsRefusedWithItsReason(self) -> None:
        """A cube UC1 cannot run on is refused before anything is frozen, saved or started.

        SLIA-040 scripted run of 2026-10-08: only a missing capture was checked
        before freezing, so a non-ASCII ID froze LiveView, saved a snapshot and
        ran UC2 before UC1 refused it, and a bad cube saved a snapshot. Project
        audit of 2026-10-09: a data file that could not be read once the cube
        was loaded escaped the check as a raw OSError.
        """
        with self._captureSession(uc2=True) as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            root = session["root"]
            configured = session["calibratedHeader"]
            offGrid, _values = self._writeFixtureCalibratedCube(
                root / "input" / "off-grid", wavelengths=tuple(range(440, 901, 5)))
            nonAscii, _values = self._writeFixtureCalibratedCube(
                root / "input" / "Z-ñandú-002-04")
            # UC1 keeps at most 127 characters of build/uc1/UC1/input/<ID>/raw.dat.
            uc1TooLong, _values = self._writeFixtureCalibratedCube(
                root / "input" / ("L-" + "x" * 100))
            missing = root / "input" / "absent" / f"{self.CALIBRATED_CUBE_STEM}.hdr"
            unreadable, _values = self._writeFixtureCalibratedCube(root / "input" / "unreadable")
            loadConfigured = widget.logic.loadConfiguredCalibratedCube

            def loadThenLoseTheData():
                # As when the data file is removed or locked between the
                # check's reads of the cube.
                cube = loadConfigured()
                if cube.headerPath == unreadable.resolve():
                    cube.dataPath.unlink()
                return cube

            def loseTheDataOnceLoaded():
                widget.logic.loadConfiguredCalibratedCube = loadThenLoseTheData
                # The logic outlives this test.
                self.addCleanup(vars(widget.logic).pop, "loadConfiguredCalibratedCube", None)

            for label, prepare, header, reason in (
                ("missing", lambda: None, missing, "is missing"),
                ("off the LCTF grid", lambda: None, offGrid, "460"),
                ("name not ASCII", lambda: None, nonAscii, "ASCII"),
                ("UC1 path too long", lambda: None, uc1TooLong, "at most 127"),
                ("inconsistent",
                 lambda: configured.with_suffix(".dat").write_bytes(b"\0" * 10),
                 configured, "is 10 bytes"),
                ("unreadable once loaded", loseTheDataOnceLoaded, unreadable,
                 "could not be read"),
            ):
                with self.subTest(defect=label):
                    prepare()
                    widget.logic.calibratedCubeHeader = header
                    self._showFrame(session, 50)
                    widget._onCaptureClicked()
                    status = widget.ui.statusLabel.text
                    self.assertIn(str(header), status)
                    self.assertIn(reason, status)
                    self.assertEqual(session["processes"], [],
                                     "UC1 or UC2 started on a refused cube")
                    self.assertIsNone(widget.logic.currentRun)
                    self.assertIsNone(widget.logic.currentUc2Run)
                    self.assertFalse(widget.captureInProgress)
                    self.assertFalse(widget.liveViewFrozen, "LiveView stayed frozen")
                    self.assertEqual(list(session["captures"].glob("*.png")), [],
                                     "A snapshot was saved for a refused cube")

    def test_runEnvironmentChangeRestoresTheDefaultCube(self) -> None:
        """A cube or capture chosen in one run environment does not carry into the next.

        The default is S-N-002-04's header, in the nested folder when there is
        one (ADR-0006 decision 1).
        """
        logic = SLIAFlowLogic()
        header = f"{self.CALIBRATED_CUBE_STEM}.hdr"
        with self._fixtureDirectory() as first, self._fixtureDirectory() as second:
            nested = second / "input" / self.DEFAULT_CAPTURE_ID / self.DEFAULT_CAPTURE_ID / header
            nested.parent.mkdir(parents=True)
            nested.write_text("test fixture\n", encoding="ascii")
            try:
                logic.setRunEnvironment(repositoryRoot=first)
                logic.calibratedCubeHeader = first / "input" / "elsewhere" / "cube.hdr"
                logic.captureId = "S-N-007-03"
                logic.setRunEnvironment(repositoryRoot=second)
                self.assertEqual(logic.captureId, self.DEFAULT_CAPTURE_ID)
                self.assertEqual(logic.calibratedCubeHeader, nested)
                logic.calibratedCubeHeader = second / "input" / "elsewhere" / "cube.hdr"
                logic.captureId = "S-N-007-03"
                logic.setRunEnvironment()
                self.assertEqual(logic.captureId, self.DEFAULT_CAPTURE_ID)
                self.assertIn(logic.calibratedCubeHeader, (
                    logic.repositoryRoot / "input" / self.DEFAULT_CAPTURE_ID / header,
                    logic.repositoryRoot / "input" / self.DEFAULT_CAPTURE_ID
                    / self.DEFAULT_CAPTURE_ID / header,
                ))
            finally:
                logic.calibratedCubeHeader = None
                logic.setRunEnvironment()

    # --- The captures under input/ (SLIA-040, ADR-0006) -------------------

    # ADR-0006 decision 1 and SLIA-040 owner decision 1: the capture every
    # session starts on, the cube that was 002-04.
    DEFAULT_CAPTURE_ID = "S-N-002-04"
    # SLIA-040 requirement 3: how a chosen capture that is gone is listed.
    NOT_FOUND_SUFFIX = " (not found)"

    @staticmethod
    def _comboTexts(selector) -> list:
        return [selector.itemText(index) for index in range(selector.count)]

    def _addCapture(self, root: Path, captureId: str, **cubeOptions):
        """A placeholder capture in the nested layout IUMA delivers: input/<ID>/<ID>/."""
        return self._writeFixtureCalibratedCube(root / "input" / captureId / captureId,
                                                **cubeOptions)

    def test_capturesAreFoundInInput(self) -> None:
        """A capture is a folder of input/ holding the calibrated header, directly or nested.

        ADR-0006 decision 1, restated: the header in the folder itself, or in
        one nested folder of the same name. Nothing else is a capture, the list
        is in ID order, and input/ is only read.
        """
        captures = self._helperModule("SLIAFlowCaptures")
        header = f"{self.CALIBRATED_CUBE_STEM}.hdr"
        self.assertEqual(captures.DEFAULT_CAPTURE_ID, self.DEFAULT_CAPTURE_ID)
        with self._fixtureDirectory() as root:
            inputRoot = root / "input"
            self.assertEqual(tuple(captures.findCaptures(inputRoot)), (),
                             "A missing input/ is not an error, and holds no capture")
            expected = {
                "S-N-007-03": inputRoot / "S-N-007-03" / "S-N-007-03" / header,
                "S-N-002-01": inputRoot / "S-N-002-01" / "S-N-002-01" / header,
                "flat-capture": inputRoot / "flat-capture" / header,
            }
            notCaptures = (
                inputRoot / "other-name" / "nested" / header,
                inputRoot / "no-header" / "raw_data.hdr",
                inputRoot / "too-deep" / "too-deep" / "too-deep" / header,
                inputRoot / header,
                inputRoot / "README.txt",
            )
            for path in (*expected.values(), *notCaptures):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("test fixture\n", encoding="ascii")
            before = sorted((str(path), path.stat().st_mtime_ns) for path in inputRoot.rglob("*"))

            found = captures.findCaptures(inputRoot)
            self.assertEqual([capture.id for capture in found],
                             ["S-N-002-01", "S-N-007-03", "flat-capture"])
            for capture in found:
                with self.subTest(capture=capture.id):
                    self.assertEqual(capture.headerPath, expected[capture.id])
                    self.assertEqual(captures.captureHeader(inputRoot, capture.id),
                                     expected[capture.id])
            self.assertEqual(captures.captureHeader(inputRoot, "absent"),
                             inputRoot / "absent" / header,
                             "A capture that is not there has the header it would have")
            self.assertEqual(
                sorted((str(path), path.stat().st_mtime_ns) for path in inputRoot.rglob("*")),
                before, "Finding captures changed input/")

    def test_linkedCaptureRunsUnderItsOwnId(self) -> None:
        """A capture folder that links to a folder of another name runs under the capture's ID.

        Review of 2026-10-08, failure 1: the cube's paths are resolved, so the
        re-read before each run found the target folder's name and refused UC1
        and UC2 as "changed on disk" when nothing had changed.
        """
        # A directory junction needs no privilege, unlike a symbolic link.
        import _winapi

        captures = self._helperModule("SLIAFlowCaptures")
        calibratedModule = self._helperModule("SLIAFlowCalibratedCube")
        inputModule = self._helperModule("SLIAFlowUc1Input")
        with self._fixtureDirectory() as root:
            fixture = self._uc2Fixture(root)
            target = root / "elsewhere" / "kept-under-another-name"
            self._writeFixtureCalibratedCube(target)
            _winapi.CreateJunction(str(target), str(root / "input" / "S-N-008-01"))
            header = captures.captureHeader(root / "input", "S-N-008-01")
            self.assertEqual(calibratedModule.loadCalibratedCube(header).name, "S-N-008-01")

            run, case, _build, processes, _results = self._startRun(fixture, header)
            self.assertEqual(case.name, "S-N-008-01")
            inputModule.assertUc1InputUnchanged(case)
            run.start()
            try:
                self.assertEqual(len(processes), 1, "UC1 was not started on the linked capture")
            finally:
                run.cancel()

            run, cube, build, processes, _results = self._startUc2Run(fixture, header)
            self.assertEqual(cube.name, "S-N-008-01")
            run.start()
            try:
                self.assertEqual(len(processes), 1, "UC2 was not started on the linked capture")
                # UC2 names its map after the folder it is given (scripted run
                # of 2026-10-08: it wrote one name and SLIAFlow looked for another).
                given = Path(processes[0].arguments[0]).name
                self.assertEqual(build.outputPath(cube).name, f"{given}-BVMap.png")
            finally:
                run.cancel()

    def test_captureWithANonAsciiIdIsRefusedWithItsReason(self) -> None:
        """A capture ID with other than ASCII characters is refused before anything is written.

        Review of 2026-10-08, failure 2: UC1's header and the paths UC1 and UC2
        are given are built from the ID, and writing the header raised a raw
        codec error after the capture had started.
        """
        calibratedModule = self._helperModule("SLIAFlowCalibratedCube")
        captureId = "Z-ñandú-002-04"
        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)
            header, _values = self._writeFixtureCalibratedCube(root / "input" / captureId)
            self.assertEqual(calibratedModule.loadCalibratedCube(header).name, captureId,
                             "The HS Cube panel shows the cube; only running it is refused")
            with self.assertRaises(calibratedModule.CalibratedCubeError) as raised:
                self._describeUc1Input(header, fixture["buildRoot"])
            self.assertIn(captureId, str(raised.exception))
            self.assertIn("ASCII", str(raised.exception))
            self.assertFalse((root / self.UC1_INPUT_RELATIVE_PATH / captureId).exists(),
                             "Something was written for UC1")

    def test_cubeUnreadableOnceLoadedIsRefusedWithItsReason(self) -> None:
        """A cube file that cannot be read after the cube was loaded is refused, saying why.

        Project audit of 2026-10-09: describing UC1's input reads the cube's
        files once more, for their stamps. A file removed or locked between
        the two reads raised a raw OSError, which Capture's check before
        freezing does not catch.
        """
        calibratedModule = self._helperModule("SLIAFlowCalibratedCube")
        inputModule = self._helperModule("SLIAFlowUc1Input")
        uc1Run = self._helperModule("SLIAFlowUc1Run")
        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)
            cube = calibratedModule.loadCalibratedCube(fixture["calibratedHeader"])
            cube.dataPath.unlink()
            with self.assertRaises(calibratedModule.CalibratedCubeError) as raised:
                inputModule.describeUc1Input(cube, uc1Run.Uc1Build(fixture["buildRoot"])
                                             .inputDirectory)
            self.assertIn(f"{cube.dataPath.name} could not be read", str(raised.exception))
            self.assertFalse(fixture["runFolder"].exists(), "Something was written for UC1")

    def test_captureOnALongPathIsListedAndRefusedWithItsReason(self) -> None:
        """A capture whose header path passes Windows' 259 characters is listed, then refused.

        Review of 2026-10-08, minor failure: Slicer's Python is not long-path
        aware, so it left such a capture out of the list without a word, while
        check-captures.py listed and ran it.
        """
        import os
        import shutil

        captures = self._helperModule("SLIAFlowCaptures")
        calibratedModule = self._helperModule("SLIAFlowCalibratedCube")
        with self._fixtureDirectory() as root:
            inputRoot = root / "input"
            # The nested header passes 259 characters; the capture's folder does not.
            captureId = "L-" + "x" * ((260 - len(str(inputRoot))) // 2)
            folder = inputRoot / captureId
            # The extended-length prefix lets this Python write past the limit.
            extended = Path("\\\\?\\" + os.path.abspath(folder))
            try:
                self._writeFixtureCalibratedCube(extended / captureId)
                header = captures.captureHeader(inputRoot, captureId)
                self.assertGreaterEqual(len(str(header)), 260)
                self.assertIn(captureId, [capture.id for capture in captures.findCaptures(inputRoot)])
                with self.assertRaises(calibratedModule.CalibratedCubeError) as raised:
                    calibratedModule.loadCalibratedCube(header)
                self.assertIn("259", str(raised.exception))
                self.assertIn(str(len(str(header))), str(raised.exception))
            finally:
                shutil.rmtree(extended, ignore_errors=True)

    def test_chosenCaptureIsTheCubeCaptureUses(self) -> None:
        """The capture chosen under Recorded capture is the one HS Cube, UC1 and UC2 get.

        The list starts on S-N-002-04 (SLIA-040 owner decision 1); the chosen
        capture's ID is what the provenance and the status lines name.
        """
        with self._captureSession(uc2=True) as session:
            widget = session["widget"]
            otherId = "S-N-005-01"
            otherHeader, otherValues = self._addCapture(session["root"], otherId,
                                                        samples=6, lines=2)
            widget.ui.captureRefreshButton.click()
            selector = widget.ui.captureSelector
            self.assertEqual(self._comboTexts(selector), [self.DEFAULT_CAPTURE_ID, otherId])
            self.assertEqual(selector.currentText, self.DEFAULT_CAPTURE_ID)
            self.assertEqual(widget.logic.captureId, self.DEFAULT_CAPTURE_ID)

            selector.setCurrentIndex(selector.findText(otherId))
            self.assertEqual(widget.logic.captureId, otherId)
            self._startFakeCamera(session)
            self._showFrame(session, 40)
            widget._onCaptureClicked()

            case = widget.logic.currentRun.case
            self.assertEqual(case.name, otherId)
            self.assertEqual(case.cube.headerPath, otherHeader.resolve())
            self.assertEqual(widget.logic.currentUc2Run.cube.headerPath, otherHeader.resolve())
            cubeNode = widget.logic.cubeNode()
            np.testing.assert_array_equal(np.array(slicer.util.arrayFromVolume(cubeNode)),
                                          otherValues)
            otherDetail = (f"recorded IUMA LCTF capture {otherId}, calibrated by IUMA "
                           "(simulated acquisition)")
            self.assertEqual(cubeNode.GetAttribute("SLIAFlow.RecordedCase"), otherId)
            self.assertEqual(cubeNode.GetAttribute("SLIAFlow.SimulationDetail"), otherDetail)

            self._finishUc2(session, seed=1)
            self._finishCapture(session, seed=2)
            result = widget.logic.outputNode("imageRGB.bmp")
            self.assertEqual(result.GetAttribute("SLIAFlow.RecordedCase"), otherId)
            self.assertEqual(result.GetAttribute("SLIAFlow.SimulationDetail"),
                             f"real UC1 pipeline, {otherDetail}")
            self.assertEqual(widget.logic.vascularMapNode().GetAttribute("SLIAFlow.RecordedCase"),
                             otherId)
            for label in (widget.ui.resultStatusLabel, widget.ui.vascularStatusLabel):
                with self.subTest(label=label.objectName):
                    self.assertIn(otherId, label.text)
                    self.assertNotIn(self.DEFAULT_CAPTURE_ID, label.text)

    def test_captureListRefreshesAndKeepsAMissingChoice(self) -> None:
        """Refresh and entering the module read input/ again; a vanished choice stays shown.

        Capture on a chosen capture that is no longer there is refused with the
        missing header named, before LiveView is frozen or a snapshot saved.
        """
        import shutil

        with self._captureSession() as session:
            widget = session["widget"]
            root = session["root"]
            selector = widget.ui.captureSelector
            widget.ui.captureRefreshButton.click()
            self.assertEqual(self._comboTexts(selector), [self.DEFAULT_CAPTURE_ID])

            addedId = "S-N-007-03"
            self._addCapture(root, addedId)
            widget.ui.captureRefreshButton.click()
            self.assertEqual(self._comboTexts(selector), [self.DEFAULT_CAPTURE_ID, addedId])

            enteredId = "S-N-007-02"
            self._addCapture(root, enteredId)
            try:
                widget.enter()
                self.assertEqual(self._comboTexts(selector),
                                 [self.DEFAULT_CAPTURE_ID, enteredId, addedId])
            finally:
                widget._deactivatePresentation(restore=True)

            selector.setCurrentIndex(selector.findText(addedId))
            shutil.rmtree(root / "input" / addedId)
            widget.ui.captureRefreshButton.click()
            self.assertEqual(self._comboTexts(selector),
                             [self.DEFAULT_CAPTURE_ID, enteredId, addedId + self.NOT_FOUND_SUFFIX])
            self.assertEqual(selector.currentText, addedId + self.NOT_FOUND_SUFFIX)
            self.assertEqual(widget.logic.captureId, addedId)

            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            status = widget.ui.statusLabel.text
            self.assertIn(str(root / "input" / addedId), status)
            self.assertIn("is missing", status)
            self.assertFalse(widget.captureInProgress)
            self.assertFalse(widget.liveViewFrozen, "LiveView was frozen for a missing capture")
            self.assertEqual(session["processes"], [])
            self.assertEqual(list(session["captures"].glob("*.png")), [],
                             "A snapshot was saved for a missing capture")

    def test_captureRowFollowsCubeSourceAndCapture(self) -> None:
        """Recorded capture is only offered while it is what the next Capture reads."""
        with self._captureSession() as session:
            widget = session["widget"]
            controls = (widget.ui.captureSelector, widget.ui.captureRefreshButton)

            def assertEnabled(expected, message):
                for control in controls:
                    with self.subTest(control=control.objectName, message=message):
                        self.assertEqual(control.enabled, expected, message)

            assertEnabled(True, "Disabled with Cube on disk")
            widget._parameterNode.cubeSource = self.CUBE_SOURCE_APP
            assertEnabled(False, "Enabled while Cube source is the app")
            widget._parameterNode.cubeSource = self.CUBE_SOURCE_DISK
            assertEnabled(True, "Disabled again after returning to Cube on disk")

            self._startFakeCamera(session)
            self._showFrame(session, 20)
            widget._onCaptureClicked()
            self.assertTrue(widget.captureInProgress)
            assertEnabled(False, "Enabled while a capture runs")
            self._finishCapture(session)
            self.assertFalse(widget.captureInProgress)
            assertEnabled(True, "Disabled after the capture ended")

    def test_captureListShowsTheCaptureCaptureReads(self) -> None:
        """The list shows the capture the next Capture reads, however it was chosen.

        A capture chosen from Python moves the list too, so it never names one
        capture while Capture reads another (SLIA-040 review finding 5).
        """
        with self._captureSession() as session:
            widget = session["widget"]
            selector = widget.ui.captureSelector
            otherId = "S-N-005-01"
            self._addCapture(session["root"], otherId)

            widget.logic.captureId = otherId
            self.assertEqual(selector.currentText, otherId)
            self.assertEqual(self._comboTexts(selector), [self.DEFAULT_CAPTURE_ID, otherId],
                             "A capture added since the list was read is not listed")
            missingId = "S-N-009-09"
            widget.logic.captureId = missingId
            self.assertEqual(selector.currentText, missingId + self.NOT_FOUND_SUFFIX)
            widget.logic.captureId = self.DEFAULT_CAPTURE_ID
            self.assertEqual(selector.currentText, self.DEFAULT_CAPTURE_ID)
            self.assertEqual(self._comboTexts(selector), [self.DEFAULT_CAPTURE_ID, otherId])

            selector.setCurrentIndex(selector.findText(otherId))
            self.assertEqual(widget.logic.captureId, otherId)
            self.assertEqual(selector.currentText, otherId)

    def test_chosenCaptureIsNotSavedInTheScene(self) -> None:
        """A saved scene does not carry the chosen capture into another session.

        SLIA-040 owner decision 1: every session starts on S-N-002-04. The
        choice lives only as long as the module's logic, so the scene, which
        a session can save and another load, never names it (SLIA-040 review
        finding 4).
        """
        with self._captureSession() as session:
            widget = session["widget"]
            selector = widget.ui.captureSelector
            otherId = "S-N-007-03"
            self._addCapture(session["root"], otherId)
            widget.ui.captureRefreshButton.click()
            selector.setCurrentIndex(selector.findText(otherId))
            self.assertEqual(widget.logic.captureId, otherId)

            scene = slicer.mrmlScene
            scene.SetSaveToXMLString(1)
            try:
                scene.Commit()
                saved = scene.GetSceneXMLString()
            finally:
                scene.SetSaveToXMLString(0)
            self.assertIn(widget._parameterNode.parameterNode.GetID(), saved,
                          "The parameter node was not saved, so the check proves nothing")
            self.assertNotIn(otherId, saved)
            self.assertEqual(SLIAFlowLogic().captureId, self.DEFAULT_CAPTURE_ID)

    def test_captureRunsOnACubeWithPaddedRows(self) -> None:
        """A whole Capture on a 5 x 3 cube keeps 5 samples by 3 lines everywhere.

        Five samples need one padding byte per BMP row, as IUMA's 1301 do, and
        lines and samples differ, so a transposed axis cannot pass. The
        expected shapes are the fixture's own.
        """
        cubeModule = self._helperModule("SLIAFlowCube")
        samples, lines = 5, 3
        with self._captureSession(uc2=True) as session:
            widget = session["widget"]
            captureId = "S-N-005-02"
            _header, values = self._addCapture(session["root"], captureId,
                                               samples=samples, lines=lines)
            widget.logic.captureId = captureId
            self._startFakeCamera(session)
            self._showFrame(session, 60)
            widget._onCaptureClicked()

            case = widget.logic.currentRun.case
            self.assertEqual((case.name, case.samples, case.lines), (captureId, samples, lines))
            mapped = cubeModule.parseEnviHeader(
                (case.folder / "raw.hdr").read_text(encoding="ascii"))
            self.assertEqual((mapped["samples"], mapped["lines"]), (str(samples), str(lines)))

            cubeNode = widget.logic.cubeNode()
            cube = np.array(slicer.util.arrayFromVolume(cubeNode))
            self.assertEqual(cube.shape, (len(self.LCTF_WAVELENGTHS_NM), lines, samples))
            np.testing.assert_array_equal(cube, values)
            preview = widget.logic.acceptColourPreview(cubeNode)
            self.assertEqual(slicer.util.arrayFromVolume(preview).shape, (1, lines, samples, 3))
            _wavelengths, spectrum = widget.logic.pixelSpectrum(cubeNode, samples - 1, lines - 1)
            np.testing.assert_array_equal(spectrum, values[:, lines - 1, samples - 1])

            vascular = self._finishUc2(session, seed=4)
            np.testing.assert_array_equal(
                slicer.util.arrayFromVolume(widget.logic.vascularMapNode()),
                vascular[np.newaxis, ...])
            _case, images = self._finishCapture(session, seed=5)
            for fileName in self.UC1_OUTPUT_FILE_NAMES:
                with self.subTest(output=fileName):
                    node = widget.logic.outputNode(fileName)
                    self.assertIsNotNone(node, "The 5 x 3 result was not shown")
                    np.testing.assert_array_equal(slicer.util.arrayFromVolume(node),
                                                  images[fileName][np.newaxis, ...])

    def test_cubeRefusalReasonsAreTranslated(self) -> None:
        """The reason a cube is refused is translated, not only the sentence around it.

        The status bar shows the reason after the translated "The configured
        cube ... cannot be used" prefix, so an untranslated reason would still
        reach the operator in English. Every refusal the modules raise is
        checked in the source, and a sample of them is checked at run time.
        """
        import ast
        from unittest import mock

        import slicer.i18n

        marker = "[translated] "

        def translate(context, text):
            return marker + text

        calibratedModule = self._helperModule("SLIAFlowCalibratedCube")
        inputModule = self._helperModule("SLIAFlowUc1Input")
        for module, errorNames in ((calibratedModule, ("CalibratedCubeError",)),
                                   (inputModule, ("BandMappingError", "CalibratedCubeError"))):
            with self.subTest(module=module.__name__):
                tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
                raises, untranslated = 0, []
                for node in ast.walk(tree):
                    if not (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)
                            and getattr(node.exc.func, "id", None) in errorNames):
                        continue
                    raises += 1
                    message = node.exc.args[0] if node.exc.args else None
                    if (isinstance(message, ast.Call) and isinstance(message.func, ast.Attribute)
                            and message.func.attr == "format"):
                        message = message.func.value
                    if not (isinstance(message, ast.Call)
                            and getattr(message.func, "id", None) == "_"):
                        untranslated.append(node.lineno)
                self.assertGreater(raises, 0)
                self.assertEqual(untranslated, [],
                                 "Refusals raised without _() at these lines")

        messages = {}
        with mock.patch.object(slicer.i18n, "translate", translate), \
                self._fixtureDirectory() as root:
            for name, options in (("calibrated uint16", dict(dataType=12)),
                                  ("calibrated short", dict(dataBytes=10)),
                                  ("calibrated no wavelengths", dict(wavelengths=None, bands=109))):
                header, _values = self._writeFixtureCalibratedCube(root / name, **options)
                with self.assertRaises(calibratedModule.CalibratedCubeError) as raised:
                    calibratedModule.loadCalibratedCube(header)
                messages[name] = str(raised.exception)

            header, _values = self._writeFixtureCalibratedCube(
                root / "off-grid", wavelengths=tuple(range(440, 901, 5)))
            with self.assertRaises(inputModule.BandMappingError) as raised:
                self._describeUc1Input(header, root / "build")
            messages["off the LCTF grid"] = str(raised.exception)

            header, _values = self._writeFixtureCalibratedCube(root / "changed")
            case = self._describeUc1Input(header, root / "build")
            self._writeFixtureCalibratedCube(root / "changed", samples=5)
            with self.assertRaises(calibratedModule.CalibratedCubeError) as raised:
                inputModule.assertUc1InputUnchanged(case)
            messages["changed on disk"] = str(raised.exception)

        for label, message in messages.items():
            with self.subTest(refusal=label):
                self.assertTrue(message.startswith(marker), f"Not translated: {message!r}")

    # --- UC1 run ----------------------------------------------------------

    def test_repositoryRootIsFoundFromModuleLocation(self) -> None:
        uc1Run = self._helperModule("SLIAFlowUc1Run")
        moduleFile = Path(uc1Run.__file__).resolve()
        root = uc1Run.findRepositoryRoot(moduleFile)
        self.assertTrue((root / "AGENTS.md").is_file())
        self.assertTrue((root / "extensions" / "SLIAFlow").is_dir())
        self.assertIn(root, moduleFile.parents)
        self.assertNotEqual(
            root, Path(slicer.app.applicationDirPath()).resolve(),
            "The root must come from the module location, not the application directory",
        )

        with self._fixtureDirectory() as fixtureRoot:
            fixture = self._makeFixtureRepository(fixtureRoot, cube=False)
            nested = fixtureRoot / "build" / "SLIAFlow" / "lib" / "qt-scripted-modules" / "SLIAFlowLib"
            nested.mkdir(parents=True)
            # Resolved on both sides: the temporary folder may be an 8.3 short path.
            self.assertEqual(uc1Run.findRepositoryRoot(nested / "SLIAFlowUc1Run.py"),
                             fixture["root"].resolve())
            (fixtureRoot / "AGENTS.md").unlink()
            with self.assertRaises(uc1Run.Uc1RunError):
                uc1Run.findRepositoryRoot(nested / "SLIAFlowUc1Run.py")

    def test_uc1RunUsesProgramArgumentAndWorkingDirectory(self) -> None:
        uc1Run = self._helperModule("SLIAFlowUc1Run")
        self.assertEqual(uc1Run.RUN_TIMEOUT_SEC, self.UC1_RUN_TIMEOUT_SEC)
        self.assertEqual(tuple(uc1Run.OUTPUT_FILE_NAMES), self.UC1_OUTPUT_FILE_NAMES)
        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)
            leftover = fixture["source"] / "output" / self.CALIBRATED_CUBE_NAME / "pca.bmp"
            leftover.parent.mkdir(parents=True)
            leftover.write_bytes(b"left by an earlier run")
            (fixture["source"] / "output" / "rgb").rmdir()

            run, case, build, processes, results = self._startRun(fixture)
            run.start()
            try:
                self.assertEqual(len(processes), 1)
                process = processes[0]
                self.assertTrue(process.started)
                self.assertEqual(Path(process.program), fixture["executable"])
                self.assertEqual(process.arguments, [str(case.folder)])
                self.assertEqual(Path(process.workingDirectory), fixture["source"])
                for shell in ("cmd", "powershell", "pwsh", "bash", "/c"):
                    self.assertNotIn(shell, str(process.program).lower())
                # SLIA-042: UC1 sees only the GPU the build was checked and
                # measured on, whatever CUDA would pick by itself.
                self.assertIsNotNone(process.environment, "UC1 was not pinned to the build's GPU")
                self.assertEqual(process.environment.value("CUDA_VISIBLE_DEVICES"),
                                 self.UC1_FIXTURE_DEVICE)
                self.assertTrue(process.environment.contains("PATH"),
                                "UC1's environment lost the rest of Slicer's")
                self.assertTrue(fixture["lock"].is_file(), "The lock is not held during the run")
                self.assertTrue((fixture["source"] / "output" / "rgb").is_dir())
                self.assertFalse(leftover.exists(), "A previous run's output was not cleared")
                self.assertTrue(run.running)
            finally:
                run.cancel()
            self.assertFalse(fixture["lock"].exists())

    def test_uc1PreRunChecksRefuseBeforeStarting(self) -> None:
        uc1Run = self._helperModule("SLIAFlowUc1Run")
        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)

            def refused(expectedFragment, header=None):
                case = self._describeUc1Input(header or fixture["calibratedHeader"],
                                              fixture["buildRoot"])
                factory, processes = self._fakeProcessFactory()
                run = uc1Run.Uc1Run(uc1Run.Uc1Build(fixture["buildRoot"]), case, lambda result: None,
                                    processFactory=factory)
                with self.assertRaises(uc1Run.Uc1RunError) as raised:
                    run.start()
                self.assertIn(expectedFragment, str(raised.exception))
                self.assertEqual(processes, [], "A process was created for a refused run")
                self.assertFalse(fixture["lock"].exists(), "A refused run left the lock behind")

            with self.subTest(defect="missing executable"):
                fixture["executable"].rename(fixture["executable"].with_suffix(".off"))
                refused("build-uc1.ps1")
                fixture["executable"].with_suffix(".off").rename(fixture["executable"])

            with self.subTest(defect="damaged model"):
                weights = fixture["buildRoot"] / "svm_model" / "w_vector.bin"
                weights.write_bytes(b"\0" * 10)
                refused("w_vector.bin")
                weights.write_bytes(b"\0" * self.UC1_MODEL_FILE_SIZES["w_vector.bin"])

            with self.subTest(defect="input path too long"):
                # The run folder is named after the cube, so a long cube name
                # makes the path UC1 is given too long for its buffers.
                header, _values = self._writeFixtureCalibratedCube(root / "input" / ("c" * 90))
                refused("128", header=header)
                self.assertFalse((root / self.UC1_INPUT_RELATIVE_PATH / ("c" * 90)).exists(),
                                 "The cube was written for a run that was refused")

            # SLIA-042: a run started by any route is held to the measured size.
            with self.subTest(defect="cube over the measured size"), \
                    self._uc1SizeLimitBelow(self.FIXTURE_CUBE_PIXELS):
                refused(f"{self.FIXTURE_CUBE_PIXELS - 1} pixels")

            with self.subTest(defect="build without an identity"):
                identity = fixture["buildRoot"] / self.UC1_BUILD_IDENTITY_FILE_NAME
                saved = identity.read_bytes()
                identity.unlink()
                refused(self.UC1_BUILD_IDENTITY_FILE_NAME)
                identity.write_bytes(saved)

            # The identity names the measured build only while the files it
            # was written for are the ones staged.
            for label, path in (("replaced executable", fixture["executable"]),
                                ("changed parameters", fixture["source"] / "parameters.txt")):
                with self.subTest(defect=label):
                    saved = path.read_bytes()
                    path.write_bytes(saved + b"changed\n")
                    refused(path.name)
                    path.write_bytes(saved)

            with self.subTest(defect="identity without a device"):
                saved = identity.read_bytes()
                self._writeFixtureIdentity(fixture["buildRoot"], device="")
                refused("GPU")
                identity.write_bytes(saved)

            with self.subTest(defect="none, after the defects were undone"):
                case = self._describeUc1Input(fixture["calibratedHeader"], fixture["buildRoot"])
                uc1Run.Uc1Build(fixture["buildRoot"]).assertRunnable(case)

    def test_uc1RunRefusesWhileLockIsHeld(self) -> None:
        uc1Run = self._helperModule("SLIAFlowUc1Run")
        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)
            fixture["lock"].write_text("12345\n", encoding="ascii")
            run, case, build, processes, results = self._startRun(fixture)
            with self.assertRaises(uc1Run.Uc1RunError) as raised:
                run.start()
            self.assertIn(uc1Run.LOCK_FILE_NAME, str(raised.exception))
            self.assertEqual(processes, [])
            self.assertTrue(fixture["lock"].is_file(), "SLIAFlow deleted a lock it does not hold")

    def test_lockThatCannotBeWrittenIsNotLeftBehind(self) -> None:
        """A lock this run created but never owned is removed before refusing.

        The caller marks the lock as held only once acquireLock returns, so a
        lock left behind by a failed write would be released by nobody, and
        every later Capture would refuse against a holder that does not exist.
        This is not the stale-lock case, which is deliberately left alone: here
        the holder is known, and it is this process.
        """
        from unittest import mock

        uc1Run = self._helperModule("SLIAFlowUc1Run")
        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)
            build = uc1Run.Uc1Build(fixture["buildRoot"])
            with mock.patch("os.write", side_effect=OSError("no space left on device")), \
                    self.assertRaises(uc1Run.Uc1RunError) as raised:
                build.acquireLock()
            self.assertIn(uc1Run.LOCK_FILE_NAME, str(raised.exception))
            self.assertFalse(fixture["lock"].is_file(),
                             "A lock nothing holds was left in the staged build")
            # The build is still usable: the next run takes the lock normally.
            build.acquireLock()
            self.assertTrue(fixture["lock"].is_file())
            build.releaseLock()

    def test_cubeChangedOnDiskIsRefusedRatherThanRunOn(self) -> None:
        """The cube is re-read immediately before the run, not trusted from Capture.

        Capture describes the configured cube, then the run maps it into the
        build. The cube lies outside the repository and nothing here owns it,
        so it can be edited or truncated in between, with or without changing
        its size. The run is refused rather than run on whatever the file now
        holds: that would stamp the result with a cube the operator never saw
        described.
        """
        from unittest import mock

        uc1Run = self._helperModule("SLIAFlowUc1Run")
        inputModule = self._helperModule("SLIAFlowUc1Input")
        calibratedModule = self._helperModule("SLIAFlowCalibratedCube")
        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)

            # Still a valid cube, but no longer the one that was described.
            run, case, build, processes, results = self._startRun(fixture)
            self._writeFixtureCalibratedCube(fixture["cubeFolder"], samples=6, lines=5)
            with self.assertRaises(uc1Run.Uc1RunError) as raised:
                run.start()
            self.assertIn("changed on disk", str(raised.exception))
            self.assertEqual(processes, [], "UC1 was started on a cube that had changed")
            self.assertFalse(fixture["lock"].is_file(), "A refused run left the build locked")
            self.assertFalse((fixture["runFolder"] / "raw.dat").exists(),
                             "A cube that had changed was written for UC1")

            # A cube that no longer loads at all.
            self._writeFixtureCalibratedCube(fixture["cubeFolder"])
            run, case, build, processes, results = self._startRun(fixture)
            fixture["calibratedHeader"].with_suffix(".dat").write_bytes(b"")
            with self.assertRaises(uc1Run.Uc1RunError) as raised:
                run.start()
            self.assertIn(f"{self.CALIBRATED_CUBE_STEM}.dat", str(raised.exception))
            self.assertEqual(processes, [], "UC1 was started on a truncated cube")
            self.assertFalse(fixture["lock"].is_file(), "A refused run left the build locked")

            # Other values of the same size. The header still describes the
            # file exactly, so only the file's own stamps can tell. The write
            # time is set explicitly: a rewrite within one tick of the file
            # system clock would otherwise keep it, and this test would be
            # timing dependent.
            data = fixture["calibratedHeader"].with_suffix(".dat")
            self._writeFixtureCalibratedCube(fixture["cubeFolder"])
            run, case, build, processes, results = self._startRun(fixture)
            described = data.stat()
            data.write_bytes(bytes(reversed(data.read_bytes())))
            os.utime(data, ns=(described.st_atime_ns, described.st_mtime_ns + 1_000_000_000))
            self.assertEqual(data.stat().st_size, described.st_size)
            with self.assertRaises(uc1Run.Uc1RunError) as raised:
                run.start()
            self.assertIn("changed on disk", str(raised.exception))
            self.assertIn(data.name, str(raised.exception))
            self.assertEqual(processes, [], "UC1 was started on a cube rewritten in place")
            self.assertFalse(fixture["lock"].is_file(), "A refused run left the build locked")

            # Another file of the same size, with the same write time, moved
            # over the cube, as a copy that keeps timestamps leaves it.
            self._writeFixtureCalibratedCube(fixture["cubeFolder"])
            run, case, build, processes, results = self._startRun(fixture)
            described = data.stat()
            replacement = data.with_name("replacement.bin")
            replacement.write_bytes(bytes(reversed(data.read_bytes())))
            os.utime(replacement, ns=(described.st_atime_ns, described.st_mtime_ns))
            os.replace(replacement, data)
            self.assertEqual((data.stat().st_size, data.stat().st_mtime_ns),
                             (described.st_size, described.st_mtime_ns))
            with self.assertRaises(uc1Run.Uc1RunError) as raised:
                run.start()
            self.assertIn("changed on disk", str(raised.exception))
            self.assertEqual(processes, [], "UC1 was started on a cube replaced by another")

            # Written to while it was being copied for UC1: checked again after
            # the copy, and the half-made copy is removed.
            self._writeFixtureCalibratedCube(fixture["cubeFolder"])
            case = self._describeUc1Input(fixture["calibratedHeader"], fixture["buildRoot"])
            realStamps = inputModule.fileStamps
            calls = []

            def stampsThatChangeAfterTheCopy(cube):
                calls.append(cube)
                header, (size, writeTime, fileId) = realStamps(cube)
                if len(calls) > 1:
                    writeTime += 1  # The data file was written to during the copy.
                return header, (size, writeTime, fileId)

            with mock.patch.object(inputModule, "fileStamps", stampsThatChangeAfterTheCopy), \
                    self.assertRaises(calibratedModule.CalibratedCubeError) as raised:
                inputModule.writeUc1Input(case)
            self.assertEqual(len(calls), 2, "The cube was not checked again after the copy")
            self.assertIn("changed on disk", str(raised.exception))
            self.assertEqual(sorted(path.name for path in case.folder.iterdir()), [],
                             "A copy refused after it was made was left for UC1")

            # The cube as described still runs.
            run, case, build, processes, results = self._startRun(fixture)
            run.start()
            try:
                self.assertEqual(len(processes), 1, "UC1 was not started on an unchanged cube")
            finally:
                run.cancel()

    def test_unexpectedValidationFailureStillReportsTheRun(self) -> None:
        """An error the output checks did not foresee still ends the capture.

        The process-finished handler is a Qt slot: an exception raised out of
        it reaches the signal dispatch, which drops it, and the completion
        callback never runs. The module would stay in its capturing state, with
        LiveView frozen and Capture disabled, for the rest of the session. The
        run is reported as failed instead.
        """
        from unittest import mock

        uc1Run = self._helperModule("SLIAFlowUc1Run")
        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)
            run, case, build, processes, results = self._startRun(fixture)
            run.start()
            self._writeUc1Outputs(build.caseOutputDirectory(case.name))
            with mock.patch.object(uc1Run, "collectOutputs",
                                   side_effect=PermissionError("the output folder is denied")):
                processes[0].emitFinished(0)
            self.assertEqual(len(results), 1,
                             "The run was never reported, so Capture stays busy for the session")
            self.assertFalse(results[0].success)
            self.assertIsNone(results[0].outputs)
            self.assertIn("could not be checked", results[0].message)
            self.assertFalse(run.running)
            self.assertFalse(fixture["lock"].is_file(), "The lock outlived the failed run")

    def test_uc1RunFailsOnExitCodeCrashOrPathTooLong(self) -> None:
        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)
            scenarios = {
                "nonzero exit": (lambda process: process.emitFinished(3), ("3",)),
                "crash": (lambda process: process.emitFinished(0, crashed=True), ("crash",)),
                "failed to start": (lambda process: process.emitFailedToStart(), ("start",)),
                "path too long": (
                    lambda process: (process.emitOutput(stderr=b"Path too long\n"),
                                     process.emitFinished(0)),
                    ("Path too long",),
                ),
                # SLIA-042. Patch 0004 prints the line on stderr and exits 1;
                # UC1's own checkCudaError prints on stdout and the run exits 0.
                # Either way the reason is the GPU error, with UC1's line.
                "GPU error, exit 1": (
                    lambda process: (process.emitOutput(stderr=b"Cuda Error: out of memory\n"),
                                     process.emitFinished(1)),
                    ("GPU error", "Cuda Error: out of memory"),
                ),
                "GPU error on stdout, exit 0": (
                    lambda process: (process.emitOutput(
                        stdout=b"Time simulation ---> 1.0 ms\n"
                               b"Cuda Error: an illegal memory access was encountered in line 12 \n"),
                        process.emitFinished(0)),
                    ("GPU error", "Cuda Error: an illegal memory access was encountered in line 12"),
                ),
            }
            for label, (finish, fragments) in scenarios.items():
                with self.subTest(scenario=label):
                    run, case, build, processes, results = self._startRun(fixture)
                    run.start()
                    # Every output is present, fresh and valid, so only the
                    # process outcome can make this run fail.
                    self._writeUc1Outputs(build.caseOutputDirectory(case.name))
                    finish(processes[0])
                    self.assertEqual(len(results), 1)
                    self.assertFalse(results[0].success)
                    for fragment in fragments:
                        self.assertIn(fragment.lower(), results[0].message.lower())
                    self.assertIsNone(results[0].outputs)
                    self.assertFalse(run.running)
                    self.assertFalse(fixture["lock"].exists())

            run, case, build, processes, results = self._startRun(fixture)
            run.start()
            self._writeUc1Outputs(build.caseOutputDirectory(case.name))
            processes[0].emitOutput(stdout=b"Time simulation ---> 1.0 ms\n")
            processes[0].emitFinished(0)
            self.assertTrue(results[0].success, results[0].message)
            self.assertIn("Time simulation", results[0].stdout)

    def test_uc1RunTimesOutAndKillsProcess(self) -> None:
        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)
            run, case, build, processes, results = self._startRun(fixture, timeoutSec=0.05)
            run.start()
            deadline = time.monotonic() + 5.0
            while not results and time.monotonic() < deadline:
                slicer.app.processEvents()
                time.sleep(0.01)
            self.assertEqual(len(results), 1, "The timeout never ended the run")
            self.assertFalse(results[0].success)
            self.assertIn("timed out", results[0].message.lower())
            self.assertTrue(processes[0].killed)
            self.assertIsNotNone(processes[0].waitedMs)
            self.assertFalse(run.running)
            self.assertFalse(fixture["lock"].exists())

    def _slicerPythonOrSkip(self) -> Path:
        import sys

        candidates = []
        if Path(sys.executable).name.lower().startswith("python"):
            candidates.append(Path(sys.executable))
        applicationDirectory = Path(slicer.app.applicationDirPath())
        for directory in (applicationDirectory, applicationDirectory.parent,
                          Path(slicer.app.slicerHome) / "bin"):
            candidates.append(directory / "PythonSlicer.exe")
        python = next((path for path in candidates if path.is_file()), None)
        if python is None:
            self.skipTest("Slicer's Python executable could not be found to run a real QProcess")
        return python

    def _runRealProcess(self, uc1Run, python: Path, code: str):
        outcomes = []
        owned = uc1Run.OwnedProcess(outcomes.append, timeoutSec=30)
        with self._fixtureDirectory() as root:
            owned.start(str(python), ["-c", code], str(root))
            deadline = time.monotonic() + 30.0
            while not outcomes and time.monotonic() < deadline:
                slicer.app.processEvents()
                time.sleep(0.02)
        self.assertEqual(len(outcomes), 1, "The real process never reported finishing")
        self.assertFalse(owned.running)
        return outcomes[0]

    def test_realQProcessReportsOutputAndExitCode(self) -> None:
        uc1Run = self._helperModule("SLIAFlowUc1Run")
        python = self._slicerPythonOrSkip()

        outcomes = []
        owned = uc1Run.OwnedProcess(outcomes.append, timeoutSec=30)
        with self._fixtureDirectory() as root:
            owned.start(
                str(python),
                ["-c", "import sys; print('uc1-out'); print('uc1-err', file=sys.stderr); sys.exit(3)"],
                str(root),
            )
            deadline = time.monotonic() + 30.0
            while not outcomes and time.monotonic() < deadline:
                slicer.app.processEvents()
                time.sleep(0.02)
        self.assertEqual(len(outcomes), 1, "The real process never reported finishing")
        outcome = outcomes[0]
        self.assertEqual(outcome.exitCode, 3)
        self.assertFalse(outcome.crashed)
        self.assertFalse(outcome.timedOut)
        self.assertIn("uc1-out", outcome.stdout)
        self.assertIn("uc1-err", outcome.stderr)
        self.assertFalse(owned.running)

    def test_uc1ProcessOpensNoConsoleWindowOfItsOwn(self) -> None:
        """UC1 is a console program; starting it must not open a console window.

        Qt 5.15 (qprocess_win.cpp) passes CREATE_NO_WINDOW when Slicer has no
        console, and otherwise lets the child share Slicer's. Either way the
        child's console window is none or Slicer's own, never a new one. The
        child here is a console program too, so it reports what UC1 would get.
        """
        import ctypes
        import re
        import sys

        if sys.platform != "win32":
            self.skipTest("Console windows are a Windows concern")
        uc1Run = self._helperModule("SLIAFlowUc1Run")
        python = self._slicerPythonOrSkip()
        kernel32 = ctypes.windll.kernel32
        kernel32.GetConsoleWindow.restype = ctypes.c_void_p
        slicerConsole = kernel32.GetConsoleWindow() or 0

        outcome = self._runRealProcess(uc1Run, python, (
            "import ctypes; k = ctypes.windll.kernel32; k.GetConsoleWindow.restype = ctypes.c_void_p; "
            "print('console-window', k.GetConsoleWindow() or 0)"
        ))
        self.assertEqual(outcome.exitCode, 0, outcome.stderr)
        match = re.search(r"console-window (\d+)", outcome.stdout)
        self.assertIsNotNone(match, outcome.stdout)
        childConsole = int(match.group(1))
        if slicerConsole:
            self.assertEqual(childConsole, slicerConsole,
                             "The child opened a console window instead of sharing Slicer's")
        else:
            self.assertEqual(childConsole, 0, "The child opened a console window of its own")

    # --- Output validation ------------------------------------------------

    def test_outputsRefusedWhenMissingOrStale(self) -> None:
        import os

        uc1Run = self._helperModule("SLIAFlowUc1Run")
        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)
            case = self._describeUc1Input(fixture["calibratedHeader"], fixture["buildRoot"])
            build = uc1Run.Uc1Build(fixture["buildRoot"])
            outputDirectory = build.caseOutputDirectory(case.name)
            runStart = time.time() - 60.0

            self._writeUc1Outputs(outputDirectory)
            collected = uc1Run.collectOutputs(build, case, runStart)
            self.assertEqual(tuple(collected), self.UC1_OUTPUT_FILE_NAMES)

            for fileName in self.UC1_OUTPUT_FILE_NAMES:
                with self.subTest(missing=fileName):
                    self._writeUc1Outputs(outputDirectory, overrides={fileName: None})
                    (outputDirectory / fileName).unlink(missing_ok=True)
                    with self.assertRaises(uc1Run.Uc1RunError) as raised:
                        uc1Run.collectOutputs(build, case, runStart)
                    self.assertIn(fileName, str(raised.exception))

                with self.subTest(stale=fileName):
                    self._writeUc1Outputs(outputDirectory)
                    old = runStart - 30.0
                    os.utime(outputDirectory / fileName, (old, old))
                    with self.assertRaises(uc1Run.Uc1RunError) as raised:
                        uc1Run.collectOutputs(build, case, runStart)
                    self.assertIn(fileName, str(raised.exception))
                    self.assertIn("earlier run", str(raised.exception))

                with self.subTest(malformed=fileName):
                    image = self._fixtureImage(lines=3, samples=5)
                    self._writeUc1Outputs(outputDirectory, overrides={
                        fileName: self._uc1BmpBytes(image, padded=False)})
                    with self.assertRaises(uc1Run.Uc1RunError) as raised:
                        uc1Run.collectOutputs(build, case, runStart)
                    self.assertIn(fileName, str(raised.exception))

    # --- Capture flow in the widget ---------------------------------------

    class _FakeCameraTimer:
        def __init__(self) -> None:
            self.callback = None

        def connect(self, signal, callback) -> None:
            self.callback = callback

        def disconnect(self, signal, callback) -> None:
            self.callback = None

        def setInterval(self, interval) -> None:
            pass

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def fire(self) -> None:
            if self.callback is not None:
                self.callback()

    class _FakeCameraCapture:
        def __init__(self) -> None:
            self.frame = None

        def isOpened(self) -> bool:
            return True

        def set(self, propertyId, value) -> None:
            pass

        def read(self):
            return self.frame is not None, self.frame

        def release(self) -> None:
            pass

    class _FakeCV2:
        CAP_MSMF = 10
        CAP_DSHOW = 20
        CAP_PROP_FRAME_WIDTH = 30
        CAP_PROP_FRAME_HEIGHT = 40

    @staticmethod
    def _bgrFrame(value):
        # A 3 x 4 test placeholder frame, distinct per pixel, in OpenCV's BGR.
        frame = np.zeros((3, 4, 3), dtype=np.uint8)
        frame[..., 0] = np.arange(12, dtype=np.uint8).reshape(3, 4) * 3 + value
        frame[..., 1] = value
        frame[..., 2] = 255 - value
        return frame

    @contextlib.contextmanager
    def _captureSession(self, *, cube=True, uc2=False):
        """The module widget wired to a fixture repository, a fake camera and fake UC1.

        The configured cube is the fixture calibrated cube at its default place,
        input/S-N-002-04/S-N-002-04. With `cube=False` it is not written, so the configured
        header does not exist. With `uc2` a placeholder UC2 build is staged too, so Capture starts a fake
        UC2 process before the fake UC1 one; without it UC2 is refused before
        any process is created, and `processes` holds UC1's alone.
        """
        _, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        with self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root, cube=cube)
            if uc2:
                fixture.update(self._makeFixtureUc2Build(root))
            factory, processes = self._fakeProcessFactory()
            widget.logic.setRunEnvironment(repositoryRoot=root, processFactory=factory)
            capture = self._FakeCameraCapture()
            timer = self._FakeCameraTimer()
            session = dict(fixture, widget=widget, processes=processes, capture=capture,
                           timer=timer, cube=fixture["cubeFolder"])
            try:
                yield session
            finally:
                widget._cancelCapture()
                widget._stopCamera(clearLiveView=True)
                widget._forgetResult()
                widget._forgetCube()
                widget._forgetVascularMap()
                widget.logic.calibratedCubeHeader = None
                widget.logic.setRunEnvironment(repositoryRoot=None, processFactory=None)
                # The list showed the fixture's captures; it shows input/'s again.
                refresh = getattr(widget, "_refreshCaptureList", None)
                if refresh is not None:
                    refresh()

    def _startFakeCamera(self, session) -> None:
        widget = session["widget"]
        self.assertTrue(widget.logic.startCamera(
            0, widget._displayCameraFrame, widget._handleCameraError,
            cv2Module=self._FakeCV2, captureFactory=lambda *arguments: session["capture"],
            timerFactory=lambda: session["timer"],
        ))
        widget._refreshCameraControls()

    def _showFrame(self, session, value):
        session["capture"].frame = self._bgrFrame(value)
        session["timer"].fire()
        return session["capture"].frame[..., ::-1]

    def _liveArray(self, widget):
        return np.array(slicer.util.arrayFromVolume(widget._parameterNode.liveVolume))[0]

    def _finishCapture(self, session, *, seed=0, overrides=None, exitCode=0):
        widget = session["widget"]
        run = widget.logic.currentRun
        self.assertIsNotNone(run, "Capture did not start a UC1 run")
        case = run.case
        images = self._writeUc1Outputs(
            Path(session["source"]) / "output" / case.name,
            lines=case.lines, samples=case.samples, seed=seed, overrides=overrides,
        )
        session["processes"][-1].emitFinished(exitCode)
        return case, images

    def test_captureEnabledOnlyWhileCameraRunsAndIdle(self) -> None:
        with self._captureSession() as session:
            widget = session["widget"]
            button = widget.ui.captureButton
            self.assertFalse(button.enabled, "Capture is enabled with no camera running")
            self._startFakeCamera(session)
            self._showFrame(session, 10)
            self.assertTrue(button.enabled, "Capture is disabled while the camera runs")
            widget._onCaptureClicked()
            self.assertTrue(widget.captureInProgress)
            self.assertFalse(button.enabled, "Capture is enabled while a capture processes")
            self._finishCapture(session)
            self.assertFalse(widget.captureInProgress)
            self.assertTrue(button.enabled)
            widget._onStopCamera()
            self.assertFalse(button.enabled, "Capture stays enabled after the camera stops")

    def test_capturePressWhileBusyStartsNothing(self) -> None:
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 10)
            widget._onCaptureClicked()
            run = widget.logic.currentRun
            widget._onCaptureClicked()
            widget.ui.captureButton.click()
            self.assertEqual(len(session["processes"]), 1)
            self.assertIs(widget.logic.currentRun, run)
            self.assertEqual(len(list(session["captures"].glob("*.png"))), 1)

    def test_captureFreezesLiveViewAndSavesUprightSnapshot(self) -> None:
        import re

        import qt

        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            frozenRgb = self._showFrame(session, 40)
            widget._onCaptureClicked()
            self.assertTrue(widget.liveViewFrozen)

            self._showFrame(session, 90)
            np.testing.assert_array_equal(self._liveArray(widget), frozenRgb,
                                          "LiveView kept updating after Capture")

            snapshots = list(session["captures"].glob("*.png"))
            self.assertEqual(len(snapshots), 1)
            self.assertRegex(snapshots[0].name, self.SNAPSHOT_NAME_PATTERN)
            # Read back with Qt's PNG reader, which is independent of the VTK
            # writer and reports row 0 as the top of the picture.
            image = qt.QImage(str(snapshots[0]))
            self.assertFalse(image.isNull())
            self.assertEqual((image.height(), image.width()), frozenRgb.shape[:2])
            for row in range(frozenRgb.shape[0]):
                for column in range(frozenRgb.shape[1]):
                    pixel = int(image.pixel(column, row))
                    observed = ((pixel >> 16) & 255, (pixel >> 8) & 255, pixel & 255)
                    self.assertEqual(observed, tuple(int(v) for v in frozenRgb[row, column]),
                                     f"PNG pixel ({row}, {column})")
            self.assertTrue(re.match(self.SNAPSHOT_NAME_PATTERN, snapshots[0].name))

    def test_snapshotNameIsUniqueWithinOneSecond(self) -> None:
        import datetime

        with self._captureSession() as session:
            logic = session["widget"].logic
            frame = self._bgrFrame(5)[np.newaxis, ..., ::-1].copy()
            moment = datetime.datetime(2026, 9, 17, 14, 3, 7)
            paths = [logic.saveSnapshot(frame, now=moment) for _ in range(3)]
            self.assertEqual(
                [path.name for path in paths],
                [
                    "output_laptop_camera_20260917-140307.png",
                    "output_laptop_camera_20260917-140307-2.png",
                    "output_laptop_camera_20260917-140307-3.png",
                ],
            )
            for path in paths:
                self.assertEqual(path.parent, session["captures"])
                self.assertTrue(path.is_file())

    def test_liveViewResumesAfterSuccessAndFailure(self) -> None:
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            for label, finish in (
                ("success", lambda: self._finishCapture(session)),
                ("failure", lambda: self._finishCapture(session, exitCode=1)),
            ):
                with self.subTest(outcome=label):
                    self._showFrame(session, 20)
                    widget._onCaptureClicked()
                    self.assertTrue(widget.liveViewFrozen)
                    finish()
                    self.assertFalse(widget.liveViewFrozen)
                    moving = self._showFrame(session, 150)
                    np.testing.assert_array_equal(self._liveArray(widget), moving,
                                                  f"LiveView did not resume after {label}")

    def test_captureWithoutAFrameIsRefused(self) -> None:
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            widget._onCaptureClicked()
            self.assertFalse(widget.captureInProgress)
            self.assertIsNone(widget.logic.currentRun)
            self.assertEqual(session["processes"], [])
            self.assertFalse(session["captures"].exists() and any(session["captures"].iterdir()))
            self.assertIn("frame", widget.ui.statusLabel.text.lower())

    def test_resultsAcceptedOnlyWhenAllFiveValidate(self) -> None:
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            firstCase, firstImages = self._finishCapture(session, seed=1)
            firstCapture = widget.logic.outputNode("imageRGB.bmp").GetAttribute("SLIAFlow.CaptureId")

            wrongSize = self._uc1BmpBytes(self._fixtureImage(lines=2, samples=4))
            self._showFrame(session, 31)
            widget._onCaptureClicked()
            failedCase = widget.logic.currentRun.case
            self._finishCapture(session, seed=2, overrides={"knn.bmp": wrongSize})

            self.assertIn("knn.bmp", widget.ui.statusLabel.text)
            self.assertIn(failedCase.name, widget.ui.statusLabel.text)
            for fileName in self.UC1_OUTPUT_FILE_NAMES:
                node = widget.logic.outputNode(fileName)
                self.assertEqual(node.GetAttribute("SLIAFlow.CaptureId"), firstCapture)
                self.assertEqual(node.GetAttribute("SLIAFlow.RecordedCase"), firstCase.name)
                np.testing.assert_array_equal(
                    np.array(slicer.util.arrayFromVolume(node))[0], firstImages[fileName],
                    f"{fileName} was replaced by a run that did not validate",
                )
            self.assertIsNone(widget.logic.currentRun, "A replacement case was started")
            self.assertEqual(len(session["processes"]), 2)

    def test_outputVolumeIsUprightUnmirroredAndPixelIdentical(self) -> None:
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            _, images = self._finishCapture(session, seed=4)
            for fileName in self.UC1_OUTPUT_FILE_NAMES:
                with self.subTest(output=fileName):
                    node = widget.logic.outputNode(fileName)
                    self.assertTrue(node.IsA("vtkMRMLVectorVolumeNode"))
                    array = np.array(slicer.util.arrayFromVolume(node))
                    self.assertEqual(array.dtype, np.uint8)
                    self.assertEqual(array.shape, (1, 3, 4, 3))
                    # Row 0 is the image top and column 0 its left edge, and the
                    # directions draw them that way, as for LiveView.
                    np.testing.assert_array_equal(array[0], images[fileName])
                    self.assertEqual(self._ijkToRasDirections(node), self.UPRIGHT_LIVE_DIRECTIONS)

    def test_outputNodesCarrySharedCaptureIdAndProvenance(self) -> None:
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            captureIds = []
            for seed in (1, 2):
                self._showFrame(session, 30 + seed)
                widget._onCaptureClicked()
                case, _ = self._finishCapture(session, seed=seed)
                ids = set()
                for fileName in self.UC1_OUTPUT_FILE_NAMES:
                    with self.subTest(run=seed, output=fileName):
                        node = widget.logic.outputNode(fileName)
                        self.assertEqual(node.GetAttribute("SLIAFlow.OutputFile"), fileName)
                        self.assertEqual(node.GetAttribute("SLIAFlow.RecordedCase"), case.name)
                        self.assertEqual(node.GetAttribute("SLIAFlow.DataOrigin"), "simulated")
                        self.assertEqual(node.GetAttribute("SLIAFlow.SimulationDetail"),
                                         self.UC1_RESULT_DETAIL)
                        self.assertFalse(node.GetSaveWithScene())
                        ids.add(node.GetAttribute("SLIAFlow.CaptureId"))
                self.assertEqual(len(ids), 1, "The five outputs of one run carry different IDs")
                captureId = ids.pop()
                self.assertRegex(captureId or "", r"^[0-9a-f]{32}$")
                captureIds.append(captureId)
                self.assertIn(self.RESULT_STATUS_FORMAT.format(case=case.name),
                              widget.ui.resultStatusLabel.text)
            self.assertNotEqual(captureIds[0], captureIds[1], "A capture ID was reused")

    def test_previousResultIsMarkedStaleWhileProcessingAndAfterFailure(self) -> None:
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            self._finishCapture(session, seed=1)
            self.assertNotIn(self.STALE_STATUS_FRAGMENT, widget.ui.resultStatusLabel.text)
            self.assertEqual(widget.staleResultLine(), "")

            widget._onCaptureClicked()
            self.assertIn(self.STALE_STATUS_FRAGMENT, widget.ui.resultStatusLabel.text)
            self.assertEqual(widget.staleResultLine(), self.STALE_RESULT_LINE)

            self._finishCapture(session, exitCode=2)
            self.assertIn(self.STALE_STATUS_FRAGMENT, widget.ui.resultStatusLabel.text)
            self.assertEqual(widget.staleResultLine(), self.STALE_RESULT_LINE)

            widget._onCaptureClicked()
            case, _ = self._finishCapture(session, seed=3)
            self.assertNotIn(self.STALE_STATUS_FRAGMENT, widget.ui.resultStatusLabel.text)
            self.assertIn(self.RESULT_STATUS_FORMAT.format(case=case.name),
                          widget.ui.resultStatusLabel.text)
            self.assertEqual(widget.staleResultLine(), "")

    def test_cudaErrorEndsCaptureAndKeepsPreviousResult(self) -> None:
        """SLIA-042: a run that reports a GPU error is a failure even when it exits 0."""
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            self._finishCapture(session, seed=1)
            shown = np.array(slicer.util.arrayFromVolume(widget.logic.outputNode("imageRGB.bmp")))

            widget._onCaptureClicked()
            session["processes"][-1].emitOutput(stdout=b"Cuda Error: out of memory in line 7 \n")
            # Fresh, valid images of the right size: only the error line fails the run.
            self._finishCapture(session, seed=2, exitCode=0)
            self.assertFalse(widget.captureInProgress)
            self.assertIn("Cuda Error: out of memory", widget.ui.statusLabel.text)
            self.assertIn(self.STALE_STATUS_FRAGMENT, widget.ui.resultStatusLabel.text)
            self.assertEqual(widget.staleResultLine(), self.STALE_RESULT_LINE)
            np.testing.assert_array_equal(
                slicer.util.arrayFromVolume(widget.logic.outputNode("imageRGB.bmp")), shown,
                "The failed run's images replaced the previous result")

    def test_cubeOverTheUc1SizeLimitIsRefusedBeforeFreezing(self) -> None:
        """SLIA-042: a cube over the size measured on the build in use is refused, saying why."""
        fragments = ("3 lines x 4 samples", f"{self.FIXTURE_CUBE_PIXELS} pixels",
                     f"{self.FIXTURE_CUBE_PIXELS - 1} pixels", "a test measurement")
        with self.subTest(cube="on disk"), self._captureSession(uc2=True) as session, \
                self._uc1SizeLimitBelow(self.FIXTURE_CUBE_PIXELS):
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 10)
            widget._onCaptureClicked()
            self._assertCaptureRefusedBeforeFreezing(session, fragments)
        with self.subTest(cube="received"), self._appSourceCaptureSession(uc2=True) as session, \
                self._uc1SizeLimitBelow(self.FIXTURE_CUBE_PIXELS):
            self._captureReceivedCube(session, self._floatCubeValues(109))
            self._assertCaptureRefusedBeforeFreezing(session, fragments)
            self.assertFalse((session["runFolder"] / "LCTF_Calibrated_Cube_Single.dat").exists(),
                             "The received cube was written for a refused capture")

    def test_uc1SizeLimitBelongsToTheMeasuredBuild(self) -> None:
        """SLIA-042: a build other than the one the limit was measured on is refused."""
        uc1Run = self._helperModule("SLIAFlowUc1Run")
        measured = uc1Run.UC1_SIZE_LIMIT.build
        with self._captureSession(uc2=True) as session:
            widget = session["widget"]
            identity = Path(session["buildRoot"]) / self.UC1_BUILD_IDENTITY_FILE_NAME
            self._startFakeCamera(session)
            self._showFrame(session, 10)
            builds = (
                ("no identity", None,
                 (self.UC1_BUILD_IDENTITY_FILE_NAME, "build-uc1.ps1")),
                ("another build", "0123456789abcdef",
                 ("0123456789abcdef", measured, "measure-uc1.py")),
            )
            for label, build, fragments in builds:
                with self.subTest(build=label):
                    identity.unlink(missing_ok=True)
                    if build is not None:
                        self._writeFixtureIdentity(session["buildRoot"], build=build)
                    widget._onCaptureClicked()
                    self._assertCaptureRefusedBeforeFreezing(session, fragments)

            self._writeFixtureIdentity(session["buildRoot"])
            widget._onCaptureClicked()
            self._assertCaptureRuns(widget)

    def test_cleanupKillsOwnedRunAndReleasesLock(self) -> None:
        for label in ("scene close", "module exit"):
            with self.subTest(trigger=label), self._captureSession() as session:
                widget = session["widget"]
                self._startFakeCamera(session)
                self._showFrame(session, 30)
                widget._onCaptureClicked()
                self.assertTrue(session["lock"].is_file())
                process = session["processes"][-1]
                if label == "scene close":
                    widget.onSceneStartClose()
                else:
                    widget.exit()
                self.assertTrue(process.killed, f"{label} left UC1 running")
                self.assertIsNotNone(process.waitedMs, f"{label} did not wait for UC1 to exit")
                self.assertFalse(session["lock"].exists(), f"{label} left the lock behind")
                self.assertFalse(widget.logic.cameraActive)
                self.assertFalse(widget.captureInProgress)
                self.assertIsNone(widget.logic.currentRun)
                for fileName in self.UC1_OUTPUT_FILE_NAMES:
                    self.assertIsNone(widget.logic.outputNode(fileName))
                widget.initializeParameterNode()

    def test_selectedOutputIsShownAloneWithStaleLineOnTheView(self) -> None:
        """What reaches the Tumour Delineation view, not what the widget records."""
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            self.skipTest("Requires the maintained headful Slicer test target")
        layoutNode = layoutManager.layoutLogic().GetLayoutNode()
        previousLayout = int(layoutNode.GetViewArrangement())
        with self._captureSession() as session:
            widget = session["widget"]
            try:
                self.assertTrue(widget._activatePresentation())
                resultWidget = layoutManager.sliceWidget(widget.RESULT_VIEW_NAME)
                liveWidget = layoutManager.sliceWidget(widget.LIVE_VIEW_NAME)
                composite = resultWidget.sliceLogic().GetSliceCompositeNode()
                self._startFakeCamera(session)
                self._showFrame(session, 30)
                widget._onCaptureClicked()
                self._finishCapture(session, seed=1)

                selector = widget.ui.resultOutputSelector
                for fileName in ("imageRGB.bmp", "pca.bmp", "kmeans.bmp"):
                    with self.subTest(selected=fileName):
                        selector.setCurrentText(fileName)
                        node = widget.logic.outputNode(fileName)
                        self.assertEqual(composite.GetBackgroundVolumeID(), node.GetID())
                        self.assertIsNone(composite.GetForegroundVolumeID())
                        self.assertIsNone(composite.GetLabelVolumeID())
                liveComposite = liveWidget.sliceLogic().GetSliceCompositeNode()
                for fileName in self.UC1_OUTPUT_FILE_NAMES:
                    outputID = widget.logic.outputNode(fileName).GetID()
                    self.assertNotIn(outputID, (liveComposite.GetBackgroundVolumeID(),
                                                liveComposite.GetForegroundVolumeID()))

                renderer = widget._sliceViewRenderer(resultWidget)
                widget._onCaptureClicked()
                actor = widget._staleLineActor
                self.assertIsNotNone(actor, "No stale line was drawn while the capture processes")
                self.assertEqual(actor.GetInput(), self.STALE_RESULT_LINE)
                resultWidget.mrmlSliceNode().Modified()
                self._waitForUi(lambda: bool(renderer.HasViewProp(actor)),
                                "the stale line to reach the Tumour Delineation renderer")
                self.assertEqual(composite.GetBackgroundVolumeID(),
                                 widget.logic.outputNode("kmeans.bmp").GetID(),
                                 "The previous result left the view while the capture processes")

                self._finishCapture(session, seed=2)
                self.assertFalse(renderer.HasViewProp(actor), "The stale line outlived a new result")
            finally:
                widget._deactivatePresentation(restore=True)
                if int(layoutNode.GetViewArrangement()) != previousLayout:
                    layoutManager.setLayout(previousLayout)

    def test_resultOfAnotherSizeIsFittedToTheView(self) -> None:
        """Each new result is framed for its own size, not the previous case's."""
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            self.skipTest("Requires the maintained headful Slicer test target")
        layoutNode = layoutManager.layoutLogic().GetLayoutNode()
        previousLayout = int(layoutNode.GetViewArrangement())
        with self._captureSession() as session:
            widget = session["widget"]
            try:
                self.assertTrue(widget._activatePresentation())
                resultWidget = layoutManager.sliceWidget(widget.RESULT_VIEW_NAME)
                sliceNode = resultWidget.mrmlSliceNode()
                self._startFakeCamera(session)
                self._showFrame(session, 30)
                widget._onCaptureClicked()
                self._finishCapture(session, seed=1)
                firstFieldOfView = tuple(sliceNode.GetFieldOfView())

                # The configured cube is replaced on disk by a wider one.
                self._writeFixtureCalibratedCube(session["cubeFolder"], samples=12, lines=5)
                self._showFrame(session, 31)
                widget._onCaptureClicked()
                case, _ = self._finishCapture(session, seed=2)
                self.assertEqual((case.samples, case.lines), (12, 5))
                shownFieldOfView = tuple(sliceNode.GetFieldOfView())

                resultWidget.sliceLogic().FitSliceToBackground()
                fittedFieldOfView = tuple(sliceNode.GetFieldOfView())
                self.assertNotEqual(fittedFieldOfView, firstFieldOfView,
                                    "The two fixture cases need different framing")
                for shown, fitted in zip(shownFieldOfView, fittedFieldOfView, strict=True):
                    self.assertAlmostEqual(shown, fitted, places=3,
                                           msg="The new result kept the previous case's framing")
            finally:
                widget._deactivatePresentation(restore=True)
                if int(layoutNode.GetViewArrangement()) != previousLayout:
                    layoutManager.setLayout(previousLayout)

    def test_switchingOutputWithinOneResultKeepsTheFraming(self) -> None:
        """All five outputs of one run are the same size, so none of them refits.

        The operator zooms into a region to read it, then steps through the
        stages of the same run. Refitting on every selection would throw that
        region away each time and make the stages impossible to compare.
        """
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            self.skipTest("Requires the maintained headful Slicer test target")
        layoutNode = layoutManager.layoutLogic().GetLayoutNode()
        previousLayout = int(layoutNode.GetViewArrangement())
        with self._captureSession() as session:
            widget = session["widget"]
            try:
                self.assertTrue(widget._activatePresentation())
                resultWidget = layoutManager.sliceWidget(widget.RESULT_VIEW_NAME)
                sliceNode = resultWidget.mrmlSliceNode()
                self._startFakeCamera(session)
                self._showFrame(session, 30)
                widget._onCaptureClicked()
                self._finishCapture(session, seed=22)

                fitted = list(sliceNode.GetFieldOfView())
                sliceNode.SetFieldOfView(fitted[0] / 2.0, fitted[1] / 2.0, fitted[2])
                # Read back rather than trusting the request: the view keeps the
                # field of view consistent with its own aspect ratio.
                zoomed = list(sliceNode.GetFieldOfView())
                self.assertNotAlmostEqual(zoomed[0], fitted[0], places=3,
                                          msg="The zoom this test needs was not applied")

                for viewName in ("svm.bmp", "knn.bmp", "pca.bmp"):
                    widget._parameterNode.resultOutput = viewName
                    widget._onResultOutputChanged()
                    for shown, kept in zip(sliceNode.GetFieldOfView(), zoomed, strict=True):
                        self.assertAlmostEqual(
                            shown, kept, places=3,
                            msg=f"Choosing {viewName} refitted the view and lost the zoom")
            finally:
                widget._forgetResult()
                widget._deactivatePresentation(restore=True)
                if int(layoutNode.GetViewArrangement()) != previousLayout:
                    layoutManager.setLayout(previousLayout)

    def test_publishingErrorEndsCaptureAndKeepsPreviousResult(self) -> None:
        from unittest import mock

        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            firstCase, firstImages = self._finishCapture(session, seed=1)
            firstCapture = widget.logic.outputNode("imageRGB.bmp").GetAttribute("SLIAFlow.CaptureId")
            volumesBefore = {node.GetID() for node in
                             slicer.util.getNodesByClass("vtkMRMLVectorVolumeNode")}

            self._showFrame(session, 31)
            widget._onCaptureClicked()
            original = slicer.util.updateVolumeFromArray
            calls = []

            def failOnThirdImage(node, array, *arguments, **options):
                calls.append(node)
                if len(calls) == 3:
                    raise RuntimeError("test: the MRML update failed")
                return original(node, array, *arguments, **options)

            with mock.patch.object(slicer.util, "updateVolumeFromArray", failOnThirdImage):
                self._finishCapture(session, seed=2)

            self.assertEqual(len(calls), 3, "The failure was not reached")
            self.assertFalse(widget.captureInProgress, "Capture stayed in progress")
            self.assertFalse(widget.liveViewFrozen, "LiveView stayed frozen")
            self.assertTrue(widget.ui.captureButton.enabled, "Capture stayed disabled")
            self.assertIn("test: the MRML update failed", widget.ui.statusLabel.text)
            self.assertEqual(widget.staleResultLine(), self.STALE_RESULT_LINE)
            for fileName in self.UC1_OUTPUT_FILE_NAMES:
                with self.subTest(output=fileName):
                    node = widget.logic.outputNode(fileName)
                    self.assertEqual(node.GetAttribute("SLIAFlow.CaptureId"), firstCapture)
                    self.assertEqual(node.GetAttribute("SLIAFlow.RecordedCase"), firstCase.name)
                    np.testing.assert_array_equal(
                        np.array(slicer.util.arrayFromVolume(node))[0], firstImages[fileName],
                        f"{fileName} was partly replaced by a run that failed to publish",
                    )
            volumesAfter = {node.GetID() for node in
                            slicer.util.getNodesByClass("vtkMRMLVectorVolumeNode")}
            self.assertEqual(volumesAfter, volumesBefore, "A failed publish left volumes behind")

            frame = self._showFrame(session, 32)
            np.testing.assert_array_equal(self._liveArray(widget), frame)

            widget._onCaptureClicked()
            case, images = self._finishCapture(session, seed=3)
            np.testing.assert_array_equal(
                np.array(slicer.util.arrayFromVolume(widget.logic.outputNode("svm.bmp")))[0],
                images["svm.bmp"],
            )
            self.assertEqual(widget.staleResultLine(), "")

    def test_surfacedFailureMessagesAreTranslated(self) -> None:
        """Every failure the operator reads goes through Slicer's translation."""
        from unittest import mock

        import slicer.i18n

        marker = "[translated] "

        def translate(context, text):
            return marker + text

        uc1Run = self._helperModule("SLIAFlowUc1Run")
        messages = {}
        with mock.patch.object(slicer.i18n, "translate", translate), \
                self._fixtureDirectory() as root:
            fixture = self._makeFixtureRepository(root)
            case = self._describeUc1Input(fixture["calibratedHeader"], fixture["buildRoot"])

            def refusal(label):
                run, *_ = self._startRun(fixture)
                with self.assertRaises(uc1Run.Uc1RunError) as raised:
                    run.start()
                messages[label] = str(raised.exception)

            fixture["executable"].rename(fixture["executable"].with_suffix(".off"))
            refusal("missing executable")
            fixture["executable"].with_suffix(".off").rename(fixture["executable"])
            weights = fixture["buildRoot"] / "svm_model" / "w_vector.bin"
            weights.write_bytes(b"\0" * 10)
            refusal("damaged model")
            weights.write_bytes(b"\0" * self.UC1_MODEL_FILE_SIZES["w_vector.bin"])
            fixture["lock"].write_text("12345\n", encoding="ascii")
            refusal("lock held")
            fixture["lock"].unlink()

            outcomes = {
                "exit code": lambda process: (process.emitOutput(stderr=b"boom\n"),
                                              process.emitFinished(3)),
                "crash": lambda process: process.emitFinished(0, crashed=True),
                "failed to start": lambda process: process.emitFailedToStart(),
                "path too long": lambda process: (process.emitOutput(stdout=b"Path too long\n"),
                                                  process.emitFinished(0)),
                "missing output": lambda process: process.emitFinished(0),
            }
            for label, finish in outcomes.items():
                run, _, build, processes, results = self._startRun(fixture)
                run.start()
                finish(processes[0])
                messages[label] = results[0].message

            build = uc1Run.Uc1Build(fixture["buildRoot"])
            outputDirectory = build.caseOutputDirectory(case.name)
            self._writeUc1Outputs(outputDirectory, overrides={
                "svm.bmp": self._uc1BmpBytes(self._fixtureImage(lines=2, samples=4))})
            with self.assertRaises(uc1Run.Uc1RunError) as raised:
                uc1Run.collectOutputs(build, case, time.time() - 60.0)
            messages["invalid output"] = str(raised.exception)

            run, _, build, processes, results = self._startRun(fixture, timeoutSec=0.05)
            run.start()
            deadline = time.monotonic() + 5.0
            while not results and time.monotonic() < deadline:
                slicer.app.processEvents()
                time.sleep(0.01)
            messages["timeout"] = results[0].message if results else ""

        for label, message in messages.items():
            with self.subTest(failure=label):
                self.assertTrue(message.startswith(marker), f"Not translated: {message!r}")

        with mock.patch.object(slicer.i18n, "translate", translate), \
                self._captureSession(cube=False) as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            with self.subTest(failure="configured cube refused"):
                status = widget.ui.statusLabel.text
                self.assertIn(marker + "The configured cube", status)
                self.assertIn(marker + f"{self.CALIBRATED_CUBE_STEM}.hdr is missing", status)

    # --- Panel ------------------------------------------------------------

    def test_resultSelectorListsTheFiveOutputFiles(self) -> None:
        """The five UC1 outputs in the order UC1 writes them, and nothing else.

        ADR-0005 retired the gtMap entry with the ground-truth overlay.
        """
        representation, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        selector = slicer.util.findChild(representation, "resultOutputSelector")
        self.assertIsNotNone(selector)
        self.assertEqual(
            tuple(selector.itemText(index) for index in range(selector.count)),
            self.UC1_OUTPUT_FILE_NAMES,
        )

    def test_resultStatusSaysLctfResultsAreNotValidated(self) -> None:
        """ADR-0004 decision 5: a UC1 result on the LCTF cube is behavioural only.

        Every line that describes a result on screen says so: a fresh one, and
        the previous result kept while a capture runs and after it fails.
        """
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            case, _ = self._finishCapture(session, seed=16)
            shown = {"capture status": widget.ui.statusLabel.text,
                     "result status": widget.ui.resultStatusLabel.text}
            try:
                widget._onCaptureClicked()
                self.assertIn(self.STALE_STATUS_FRAGMENT, widget.ui.resultStatusLabel.text)
                shown["previous result while processing"] = widget.ui.resultStatusLabel.text
                self._finishCapture(session, exitCode=2)
                self.assertIn(self.STALE_STATUS_FRAGMENT, widget.ui.resultStatusLabel.text)
                shown["previous result after a failed capture"] = widget.ui.resultStatusLabel.text
            finally:
                widget._forgetResult()
            for name in ("CAPTURE_DONE_STATUS", "RESULT_STATUS", "RESULT_STALE_STATUS"):
                # SLIA-036: the texts name the cube by a phrase; for the cube
                # on disk it is the wording they always had.
                shown[name] = getattr(widget, name).format(
                    cube=f"recorded cube {case.name}", Cube=f"Recorded cube {case.name}",
                    origin="simulated acquisition", file="svm.bmp", snapshot="snapshot.png")
        for label, text in shown.items():
            with self.subTest(status=label):
                self.assertIn(case.name, text)
                self.assertIn(self.NOT_VALIDATED_FRAGMENT, text)

    def test_bindingThePanelKeepsTheDeclaredDefaultOutput(self) -> None:
        """Manual step 6, 2026-09-17: the first result was shown as pca.bmp.

        connectGui builds the combo-box connector by clearing and refilling the
        box, which emits currentIndexChanged before the stored value is written
        back. The widget's own slot must not take that for an operator choice.
        """
        representation, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        widget._parameterNode.resultOutput = parameterModule.DEFAULT_RESULT_OUTPUT
        # What opening the module, or reopening it after Close Scene, does.
        widget.setParameterNode(None)
        widget.initializeParameterNode()

        selector = slicer.util.findChild(representation, "resultOutputSelector")
        self.assertEqual(
            widget._parameterNode.resultOutput,
            parameterModule.DEFAULT_RESULT_OUTPUT,
            "Binding the panel overwrote the stored output selection",
        )
        self.assertEqual(selector.currentText, parameterModule.DEFAULT_RESULT_OUTPUT)
        self.assertEqual(widget._selectedOutput(), parameterModule.DEFAULT_RESULT_OUTPUT)

    def test_storedGroundTruthSelectionFallsBackToTheDefaultOutput(self) -> None:
        """A scene saved with gtMap selected still binds, on the default output.

        resultOutput is persisted, and gtMap was one of its choices until
        ADR-0005. Slicer's combo-box connector raises ValueError for a stored
        value that is not a choice, which would leave the panel unbound.
        """
        representation, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        parameterNode = widget._parameterNode.parameterNode
        # As an older scene holds it, written past the Choice validator while
        # no panel is bound, and then opened.
        widget.setParameterNode(None)
        parameterNode.SetParameter("resultOutput", "gtMap")
        widget.initializeParameterNode()

        selector = slicer.util.findChild(representation, "resultOutputSelector")
        self.assertEqual(widget._parameterNode.resultOutput,
                         parameterModule.DEFAULT_RESULT_OUTPUT)
        self.assertEqual(selector.currentText, parameterModule.DEFAULT_RESULT_OUTPUT)
        self.assertEqual(widget._selectedOutput(), parameterModule.DEFAULT_RESULT_OUTPUT)

    def test_closingTheSceneClearsTheStatusPanel(self) -> None:
        """Manual step 11, 2026-09-17: the Done message outlived Close Scene."""
        _, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        widget._setStatus(
            widget.CAPTURE_DONE_STATUS.format(cube="recorded cube 004-02", snapshot="output.png")
        )
        widget.onSceneStartClose()
        try:
            status = widget.ui.statusLabel.text
            self.assertNotIn("004-02", status, "Close Scene kept the previous result's status")
            self.assertEqual(
                status,
                widget.CAMERA_READY_STATUS
                if widget.logic.openCVAvailable()
                else widget.CAMERA_SUPPORT_MISSING_STATUS,
            )
        finally:
            widget.onSceneEndClose()
            widget.initializeParameterNode()

    # ----------------------------------------------------------------------
    # 2026-09-18: a panel says what it waits for, and a volume is its file
    # ----------------------------------------------------------------------

    # Words that belong to this repository, its partners or its plan, not to
    # what an operator is looking at.
    PANEL_TEXT_FORBIDDEN_WORDS = (
        "sliaflow", "slia-", "upm", "ulpgc", "uc1", "uc2", "port", "18948",
        "18949", "producer", "reserved", "task",
    )

    def test_panelTextNamesOnlyWhatThePanelWaitsFor(self) -> None:
        """Owner decision, 2026-09-18: the panels name the input, nothing else.

        A panel is read by someone standing in front of the screen. It tells
        them which input has not arrived; where the input comes from and which
        task will produce it are not theirs to read.
        """
        widget = self._moduleRepresentationAndWidget()[1]
        messages = dict(widget.RESERVED_PANEL_REASONS)
        messages[widget.LIVE_VIEW_NAME] = widget.LIVE_WAITING_MESSAGE
        messages[widget.RESULT_VIEW_NAME] = widget.WAITING_RESULT_MESSAGE
        self.assertEqual(set(messages), set(widget.VIEW_NAMES),
                         "A panel has no text of its own")

        for viewName, message in messages.items():
            with self.subTest(view=viewName):
                lowered = message.lower()
                self.assertIn("waiting for", lowered,
                              "The panel does not say what it is waiting for")
                for word in self.PANEL_TEXT_FORBIDDEN_WORDS:
                    self.assertNotIn(word, lowered,
                                     f"The panel text carries {word!r}")

    def test_volumeNamesAreTheImageAndNothingElse(self) -> None:
        """A panel labels a volume by name, so the name is the file it holds."""
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            self._finishCapture(session, seed=6)

            for fileName in self.UC1_OUTPUT_FILE_NAMES:
                with self.subTest(output=fileName):
                    self.assertEqual(widget.logic.outputNode(fileName).GetName(), fileName)
            self.assertEqual(widget._parameterNode.liveVolume.GetName(),
                             widget.logic.LIVE_VOLUME_NAME)
            displayed = [widget._parameterNode.liveVolume, widget.logic.cubeNode()]
            displayed += [widget.logic.outputNode(name) for name in self.UC1_OUTPUT_FILE_NAMES]
            for node in displayed:
                self.assertNotIn("sliaflow", (node.GetName() or "").lower(),
                                 "A displayed volume is named after the module")

    def test_capturedCubeIsShownBandByBand(self) -> None:
        """The HS Cube panel shows the calibrated cube the capture stands for.

        SLIA-032: it is IUMA's calibrated float32 cube, shown with its stored
        values unchanged. Since SLIA-033 it is also the cube UC1 runs on. Its
        third axis is the band, which is what makes the panel scrollable, and it
        carries ADR-0004 decision 7 provenance.
        """
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            case = widget.logic.currentRun.case
            self.assertEqual(case.name, self.CALIBRATED_CUBE_NAME,
                             "UC1 ran on another cube than the one HS Cube shows")
            self.assertEqual(case.cube.headerPath, session["calibratedHeader"].resolve())
            try:
                node = widget.logic.cubeNode()
                self.assertIsNotNone(node, "No cube reached the scene")
                captureId = node.GetAttribute("SLIAFlow.CaptureId")
                self.assertTrue(captureId)
                self.assertEqual(node.GetName(), f"{self.CALIBRATED_CUBE_STEM}.dat")
                array = np.array(slicer.util.arrayFromVolume(node))
                expected = session["calibratedValues"]
                self.assertEqual(array.shape, expected.shape,
                                 "The cube's third axis is not the band")
                self.assertEqual(array.dtype, np.float32, "The stored float32 was converted")
                np.testing.assert_array_equal(array, expected)
                self.assertEqual(self._ijkToRasDirections(node), self.UPRIGHT_LIVE_DIRECTIONS)
                self.assertEqual(node.GetAttribute("SLIAFlow.RecordedCase"),
                                 self.CALIBRATED_CUBE_NAME)
                self.assertEqual(node.GetAttribute("SLIAFlow.DataOrigin"), "simulated")
                self.assertEqual(node.GetAttribute("SLIAFlow.SimulationDetail"),
                                 self.CALIBRATED_DETAIL)
                self.assertEqual(
                    tuple(float(value) for value in
                          node.GetAttribute("SLIAFlow.WavelengthsNm").split(",")),
                    tuple(float(value) for value in self.LCTF_WAVELENGTHS_NM),
                )
                self._finishCapture(session, seed=7)
                # The cube belongs to the capture the result belongs to.
                self.assertEqual(
                    widget.logic.outputNode("imageRGB.bmp").GetAttribute("SLIAFlow.CaptureId"),
                    captureId,
                )
            finally:
                widget._forgetCube()
            self.assertIsNone(widget.logic.cubeNode(), "The cube outlived the module")

    def test_unreadableCubeDoesNotFailTheCapture(self) -> None:
        """Reading the cube is for the panel; the run does not depend on it."""
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)

            def refuse(case, captureId):
                raise OSError("the cube file could not be read")

            original = widget.logic.acceptCube
            widget.logic.acceptCube = refuse
            try:
                widget._onCaptureClicked()
                self.assertTrue(widget.captureInProgress,
                                "An unreadable cube stopped the capture")
                self.assertIsNone(widget.logic.cubeNode())
                case, _images = self._finishCapture(session, seed=8)
            finally:
                widget.logic.acceptCube = original
            self.assertIn(case.name, widget.ui.statusLabel.text)
            self.assertIsNotNone(widget.logic.outputNode("imageRGB.bmp"),
                                 "The result was lost with the cube")

    def test_cubeReachesTheCubePanelAndNowhereElse(self) -> None:
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            self.skipTest("Requires the maintained headful Slicer test target")
        layoutNode = layoutManager.layoutLogic().GetLayoutNode()
        previousLayout = int(layoutNode.GetViewArrangement())
        with self._captureSession() as session:
            widget = session["widget"]
            try:
                self.assertTrue(widget._activatePresentation())
                cubeWidget = layoutManager.sliceWidget(widget.CUBE_VIEW_NAME)
                composite = cubeWidget.sliceLogic().GetSliceCompositeNode()
                self.assertIsNone(composite.GetBackgroundVolumeID(),
                                  "The cube panel holds a volume before any capture")

                self._startFakeCamera(session)
                self._showFrame(session, 30)
                widget._onCaptureClicked()
                self._finishCapture(session, seed=9)

                node = widget.logic.cubeNode()
                self.assertEqual(composite.GetBackgroundVolumeID(), node.GetID())
                self.assertIsNone(composite.GetForegroundVolumeID())
                self.assertIsNone(composite.GetLabelVolumeID())
                self.assertEqual(widget.panelMessage(widget.CUBE_VIEW_NAME), "",
                                 "The waiting text stayed over the cube")
                for viewName in widget.VIEW_NAMES:
                    if viewName == widget.CUBE_VIEW_NAME:
                        continue
                    otherComposite = (
                        layoutManager.sliceWidget(viewName).sliceLogic().GetSliceCompositeNode()
                    )
                    self.assertNotIn(node.GetID(), (otherComposite.GetBackgroundVolumeID(),
                                                    otherComposite.GetForegroundVolumeID()),
                                     f"The cube reached {viewName}")
            finally:
                widget._forgetCube()
                widget._deactivatePresentation(restore=True)
                if int(layoutNode.GetViewArrangement()) != previousLayout:
                    layoutManager.setLayout(previousLayout)

    # ----------------------------------------------------------------------
    # SLIA-032: the calibrated LCTF cube - bands, colour preview, pixel spectrum
    #
    # Every cube below is a placeholder fixture laid out like IUMA's calibrated
    # cube, written to a temporary directory. No test reads input/.
    # ----------------------------------------------------------------------

    def test_calibratedCubeIsReadWithItsValuesUnchanged(self) -> None:
        """The reader hands back the stored float32 values and the header's wavelengths."""
        module = self._helperModule("SLIAFlowCalibratedCube")
        with self._fixtureDirectory() as root:
            header, values = self._writeFixtureCalibratedCube(root / self.CALIBRATED_CUBE_NAME)
            cube = module.loadCalibratedCube(header)
            self.assertEqual((cube.name, cube.samples, cube.lines, cube.bands),
                             (self.CALIBRATED_CUBE_NAME, 4, 3, len(self.LCTF_WAVELENGTHS_NM)))
            self.assertEqual(tuple(cube.wavelengths),
                             tuple(float(value) for value in self.LCTF_WAVELENGTHS_NM))

            array = module.readCalibratedCube(cube)
            self.assertEqual(array.dtype, np.float32)
            self.assertEqual(array.shape, values.shape)
            np.testing.assert_array_equal(array, values)

            # Read into a buffer the caller owns, as the volume's own is.
            buffer = np.zeros(values.shape, dtype=np.float32)
            self.assertIs(module.readCalibratedCube(cube, out=buffer), buffer)
            np.testing.assert_array_equal(buffer, values)

    def test_calibratedCubeRejectsIncompatibleContents(self) -> None:
        """A cube the display would misread is refused, each time naming the file."""
        module = self._helperModule("SLIAFlowCalibratedCube")
        full = len(self.LCTF_WAVELENGTHS_NM) * 3 * 4 * 4
        defects = {
            "uint16": dict(dataType=12),
            "bip": dict(interleave="bip"),
            "big-endian": dict(byteOrder=1),
            "header-offset": dict(headerOffset=10),
            "short-file": dict(dataBytes=full - 4),
            "long-file": dict(dataBytes=full + 4),
            "no-wavelengths": dict(wavelengths=None, bands=109),
            "too-few-wavelengths": dict(wavelengths=self.LCTF_WAVELENGTHS_NM[:-1], bands=109),
            # An empty entry beside 109 numbers is still not one number per band.
            "empty-wavelength-entry": dict(wavelengths=self.LCTF_WAVELENGTHS_NM[:50] + ("",)
                                           + self.LCTF_WAVELENGTHS_NM[50:], bands=109),
            "trailing-comma": dict(wavelengths=self.LCTF_WAVELENGTHS_NM + ("",), bands=109),
            "decreasing-wavelengths": dict(wavelengths=tuple(reversed(self.LCTF_WAVELENGTHS_NM))),
            "micrometres": dict(units="Micrometers"),
            "no-data-file": dict(dataSuffix=None),
        }
        with self._fixtureDirectory() as root:
            for name, options in defects.items():
                with self.subTest(defect=name):
                    header, _values = self._writeFixtureCalibratedCube(root / name, **options)
                    with self.assertRaises(module.CalibratedCubeError) as raised:
                        module.loadCalibratedCube(header)
                    self.assertIn(self.CALIBRATED_CUBE_STEM, str(raised.exception),
                                  f"{name} was refused without naming the file")
            with self.assertRaises(module.CalibratedCubeError):
                module.loadCalibratedCube(root / "absent" / f"{self.CALIBRATED_CUBE_STEM}.hdr")

            # A file cut short after the cube was described is refused again at
            # read time rather than reshaped.
            header, _values = self._writeFixtureCalibratedCube(root / "truncated-later")
            cube = module.loadCalibratedCube(header)
            cube.dataPath.write_bytes(b"\0" * 12)
            with self.assertRaises(module.CalibratedCubeError) as raised:
                module.readCalibratedCube(cube)
            self.assertIn("12 bytes", str(raised.exception))

    def test_colourPreviewUsesTheNamedBandsOnAFixedScale(self) -> None:
        """R, G and B are the bands nearest 650, 550 and 470 nm, on one fixed scale.

        The oracle is the card's rule, computed here from the fixture: the band
        index is (wavelength - 460) / 5 on the LCTF grid, reflectance 0 is 0
        and 1.0 and above is 255, rounded half up.
        """
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            cubeNode = widget.logic.cubeNode()
            self.assertIsNotNone(cubeNode, "No cube reached the scene")
            preview = widget.logic.acceptColourPreview(cubeNode)
            try:
                array = np.array(slicer.util.arrayFromVolume(preview))
                values = session["calibratedValues"]
                self.assertEqual(array.dtype, np.uint8)
                self.assertEqual(array.shape, (1, values.shape[1], values.shape[2], 3))
                for channel, wavelength in enumerate(self.PREVIEW_WAVELENGTHS_NM):
                    band = (wavelength - self.LCTF_WAVELENGTHS_NM[0]) // 5
                    expected = np.floor(np.clip(values[band], 0.0, 1.0) * 255.0 + 0.5)
                    with self.subTest(channel="RGB"[channel], wavelength=wavelength):
                        np.testing.assert_array_equal(array[0, :, :, channel],
                                                      expected.astype(np.uint8))
                self.assertGreater(float(values.max()), 1.0,
                                   "The fixture does not exercise values above 1.0")
                self.assertEqual(self._ijkToRasDirections(preview), self.UPRIGHT_LIVE_DIRECTIONS)
                for attribute in ("SLIAFlow.DataOrigin", "SLIAFlow.RecordedCase",
                                  "SLIAFlow.SimulationDetail", "SLIAFlow.CaptureId"):
                    self.assertEqual(preview.GetAttribute(attribute),
                                     cubeNode.GetAttribute(attribute), attribute)
                self.assertIs(widget.logic.colourPreviewNode(), preview)
            finally:
                widget._forgetCube()
            self.assertIsNone(widget.logic.colourPreviewNode(),
                              "The colour preview outlived its cube")

    def _spectrumTableArrays(self, chartNode):
        series = chartNode.GetNthPlotSeriesNode(0)
        self.assertIsNotNone(series, "The chart has no series")
        table = series.GetTableNode()
        self.assertIsNotNone(table, "The series has no table")
        wavelengths = np.array(slicer.util.arrayFromTableColumn(table, series.GetXColumnName()))
        values = np.array(slicer.util.arrayFromTableColumn(table, series.GetYColumnName()))
        return table, wavelengths, values

    def test_pixelSpectrumIsTheStoredValues(self) -> None:
        """A pixel's spectrum is the stored values at that pixel, against the header grid."""
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            cubeNode = widget.logic.cubeNode()
            values = session["calibratedValues"]
            grid = np.array(self.LCTF_WAVELENGTHS_NM, dtype=np.float64)
            try:
                for column, row in ((0, 0), (3, 1), (2, 2)):
                    with self.subTest(column=column, row=row):
                        wavelengths, spectrum = widget.logic.pixelSpectrum(cubeNode, column, row)
                        np.testing.assert_array_equal(wavelengths, grid)
                        np.testing.assert_array_equal(spectrum, values[:, row, column])

                        chart = widget.logic.showPixelSpectrum(cubeNode, column, row)
                        table, plotted, plottedValues = self._spectrumTableArrays(chart)
                        np.testing.assert_array_equal(plotted, grid)
                        np.testing.assert_array_equal(plottedValues, values[:, row, column])
                        self.assertIn("nm", chart.GetXAxisTitle())
                        self.assertIn("Reflectance", chart.GetYAxisTitle())
                        self.assertEqual(table.GetAttribute("SLIAFlow.RecordedCase"),
                                         self.CALIBRATED_CUBE_NAME)
                        self.assertEqual(table.GetAttribute("SLIAFlow.DataOrigin"), "simulated")
                        self.assertEqual(table.GetAttribute("SLIAFlow.CaptureId"),
                                         cubeNode.GetAttribute("SLIAFlow.CaptureId"))
                with self.assertRaises(IndexError):
                    widget.logic.pixelSpectrum(cubeNode, 4, 0)
            finally:
                widget._forgetCube()

    def test_cubeIsShownEvenWhenUc1IsRefused(self) -> None:
        """The cube does not need UC1: a refused UC1 run still shows it."""
        with self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            session["executable"].unlink()
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            self.assertIn("build-uc1.ps1", widget.ui.statusLabel.text)
            self.assertEqual(session["processes"], [], "UC1 started without its executable")
            node = widget.logic.cubeNode()
            self.assertIsNotNone(node, "A refused UC1 case kept the cube off the panel")
            self.assertEqual(node.GetAttribute("SLIAFlow.CaptureId"), widget._captureId)

    def test_uc1FilesUnlikeTheirIdentityRefuseTheRunAndShowTheCube(self) -> None:
        """SLIA-042: the measured build's name does not carry over to files rebuilt or edited since."""
        for fileName in ("stratum.opt.intermediate.exe", "parameters.txt"):
            with self.subTest(changed=fileName), self._captureSession() as session:
                widget = session["widget"]
                self._startFakeCamera(session)
                path = Path(session["buildRoot"]) / "gpu_single_bsq" / "source" / fileName
                path.write_bytes(path.read_bytes() + b"rebuilt or edited since\n")
                self._showFrame(session, 30)
                widget._onCaptureClicked()
                status = widget.ui.statusLabel.text
                for fragment in (fileName, self.UC1_BUILD_IDENTITY_FILE_NAME, "build-uc1.ps1"):
                    self.assertIn(fragment, status)
                self.assertEqual(session["processes"], [], "UC1 started on files it was not measured with")
                self.assertIsNotNone(widget.logic.cubeNode(), "A refused UC1 run kept the cube off the panel")

    @contextlib.contextmanager
    def _capturedPresentation(self, *, finish=True, prepare=None):
        """A capture session with the six-panel layout active and one Capture made."""
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            self.skipTest("Requires the maintained headful Slicer test target")
        layoutNode = layoutManager.layoutLogic().GetLayoutNode()
        previousLayout = int(layoutNode.GetViewArrangement())
        with self._captureSession() as session:
            widget = session["widget"]
            try:
                self.assertTrue(widget._activatePresentation())
                if prepare is not None:
                    prepare(session)
                self._startFakeCamera(session)
                self._showFrame(session, 30)
                widget._onCaptureClicked()
                if finish:
                    self._finishCapture(session, seed=31)
                yield session, layoutManager
            finally:
                widget._forgetResult()
                widget._forgetCube()
                widget._deactivatePresentation(restore=True)
                if int(layoutNode.GetViewArrangement()) != previousLayout:
                    layoutManager.setLayout(previousLayout)

    def _waitForCaption(self, widget, layoutManager, viewName, fragments):
        sliceWidget = layoutManager.sliceWidget(viewName)
        sliceWidget.mrmlSliceNode().Modified()
        self._waitForUi(
            lambda: all(fragment in widget.panelCaption(viewName) for fragment in fragments),
            f"the {viewName} caption to read {fragments!r}",
        )
        actor = widget._panelCaptionActors.get(viewName)
        self.assertIsNotNone(actor, f"{viewName} has no caption actor")
        self.assertEqual(actor.GetInput(), widget.panelCaption(viewName))
        self._waitForUi(
            lambda: bool(widget._sliceViewRenderer(sliceWidget).HasViewProp(actor)),
            f"the caption to reach the {viewName} renderer",
        )

    @staticmethod
    def _bandOffset(node, band):
        matrix = vtk.vtkMatrix4x4()
        node.GetIJKToRASMatrix(matrix)
        return matrix.MultiplyPoint((0.0, 0.0, float(band), 1.0))[2]

    def test_cubeCaptionNamesTheBandAndItsWavelength(self) -> None:
        """Scrolling HS Cube shows the band number and its wavelength on the view."""
        with self._capturedPresentation() as (session, layoutManager):
            widget = session["widget"]
            node = widget.logic.cubeNode()
            bands = len(self.LCTF_WAVELENGTHS_NM)
            middle = bands // 2
            # The panel opens at the middle band.
            self._waitForCaption(widget, layoutManager, widget.CUBE_VIEW_NAME, (
                f"Band {middle + 1} of {bands} - {self.LCTF_WAVELENGTHS_NM[middle]} nm",))
            sliceLogic = layoutManager.sliceWidget(widget.CUBE_VIEW_NAME).sliceLogic()
            for band in (0, 38, bands - 1):
                with self.subTest(band=band):
                    sliceLogic.SetSliceOffset(self._bandOffset(node, band))
                    self._waitForCaption(widget, layoutManager, widget.CUBE_VIEW_NAME, (
                        f"Band {band + 1} of {bands} - {self.LCTF_WAVELENGTHS_NM[band]} nm",))

    def test_colourPreviewCaptionNamesItsWavelengths(self) -> None:
        """Colour preview replaces the bands on HS Cube and says what it is."""
        with self._capturedPresentation() as (session, layoutManager):
            widget = session["widget"]
            composite = layoutManager.sliceWidget(
                widget.CUBE_VIEW_NAME).sliceLogic().GetSliceCompositeNode()
            selector = widget.ui.cubeDisplaySelector
            self.assertEqual(selector.currentIndex, 0, "HS Cube does not open on the bands")
            try:
                selector.setCurrentIndex(1)
                preview = widget.logic.colourPreviewNode()
                self.assertIsNotNone(preview, "Choosing the colour preview built none")
                self.assertEqual(composite.GetBackgroundVolumeID(), preview.GetID())
                self._waitForCaption(widget, layoutManager, widget.CUBE_VIEW_NAME, (
                    "R 650 nm", "G 550 nm", "B 470 nm", "band composite, not a photograph",
                    self.CALIBRATED_CUBE_NAME))
                selector.setCurrentIndex(0)
                self.assertEqual(composite.GetBackgroundVolumeID(),
                                 widget.logic.cubeNode().GetID())
                self._waitForCaption(widget, layoutManager, widget.CUBE_VIEW_NAME, ("Band ",))
            finally:
                selector.setCurrentIndex(0)

    def test_clickedCubePixelIsThePixelUnderTheCursor(self) -> None:
        """A click on HS Cube plots the pixel drawn under it, and says whose values they are."""
        with self._capturedPresentation() as (session, layoutManager):
            widget = session["widget"]
            node = widget.logic.cubeNode()
            values = session["calibratedValues"]
            cubeWidget = layoutManager.sliceWidget(widget.CUBE_VIEW_NAME)
            sliceView = cubeWidget.sliceView()
            cubeWidget.sliceLogic().SetSliceOffset(self._bandOffset(node, 10))
            matrix = vtk.vtkMatrix4x4()
            node.GetIJKToRASMatrix(matrix)

            def xyzOf(column, row):
                ras = matrix.MultiplyPoint((float(column), float(row), 10.0, 1.0))[:3]
                return list(sliceView.convertRASToXYZ(list(ras)))

            chart = None
            for column, row in ((0, 0), (3, 2), (1, 2)):
                with self.subTest(column=column, row=row):
                    widget._pickCubePixelAtXYZ(xyzOf(column, row))
                    chartID = widget._spectrumPlotWidget.mrmlPlotViewNode().GetPlotChartNodeID()
                    chart = slicer.mrmlScene.GetNodeByID(chartID)
                    self.assertIsNotNone(chart, "The plot shows no chart")
                    _table, _wavelengths, plotted = self._spectrumTableArrays(chart)
                    np.testing.assert_array_equal(plotted, values[:, row, column])
                    label = widget.ui.spectrumLabel.text
                    self.assertIn(self.CALIBRATED_CUBE_NAME, label)
                    self.assertIn("stored values", label)

            widget._pickCubePixelAtXYZ(xyzOf(-6, 1))
            self.assertIn("outside", widget.ui.spectrumLabel.text.lower())
            _table, _wavelengths, plotted = self._spectrumTableArrays(chart)
            np.testing.assert_array_equal(plotted, values[:, 2, 1],
                                          "A click outside the cube replaced the spectrum")

    def test_panelsNameTheCubeTheyShow(self) -> None:
        """HS Cube and Tumour Delineation both name the one cube, in operator words."""
        with self._capturedPresentation() as (session, layoutManager):
            widget = session["widget"]
            self._waitForCaption(widget, layoutManager, widget.CUBE_VIEW_NAME,
                                 (self.CALIBRATED_CUBE_NAME,))
            self._waitForCaption(widget, layoutManager, widget.RESULT_VIEW_NAME,
                                 (self.CALIBRATED_CUBE_NAME,))
            for viewName in (widget.CUBE_VIEW_NAME, widget.RESULT_VIEW_NAME):
                lowered = widget.panelCaption(viewName).lower()
                for word in self.PANEL_TEXT_FORBIDDEN_WORDS:
                    with self.subTest(view=viewName, word=word):
                        self.assertNotIn(word, lowered)

    def test_unreadableCubeIsExplainedOnThePanel(self) -> None:
        """A cube that cannot be read says why on HS Cube, and UC1 is not run on it.

        Capture refuses a bad cube before freezing (SLIA-040), so the cube is
        truncated after that check, as when it is written to during Capture.
        """
        def truncate(session):
            logic = session["widget"].logic
            saveSnapshot = logic.saveSnapshot

            def truncateThenSave(*arguments, **options):
                data = session["calibratedHeader"].with_suffix(".dat")
                data.write_bytes(data.read_bytes()[:-4])
                return saveSnapshot(*arguments, **options)

            logic.saveSnapshot = truncateThenSave
            # The logic outlives this test.
            self.addCleanup(vars(logic).pop, "saveSnapshot", None)

        with self._capturedPresentation(finish=False, prepare=truncate) as (session, _layout):
            widget = session["widget"]
            self.assertIsNone(widget.logic.cubeNode())
            self.assertEqual(session["processes"], [], "UC1 ran on a cube that cannot be read")
            self.assertIn(f"{self.CALIBRATED_CUBE_STEM}.dat", widget.ui.statusLabel.text)
            message = widget.panelMessage(widget.CUBE_VIEW_NAME)
            self.assertIn(f"{self.CALIBRATED_CUBE_STEM}.dat", message)
            self.assertIn("bytes", message)
            for word in self.PANEL_TEXT_FORBIDDEN_WORDS:
                self.assertNotIn(word, message.lower())

    # ----------------------------------------------------------------------
    # SLIA-035: the Connections section
    #
    # The state words, the defaults and the wording checked here are the ones
    # the SLIA-035 card specifies; they are written out rather than imported,
    # so the module and its tests cannot drift together. Every cube is a test
    # fixture that stands for no imagery.
    # ----------------------------------------------------------------------

    STATE_NOT_CONNECTED = "Not connected"
    STATE_WAITING = "Waiting for the app"
    STATE_NOT_RUNNING = "App not running"
    STATE_CONNECTED = "Connected"
    STATE_RECEIVING = "Receiving"
    STATE_CUBE_COMPLETE = "Cube complete"
    STATE_CUBE_INCOMPLETE = "Cube incomplete"
    STATE_ERROR = "Error"
    STAND_IN_MARK = " (stand-in)"
    # docs/hardware/acquisition_app_and_hardware.md section 4.
    APP_PORTS = {"LiveView": 18944, "Stereo": 18945, "HS Cube": 18946}
    # The band count of IUMA's LCTF captures (ADR-0004 context).
    DEFAULT_EXPECTED_BANDS = 109
    # vtkMRMLIGTLConnectorNode.h at the pinned commit: StateOff, StateWaitConnection,
    # StateConnected; TypeNotDefined, TypeServer, TypeClient.
    IGTL_STATE_OFF, IGTL_STATE_WAITING, IGTL_STATE_CONNECTED = 0, 1, 2
    IGTL_TYPE_CLIENT = 2
    CONNECTION_TIMEOUT_SEC = 20.0
    # What the stand-in prints once its three ports are open (iuma_app_standin.main).
    STAND_IN_READY_LINE = "[stand-in] ready. Press Ctrl+C to stop."
    # Its refusal of a port another socket listens on (igtl_transport.portInUseMessage).
    STAND_IN_PORT_TAKEN = "is already being served by"
    STAND_IN_START_ATTEMPTS = 3

    def _connectionsModule(self):
        return self._helperModule("SLIAFlowConnections")

    def _observation(self, moment, *, name="HsCube", size=(4, 3, 1), components=1,
                     scalarType="float32", band=None, wavelength=None, simulated=False,
                     messageType="IMAGE"):
        return self._connectionsModule().MessageObservation(
            time=moment, deviceName=name, messageType=messageType, size=size,
            components=components, scalarType=scalarType, bandNumber=band,
            wavelengthNm=wavelength, simulated=simulated)

    def _monitor(self, channel="HS Cube", *, expectedBands=5, host="127.0.0.1", port=18946):
        return self._connectionsModule().ChannelMonitor(
            channel, host, port, expectedBands=expectedBands)

    def _connectedMonitor(self, channel="HS Cube", **options):
        monitor = self._monitor(channel, **options)
        monitor.setConnectorState(self.IGTL_STATE_CONNECTED, now=0.0)
        return monitor

    def _progress(self, received, declared=None, *, complete=False, incomplete=None,
                  previous=None):
        return self._helperModule("SLIAFlowReceivedCube").CubeProgress(
            received, declared, complete, incomplete, previous)

    # --- The row model, without a network --------------------------------

    def test_channelMonitorStatesFollowTheConnector(self) -> None:
        monitor = self._monitor("LiveView", port=18944)
        self.assertEqual(monitor.row(now=0.0).state, self.STATE_NOT_CONNECTED)

        monitor.setConnectorState(self.IGTL_STATE_WAITING, now=10.0)
        self.assertEqual(monitor.row(now=12.9).state, self.STATE_WAITING)
        row = monitor.row(now=13.0)
        self.assertEqual(row.state, self.STATE_NOT_RUNNING)
        self.assertIn("127.0.0.1:18944", row.detail)
        self.assertIn("keeps trying", row.detail)

        monitor.setConnectorState(self.IGTL_STATE_CONNECTED, now=14.0)
        self.assertEqual(monitor.row(now=14.0).state, self.STATE_CONNECTED)
        monitor.messageReceived(self._observation(15.0, name="LiveView", components=3,
                                                  scalarType="uint8"))
        self.assertEqual(monitor.row(now=16.9).state, self.STATE_RECEIVING)
        self.assertEqual(monitor.row(now=17.1).state, self.STATE_CONNECTED)

        # A lost connection is waiting again, timed from when it was lost.
        monitor.setConnectorState(self.IGTL_STATE_WAITING, now=20.0)
        self.assertEqual(monitor.row(now=21.0).state, self.STATE_WAITING)
        self.assertEqual(monitor.row(now=23.5).state, self.STATE_NOT_RUNNING)

        monitor.setConnectorState(self.IGTL_STATE_OFF, now=30.0)
        self.assertEqual(monitor.row(now=30.0).state, self.STATE_NOT_CONNECTED)

    def test_channelMonitorDescribesTheLastMessage(self) -> None:
        live = self._connectedMonitor("LiveView", port=18944)
        live.messageReceived(self._observation(10.0, name="LiveView", size=(1080, 1080, 1),
                                               components=3, scalarType="uint8"))
        row = live.row(now=10.3)
        self.assertEqual((row.port, row.channel), ("18944", "LiveView"))
        self.assertEqual(row.lastMessage, "LiveView - IMAGE 1080 x 1080 x 3 uint8 - 0.3 s ago")

        cube = self._connectedMonitor(expectedBands=109)
        cube.messageReceived(self._observation(10.0, size=(1080, 1080, 1), band=57,
                                               wavelength=740.0))
        self.assertEqual(cube.row(now=10.3).lastMessage,
                         "HsCube - IMAGE 1080 x 1080 float32 - band 57, 740 nm - 0.3 s ago")

    def test_channelMonitorMeasuresTheMessageRate(self) -> None:
        live = self._connectedMonitor("LiveView", port=18944)
        self.assertEqual(live.row(now=0.0).received, "-")
        for index in range(10):
            live.messageReceived(self._observation(index * 0.1, name="LiveView", components=3,
                                                   scalarType="uint8"))
        self.assertEqual(live.row(now=0.95).received, "10.0 frames/s")
        # Only the last 5 s count.
        self.assertEqual(live.row(now=7.0).received, "-")

        cube = self._connectedMonitor(expectedBands=109)
        for index in range(5):
            cube.messageReceived(self._observation(index * 0.5, band=index + 1))
        cube.setCubeProgress(self._progress(5, 109))
        self.assertEqual(cube.row(now=2.1).received, "5 / 109 bands - 2.0 bands/s")

    def test_channelMonitorFollowsTheCubeProgress(self) -> None:
        """SLIA-036: the HS Cube row says what the reader's assembler holds."""
        cube = self._connectedMonitor(expectedBands=109)
        row = cube.row(now=0.5)
        self.assertEqual((row.state, row.received), (self.STATE_CONNECTED, "0 / 109 bands"))

        # The band count the messages declare replaces the setting.
        cube.messageReceived(self._observation(1.0, band=7))
        cube.setCubeProgress(self._progress(7, 12))
        row = cube.row(now=1.5)
        self.assertEqual(row.state, self.STATE_RECEIVING)
        self.assertTrue(row.received.startswith("7 / 12 bands"), row.received)

        cube.setCubeProgress(self._progress(7, 12, incomplete="Missing bands: 3, 5, 9-11."))
        row = cube.row(now=16.0)
        self.assertEqual(row.state, self.STATE_CUBE_INCOMPLETE)
        self.assertIn("Missing bands: 3, 5, 9-11.", row.detail)

        cube.messageRefused(self._observation(17.0, name="HsCube", messageType="STRING",
                                              size=None, components=None, scalarType=None),
                            "a STRING message, not an IMAGE")
        row = cube.row(now=17.1)
        self.assertEqual(row.state, self.STATE_ERROR)
        self.assertIn("Refused a STRING message, not an IMAGE", row.detail)
        self.assertIn("unchanged", row.detail)

        # An accepted band clears the refusal; the cube thrown away is still named.
        cube.messageReceived(self._observation(18.0, band=1))
        cube.setCubeProgress(self._progress(1, 12, previous="Missing bands: 3."))
        row = cube.row(now=18.1)
        self.assertEqual(row.state, self.STATE_RECEIVING)
        self.assertIn("previous cube was incomplete", row.detail)
        self.assertIn("Missing bands: 3.", row.detail)

        cube.setCubeProgress(self._progress(12, 12, complete=True))
        row = cube.row(now=18.2)
        self.assertEqual(row.state, self.STATE_CUBE_COMPLETE)
        self.assertEqual(row.detail, "")
        self.assertTrue(row.received.startswith("12 / 12 bands"), row.received)

    def test_channelMonitorNamesMissingBandsWhenTheAppLeaves(self) -> None:
        """SLIA-036: a connection that closed mid-cube still names the bands the cube lacked."""
        cube = self._connectedMonitor(expectedBands=12)
        cube.messageReceived(self._observation(1.0, band=5))
        cube.setCubeProgress(self._progress(5, 12))
        # As the reader reports it: waiting again, the half cube thrown away.
        cube.setConnectorState(self.IGTL_STATE_WAITING, now=2.0)
        cube.setCubeProgress(self._progress(5, 12, incomplete="Missing bands: 6-12."))
        row = cube.row(now=2.5)
        self.assertEqual(row.state, self.STATE_WAITING)
        self.assertIn("last cube was incomplete", row.detail)
        self.assertIn("Missing bands: 6-12.", row.detail)
        row = cube.row(now=5.5)
        self.assertEqual(row.state, self.STATE_NOT_RUNNING)
        self.assertIn("Nothing answers on 127.0.0.1:18946", row.detail)
        self.assertIn("Missing bands: 6-12.", row.detail)

        # A connection that closed after a complete cube has nothing to add.
        complete = self._connectedMonitor(expectedBands=12)
        complete.setCubeProgress(self._progress(12, 12, complete=True))
        complete.setConnectorState(self.IGTL_STATE_WAITING, now=2.0)
        self.assertEqual(complete.row(now=2.5).detail, "")

    def test_channelMonitorMarksTheStandIn(self) -> None:
        live = self._connectedMonitor("LiveView", port=18944)
        live.messageReceived(self._observation(1.0, name="LiveView", components=3,
                                               scalarType="uint8", simulated=True))
        self.assertEqual(live.row(now=1.1).state, self.STATE_RECEIVING + self.STAND_IN_MARK)
        live.messageReceived(self._observation(2.0, name="LiveView", components=3,
                                               scalarType="uint8"))
        self.assertEqual(live.row(now=2.1).state, self.STATE_RECEIVING)

    def test_channelMonitorForgetsThePreviousConnection(self) -> None:
        cube = self._connectedMonitor(expectedBands=3)
        for band in (1, 2, 3):
            cube.messageReceived(self._observation(float(band), band=band, simulated=True))
        cube.setCubeProgress(self._progress(3, 3, complete=True))
        self.assertEqual(cube.row(now=3.1).state, self.STATE_CUBE_COMPLETE + self.STAND_IN_MARK)

        # A lost connection still shows what it last delivered.
        cube.setConnectorState(self.IGTL_STATE_WAITING, now=4.0)
        self.assertTrue(cube.row(now=4.1).received.startswith("3 / 3 bands"))

        # A new connection may be another sender, so nothing is carried over.
        cube.setConnectorState(self.IGTL_STATE_CONNECTED, now=8.0)
        row = cube.row(now=8.1)
        self.assertEqual(row.state, self.STATE_CONNECTED)
        self.assertEqual(row.lastMessage, "-")
        self.assertEqual(row.received, "0 / 3 bands")
        cube.messageReceived(self._observation(9.0, band=1))
        cube.setCubeProgress(self._progress(1, 3))
        row = cube.row(now=9.1)
        self.assertEqual(row.state, self.STATE_RECEIVING)
        self.assertEqual(row.received, "1 / 3 bands")

        live = self._connectedMonitor("LiveView", port=18944)
        live.messageReceived(self._observation(1.0, name="LiveView", components=3,
                                               scalarType="uint8", simulated=True))
        live.setConnectorState(self.IGTL_STATE_WAITING, now=2.0)
        live.setConnectorState(self.IGTL_STATE_CONNECTED, now=6.0)
        self.assertEqual(live.row(now=6.1).state, self.STATE_CONNECTED)

    def test_connectionsWithoutOpenIGTLinkSayWhy(self) -> None:
        connections = self._connectionsModule().SLIAFlowConnections(
            openIGTLinkAvailable=lambda: False)
        connections.configure("127.0.0.1", dict(self.APP_PORTS), self.DEFAULT_EXPECTED_BANDS)
        self.assertFalse(connections.connect())
        self.assertFalse(connections.connected)
        rows = connections.rows()
        self.assertEqual([row.channel for row in rows], list(self.APP_PORTS))
        for row in rows:
            with self.subTest(channel=row.channel):
                self.assertEqual(row.state, self.STATE_ERROR)
                self.assertIn("OpenIGTLink is not available", row.detail)

    def test_connectionsRefuseConflictingSettings(self) -> None:
        self.assertTrue(hasattr(slicer, "vtkMRMLIGTLConnectorNode"),
                        "OpenIGTLinkIF is not loaded; run-slicer-tests.ps1 must load it")
        connections = self._connectionsModule().SLIAFlowConnections()
        for host, ports, fragment in (
            ("127.0.0.1", {"LiveView": 18944, "Stereo": 18944, "HS Cube": 18946}, "18944"),
            ("  ", dict(self.APP_PORTS), "host"),
        ):
            with self.subTest(host=host, ports=ports):
                connections.configure(host, ports, self.DEFAULT_EXPECTED_BANDS)
                self.assertFalse(connections.connect())
                self.assertEqual(connections.connectorNodes(), [])
                self.assertEqual(
                    [node.GetName() for node in slicer.util.getNodesByClass("vtkMRMLIGTLConnectorNode")
                     if node.GetState() != self.IGTL_STATE_OFF], [])
                self.assertIn(self.STATE_ERROR, {row.state for row in connections.rows()})
                self.assertTrue(any(fragment in row.detail for row in connections.rows()))

    # --- Real connectors ---------------------------------------------------

    def test_openIGTLinkIFIsLoaded(self) -> None:
        """The connector tests below must run, never pass by being skipped."""
        self.assertTrue(hasattr(slicer, "vtkMRMLIGTLConnectorNode"),
                        "OpenIGTLinkIF is not loaded in this Slicer")
        self.assertIn("OpenIGTLinkIF", slicer.util.modulePath("OpenIGTLinkIF"))

    @staticmethod
    def _freeBasePort() -> int:
        """A port P such that P, P + 1 and P + 2 are free at this moment."""
        import socket
        for _attempt in range(50):
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                base = probe.getsockname()[1]
            if base + 2 > 65535:
                continue
            held = []
            try:
                for offset in range(3):
                    candidate = socket.socket()
                    held.append(candidate)
                    candidate.bind(("127.0.0.1", base + offset))
            except OSError:
                continue
            finally:
                for candidate in held:
                    candidate.close()
            return base
        raise AssertionError("No three consecutive free local ports were found.")

    def _startVenvPython(self, arguments, description, readyLine,
                         folder="simulators") -> VenvProcess:
        """Start the repository .venv Python in tools/`folder` and wait until it is ready,
        has ended, or times out.

        Ready means it printed `readyLine` as a whole line and still runs. The
        result says which in `ready`; a start that is not ready does not fail
        here, so that the caller can report it or start again.
        """
        uc1Run = self._helperModule("SLIAFlowUc1Run")
        root = uc1Run.findRepositoryRoot(Path(__file__))
        python = root / ".venv" / "Scripts" / "python.exe"
        if not python.is_file():
            self.fail(f"{description} runs under the repository .venv, and {python} is missing.")
        # Slicer's own PYTHONHOME and PYTHONPATH would make the .venv
        # interpreter load Slicer's standard library.
        environment = {key: value for key, value in os.environ.items()
                       if not key.upper().startswith("PYTHON")}
        environment["PYTHONUNBUFFERED"] = "1"
        started = VenvProcess(subprocess.Popen(
            [str(python)] + arguments, cwd=str(root / "tools" / folder),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=environment,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)), description)
        deadline = time.monotonic() + self.CONNECTION_TIMEOUT_SEC
        while started.process.poll() is None and time.monotonic() < deadline:
            if started.printed(readyLine):
                # Printed, and still running when it was seen.
                started.ready = started.process.poll() is None
                break
            time.sleep(0.05)
        return started

    @contextlib.contextmanager
    def _reportingVenvPython(self, started: VenvProcess):
        """Stop `started` after the block; a failure in the block also shows its state and output."""
        try:
            yield started
        except AssertionError as failure:
            # The same exception and traceback, with the process's side added.
            message = str(failure.args[0]) if failure.args else ""
            failure.args = (f"{message}\n\n{started.report()}",)
            raise
        finally:
            started.stop()

    def _writeFixtureRawCube(self, folder: Path, *, bands=5, samples=4, lines=3):
        """A placeholder uint16 cube laid out like the raw cube the app sends today."""
        folder.mkdir(parents=True, exist_ok=True)
        values = ((np.arange(bands * lines * samples) * 37) % 4096).astype("<u2").reshape(
            bands, lines, samples)
        header = folder / "raw_data.hdr"
        header.write_text(
            "ENVI\n"
            f"samples = {samples}\nlines = {lines}\nbands = {bands}\nheader offset = 0\n"
            "data type = 12\ninterleave = bsq\nbyte order = 0\n"
            "wavelength = {" + ", ".join(str(value) for value in self.LCTF_WAVELENGTHS_NM[:bands])
            + "}\n", encoding="ascii")
        values.tofile(folder / "raw_data.dat")
        return header, values

    @contextlib.contextmanager
    def _runningStandIn(self, *, bands=5, dropBands="", bandInterval=0.05, frameRate=20,
                        appHeader=False, raw=False, basePort=None, samples=4, lines=3):
        """The stand-in for IUMA's app, from the repository .venv, on free ports.

        `appHeader` sends HsCube exactly as the app does (SLIA-036), `raw` a
        uint16 cube, and `basePort` reuses a port pair a test already knows.
        `samples` and `lines` size a calibrated cube.

        Ports this fixture chose can be taken by another process before the
        stand-in opens them; it then starts again on other ports, and says so.
        """
        with self._fixtureDirectory() as folder:
            if raw:
                header, values = self._writeFixtureRawCube(folder / "cube", bands=bands)
            else:
                header, values = self._writeFixtureCalibratedCube(
                    folder / "cube", wavelengths=self.LCTF_WAVELENGTHS_NM[:bands],
                    samples=samples, lines=lines)
            options = ["--frame-rate", str(frameRate), "--band-interval", str(bandInterval),
                       "--cube-interval", "600"]
            if dropBands:
                options += ["--drop-bands", dropBands]
            if appHeader:
                options.append("--app-header")
            retries = []
            attempts = self.STAND_IN_START_ATTEMPTS if basePort is None else 1
            for attempt in range(1, attempts + 1):
                port = self._freeBasePort() if basePort is None else basePort
                started = self._startVenvPython(
                    ["-m", "stratum_sim.iuma_app_standin", "--cube", str(header),
                     "--base-port", str(port)] + options,
                    "The stand-in", self.STAND_IN_READY_LINE)
                if started.ready:
                    break
                # Before stop(), which would end a stand-in still starting.
                timedOut = started.process.poll() is None
                report = started.report()
                started.stop()
                portTaken = (not timedOut and started.process.returncode == 1
                             and self.STAND_IN_PORT_TAKEN in "".join(started.lines))
                if not (portTaken and attempt < attempts):
                    within = f" within {self.CONNECTION_TIMEOUT_SEC:g} s" if timedOut else ""
                    self.fail(f"The stand-in did not start on 127.0.0.1:{port} to {port + 2}"
                              f"{within}.\n{report}")
                retry = (f"The stand-in could not open 127.0.0.1:{port} to {port + 2}: one was "
                         "taken after this test found them free. Starting it again on other "
                         f"ports ({attempt + 1} of {attempts}).\n{report}")
                print(retry, flush=True)
                retries.append(retry)
            with self._reportingVenvPython(started):
                yield {"basePort": port, "values": values, "output": started.lines,
                       "retries": retries, "process": started}

    def test_standInStartReportsATakenPort(self) -> None:
        """SLIA-054: a stand-in that could not open its ports never counts as started.

        Its refusal says "already being served", which holds "ready".
        """
        import socket

        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen(1)
            taken = holder.getsockname()[1]
            refusal = f"127.0.0.1:{taken} {self.STAND_IN_PORT_TAKEN}"

            with self.subTest(port="passed by the test"):
                began = time.monotonic()
                with self.assertRaises(AssertionError) as caught, self._runningStandIn(
                        basePort=taken):
                    pass
                self.assertLess(time.monotonic() - began, self.CONNECTION_TIMEOUT_SEC / 2)
                message = str(caught.exception)
                self.assertIn(refusal, message)
                self.assertIn("has ended with exit code 1", message)
                self.assertNotIn(self.STAND_IN_READY_LINE, message)

            with self.subTest(port="chosen by the fixture"):
                choices = [taken]

                def freeBasePort():
                    return choices.pop() if choices else type(self)._freeBasePort()

                self._freeBasePort = freeBasePort
                printed = io.StringIO()
                try:
                    with contextlib.redirect_stdout(printed), self._runningStandIn() as standIn:
                        # Other processes may take a later choice too; only the
                        # first retry is this test's own.
                        retries = "\n".join(standIn["retries"]) or "(no retry)"
                        self.assertNotEqual(standIn["basePort"], taken, retries)
                        self.assertGreaterEqual(len(standIn["retries"]), 1, retries)
                        retry = standIn["retries"][0]
                        self.assertIn(refusal, retry, retries)
                        self.assertIn(f"(2 of {self.STAND_IN_START_ATTEMPTS})", retry, retries)
                        self.assertIn(self.STAND_IN_READY_LINE + "\n", "".join(standIn["output"]),
                                      retries)
                finally:
                    del self._freeBasePort
                self.assertIn(retry, printed.getvalue())

            with self.subTest(port="taken at every start"):
                choices = []

                def alwaysTaken():
                    choices.append(taken)
                    return taken

                self._freeBasePort = alwaysTaken
                printed = io.StringIO()
                try:
                    with self.assertRaises(AssertionError) as caught, contextlib.redirect_stdout(
                            printed), self._runningStandIn():
                        pass
                finally:
                    del self._freeBasePort
                attempts = self.STAND_IN_START_ATTEMPTS
                retries = printed.getvalue() or "(no retry)"
                message = str(caught.exception)
                self.assertEqual(len(choices), attempts, retries)
                for attempt in range(2, attempts + 1):
                    self.assertIn(f"({attempt} of {attempts})", retries, retries)
                self.assertEqual(retries.count(refusal), attempts - 1, retries)
                self.assertTrue(message.startswith(
                    f"The stand-in did not start on 127.0.0.1:{taken} to {taken + 2}.\n"), message)
                self.assertIn(refusal, message)
                self.assertIn("has ended with exit code 1", message)

    def test_helperFailureShowsItsOutput(self) -> None:
        """SLIA-054: a failure while a helper process runs shows its state and its output.

        The helper ends only once the test creates its release file, so a test
        that sees the ready line late still finds the helper running.
        """
        readyLine = "[helper] ready"
        script = (f"import os, sys, time\nprint({readyLine!r})\n"
                  "while not os.path.exists(sys.argv[1]):\n    time.sleep(0.05)\n"
                  "print('the helper ends here')\nsys.exit(3)\n")
        for released, state in ((False, "is still running"),
                                (True, "has ended with exit code 3")):
            with self.subTest(state=state), self._fixtureDirectory() as folder:
                release = folder / "release"
                started = self._startVenvPython(["-c", script, str(release)], "The helper",
                                                readyLine)
                try:
                    self.assertTrue(started.ready, started.report())
                    with self.assertRaises(AssertionError) as caught, self._reportingVenvPython(
                            started):
                        if released:
                            release.touch()
                            started.process.wait(timeout=self.CONNECTION_TIMEOUT_SEC)
                        self.fail("Timed out waiting for the helper's message.")
                finally:
                    started.stop()
                message = str(caught.exception)
                self.assertTrue(message.startswith("Timed out waiting for the helper's message."),
                                message)
                self.assertIn(f"The helper {state}. Its output:\n{readyLine}\n", message)
                self.assertEqual("the helper ends here" in message, released, message)

    def test_standInStartReportsATimeout(self) -> None:
        """SLIA-054: a stand-in that runs but never gets ready fails its start, and is stopped.

        A helper takes the stand-in's place: it prints a known line, then
        stalls without ever printing the ready line.
        """
        diagnostic = "[stand-in] a known line before stalling"
        stalling = (f"import time\nprint({diagnostic!r})\n"
                    "while True:\n    time.sleep(0.05)\n")
        self.CONNECTION_TIMEOUT_SEC = 5.0
        startedOnes, reports = [], []

        def startVenvPython(arguments, description, readyLine):
            started = type(self)._startVenvPython(self, ["-c", stalling], description, readyLine)
            # Stopped even if the fixture no longer stops it; the check below
            # runs first, so the fixture still has to.
            self.addCleanup(started.stop)
            report = started.report

            def recordedReport():
                reports.append(report())
                return reports[-1]

            started.report = recordedReport
            startedOnes.append(started)
            return started

        self._startVenvPython = startVenvPython
        try:
            with self.assertRaises(AssertionError) as caught, self._runningStandIn():
                pass
        finally:
            del self._startVenvPython, self.CONNECTION_TIMEOUT_SEC
        message = str(caught.exception)
        self.assertEqual(len(startedOnes), 1, "A start that timed out was tried again.")
        self.assertIsNotNone(startedOnes[0].process.poll(), "The stand-in was left running.")
        self.assertTrue(message.startswith("The stand-in did not start on 127.0.0.1:"), message)
        self.assertIn(" within 5 s.\n", message)
        self.assertIn(f"Its output:\n{diagnostic}\n", message)
        self.assertEqual(len(reports), 1)
        self.assertIn("The stand-in is still running. Its output:\n", reports[0])
        self.assertTrue(message.endswith(reports[0]), message)

    @contextlib.contextmanager
    def _connectionSettings(self, widget, **values):
        """Set the Connections settings for one test and put the previous ones back."""
        widget.initializeParameterNode()
        parameters = widget._parameterNode
        names = ("igtlHost", "liveViewPort", "stereoPort", "hsCubePort", "expectedBands")
        previous = {name: getattr(parameters, name) for name in names}
        connections = widget.logic.connections
        timings = {name: getattr(connections, name)
                   for name in ("notRunningGraceSec", "cubeIdleSec")}
        try:
            for name, value in values.items():
                if name in timings:
                    setattr(connections, name, value)
                else:
                    setattr(parameters, name, value)
            widget._refreshConnections()
            yield parameters
        finally:
            if connections.connected:
                widget._onConnectClicked()
            for name, value in timings.items():
                setattr(connections, name, value)
            widget.initializeParameterNode()
            for name, value in previous.items():
                setattr(widget._parameterNode, name, value)
            widget._refreshConnections()

    @staticmethod
    def _standInSettings(standIn, **values):
        base = standIn["basePort"]
        values.setdefault("liveViewPort", base)
        values.setdefault("stereoPort", base + 1)
        values.setdefault("hsCubePort", base + 2)
        values.setdefault("expectedBands", 5)
        return values

    @staticmethod
    def _connectionRows(widget) -> list:
        table = widget.ui.connectionsTable
        keys = ("port", "channel", "state", "lastMessage", "received")
        rows = []
        for row in range(table.rowCount):
            cells = [table.item(row, column) for column in range(len(keys))]
            rows.append({key: (cell.text() if cell is not None else "")
                         for key, cell in zip(keys, cells, strict=True)})
        return rows

    def _rowFor(self, widget, channel):
        for row in self._connectionRows(widget):
            if row["channel"] == channel:
                return row
        return None

    def _waitForRow(self, widget, channel, predicate, description):
        deadline = time.monotonic() + self.CONNECTION_TIMEOUT_SEC
        while time.monotonic() < deadline:
            slicer.app.processEvents()
            widget._refreshConnections()
            row = self._rowFor(widget, channel)
            if row is not None and predicate(row):
                return row
            time.sleep(0.01)
        self.fail(f"Timed out waiting for {description}; rows: {self._connectionRows(widget)}; "
                  f"detail: {widget.ui.connectionsDetailLabel.text}")

    @staticmethod
    def _moduleConnectors():
        return [node for node in slicer.util.getNodesByClass("vtkMRMLIGTLConnectorNode")
                if node.GetAttribute("SLIAFlow.Owner") == "Connections"]

    @staticmethod
    def _incomingNodeIds(connectors) -> list:
        return [connector.GetIncomingMRMLNode(index).GetID()
                for connector in connectors
                for index in range(connector.GetNumberOfIncomingMRMLNodes())]

    def test_connectionsCreateOneClientPerConfiguredPort(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        with self._runningStandIn() as standIn, self._connectionSettings(
                widget, **self._standInSettings(standIn, stereoPort=0)):
            base = standIn["basePort"]
            rows = self._connectionRows(widget)
            self.assertEqual([(row["port"], row["channel"]) for row in rows],
                             [(str(base), "LiveView"), (str(base + 2), "HS Cube")])
            self.assertEqual({row["state"] for row in rows}, {self.STATE_NOT_CONNECTED})
            # Listed, stopped, before Connect, so that OpenIGTLinkIF shows the
            # ports while disconnected (owner request, 2026-09-25).
            listed = self._moduleConnectors()
            self.assertEqual(sorted(node.GetServerPort() for node in listed), [base, base + 2],
                             "The connectors are not listed before Connect")
            self.assertEqual({node.GetState() for node in listed}, {self.IGTL_STATE_OFF})
            self.assertEqual(
                sorted(node.GetName() for node in listed),
                [f"SLIAFlow HS Cube ({base + 2})", f"SLIAFlow LiveView ({base})"])

            widget._onConnectClicked()
            connectors = self._moduleConnectors()
            self.assertEqual({node.GetID() for node in connectors},
                             {node.GetID() for node in listed},
                             "Connect did not start the listed connectors")
            self.assertEqual(sorted(node.GetServerPort() for node in connectors),
                             [base, base + 2])
            for node in connectors:
                with self.subTest(port=node.GetServerPort()):
                    self.assertEqual(node.GetType(), self.IGTL_TYPE_CLIENT)
                    self.assertEqual(node.GetServerHostname(), "127.0.0.1")
                    self.assertFalse(node.GetSaveWithScene())
            # SLIA-036: SLIAFlow's own reader is the HS Cube port's one client.
            (cubeConnector,) = [node for node in connectors if node.GetServerPort() == base + 2]
            self.assertEqual(cubeConnector.GetState(), self.IGTL_STATE_OFF,
                             "Connect started the HS Cube connector")
            for control in ("connectionsHostLineEdit", "liveViewPortSpinBox",
                            "stereoPortSpinBox", "hsCubePortSpinBox", "expectedBandsSpinBox"):
                with self.subTest(control=control):
                    self.assertFalse(getattr(widget.ui, control).enabled,
                                     "A setting can be edited while connected")
            self.assertEqual(widget.ui.connectButton.text, "Disconnect")
            self._waitForRow(widget, "LiveView",
                             lambda row: row["state"].startswith(self.STATE_RECEIVING),
                             "LiveView to receive")

    def test_connectTakesOverAConnectorStartedInOpenIGTLinkIF(self) -> None:
        """A listed connector switched on in OpenIGTLinkIF does not make Connect fail."""
        _, widget = self._moduleRepresentationAndWidget()
        with self._runningStandIn() as standIn, self._connectionSettings(
                widget, **self._standInSettings(standIn, stereoPort=0, hsCubePort=0)):
            (listed,) = self._moduleConnectors()
            self.assertTrue(listed.Start())
            # As an operator would, Connect comes after the connector received
            # a frame. Stopped the instant it connected, OpenIGTLinkIO's Stop()
            # never returns (2026-10-06, the suite hung here).
            deadline = time.monotonic() + self.CONNECTION_TIMEOUT_SEC
            while (listed.GetNumberOfIncomingMRMLNodes() == 0
                   and time.monotonic() < deadline):
                slicer.app.processEvents()
                time.sleep(0.02)
            self.assertGreater(listed.GetNumberOfIncomingMRMLNodes(), 0,
                               "The connector started as in OpenIGTLinkIF received nothing")
            widget._onConnectClicked()
            row = self._waitForRow(widget, "LiveView",
                                   lambda row: row["state"] != self.STATE_WAITING,
                                   "LiveView to leave Waiting")
            self.assertTrue(row["state"].startswith(self.STATE_RECEIVING)
                            or row["state"].startswith(self.STATE_CONNECTED),
                            f"{row['state']}: {widget.ui.connectionsDetailLabel.text}")
            self.assertEqual(self._moduleConnectors(), [listed])

    def test_connectionsSayTheAppIsNotRunning(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        port = self._freeBasePort()
        with self._connectionSettings(widget, liveViewPort=port, stereoPort=0, hsCubePort=0,
                                      notRunningGraceSec=0.5):
            widget._onConnectClicked()
            self.assertEqual(self._rowFor(widget, "LiveView")["state"], self.STATE_WAITING)
            self._waitForRow(widget, "LiveView",
                             lambda row: row["state"] == self.STATE_NOT_RUNNING,
                             "LiveView to say the app is not running")
            self.assertIn(f"127.0.0.1:{port}", widget.ui.connectionsDetailLabel.text)

    def test_connectionsRowsFollowTheStandIn(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        with self._runningStandIn() as standIn, self._connectionSettings(
                widget, **self._standInSettings(standIn)):
            widget._onConnectClicked()
            cube = self._waitForRow(
                widget, "HS Cube",
                lambda row: row["state"] == self.STATE_CUBE_COMPLETE + self.STAND_IN_MARK,
                "HS Cube to complete")
            self.assertTrue(cube["received"].startswith("5 / 5 bands"), cube["received"])
            self.assertTrue(cube["lastMessage"].startswith(
                "HsCube - IMAGE 4 x 3 float32 - band 5, 480 nm - "), cube["lastMessage"])
            for channel, expected in (("LiveView", "LiveView - IMAGE 4 x 3 x 3 uint8 - "),
                                      ("Stereo", "Steroscopic - IMAGE 8 x 3 x 3 uint8 - ")):
                with self.subTest(channel=channel):
                    row = self._waitForRow(
                        widget, channel,
                        lambda row: row["state"] == self.STATE_RECEIVING + self.STAND_IN_MARK
                        and row["received"].endswith("frames/s"),
                        f"{channel} to receive frames")
                    self.assertTrue(row["lastMessage"].startswith(expected), row["lastMessage"])

    def test_connectionsCountBandsTheStandInDrops(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        # 2 s of silence ends the cube: a band never takes that long to come
        # after the one before it, even on a loaded machine (1.0 was flaky).
        with self._runningStandIn(dropBands="3") as standIn, self._connectionSettings(
                widget, cubeIdleSec=2.0, **self._standInSettings(standIn)):
            widget._onConnectClicked()
            cube = self._waitForRow(
                widget, "HS Cube",
                lambda row: row["state"] == self.STATE_CUBE_INCOMPLETE + self.STAND_IN_MARK,
                "HS Cube to report an incomplete cube")
            self.assertTrue(cube["received"].startswith("4 / 5 bands"), cube["received"])
            self.assertIn("Missing bands: 3", widget.ui.connectionsDetailLabel.text)

    def test_connectionsForgetASenderThatLeft(self) -> None:
        """The stand-in leaves, and a sender in the app's own form takes its port.

        The new sender sends no metadata, so nothing the stand-in said, its
        simulated mark included, may carry over to it.
        """
        _, widget = self._moduleRepresentationAndWidget()
        # The connection settings outlive the first sender; a failure while
        # it runs still passes through its fixture, which adds its output.
        with contextlib.ExitStack() as settings:
            with self._runningStandIn() as standIn:
                basePort = standIn["basePort"]
                settings.enter_context(self._connectionSettings(widget, **self._standInSettings(
                    standIn, liveViewPort=0, stereoPort=0)))
                widget._onConnectClicked()
                self._waitForRow(
                    widget, "HS Cube",
                    lambda row: row["state"] == self.STATE_CUBE_COMPLETE + self.STAND_IN_MARK,
                    "HS Cube to complete")
            # The stand-in has stopped; its fixture no longer reports it.
            firstSender = standIn["process"].report()
            try:
                self._waitForRow(
                    widget, "HS Cube",
                    lambda row: row["state"] in (self.STATE_WAITING, self.STATE_NOT_RUNNING),
                    "HS Cube to lose the stand-in")
            except AssertionError as failure:
                message = str(failure.args[0]) if failure.args else ""
                failure.args = (f"{message}\n\n{firstSender}",)
                raise

            with self._runningStandIn(appHeader=True, basePort=basePort):
                row = self._waitForRow(
                    widget, "HS Cube",
                    lambda row: row["state"].startswith(self.STATE_CUBE_COMPLETE),
                    "HS Cube to complete from the app-form sender")
                self.assertEqual(row["state"], self.STATE_CUBE_COMPLETE,
                                 "The stand-in's mark outlived its connection")
                self.assertTrue(row["lastMessage"].startswith(
                    "HsCube - IMAGE 4 x 3 float32 - band 5 - "), row["lastMessage"])
                self.assertNotIn(" nm", row["lastMessage"])

    def test_hsCubeConnectorIsListedButNeverStarted(self) -> None:
        """SLIA-036: the app serves one client per port, and SLIAFlow's reader is it."""
        _, widget = self._moduleRepresentationAndWidget()
        with self._runningStandIn() as standIn, self._connectionSettings(
                widget, **self._standInSettings(standIn, liveViewPort=0, stereoPort=0)):
            (connector,) = self._moduleConnectors()
            self.assertEqual(connector.GetServerPort(), standIn["basePort"] + 2)
            widget._onConnectClicked()
            self._waitForRow(widget, "HS Cube",
                             lambda row: row["state"].startswith(self.STATE_CUBE_COMPLETE),
                             "HS Cube to complete")
            self.assertEqual(connector.GetState(), self.IGTL_STATE_OFF,
                             "The HS Cube connector was started")
            self.assertTrue(slicer.mrmlScene.IsNodePresent(connector), "The connector is not listed")
            # Ticked Active in OpenIGTLinkIF: SLIAFlow stops it and says why,
            # but not at once. OpenIGTLinkIO's Stop() never returns when called
            # just after the connector connected (2026-10-06, the suite hung).
            connector.Start()
            widget._refreshConnections()
            self.assertNotEqual(connector.GetState(), self.IGTL_STATE_OFF,
                                "Stopped at once, inside OpenIGTLinkIO's Stop() race")
            deadline = time.monotonic() + self.CONNECTION_TIMEOUT_SEC
            while (connector.GetState() != self.IGTL_STATE_OFF
                   and time.monotonic() < deadline):
                slicer.app.processEvents()
                widget._refreshConnections()
                time.sleep(0.05)
            self.assertEqual(connector.GetState(), self.IGTL_STATE_OFF)
            self.assertIn("stopped the HS Cube connector", widget.ui.connectionsDetailLabel.text)

    def test_connectionsCloseOnEveryPath(self) -> None:
        """Disconnect stops the listed connectors, scene close lists new ones, quit removes them."""
        _, widget = self._moduleRepresentationAndWidget()

        def disconnectButton():
            widget._onConnectClicked()

        def sceneClose():
            slicer.mrmlScene.Clear()
            widget.initializeParameterNode()

        def applicationQuit():
            widget._onAboutToQuit()

        for path in (disconnectButton, sceneClose, applicationQuit):
            with self.subTest(path=path.__name__), self._runningStandIn() as standIn, (
                    self._connectionSettings(widget, **self._standInSettings(standIn))):
                # The LiveView connector adopts a vector volume of its device's
                # name; the HS Cube port is read without any node (SLIA-036).
                existing = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLVectorVolumeNode", "LiveView")
                existingId = existing.GetID()
                try:
                    self._assertConnectionsClose(widget, path, existingId,
                                                 keepsConnectors=path is disconnectButton,
                                                 closesScene=path is sceneClose)
                finally:
                    # The next path's own LiveView node must be the first by that name.
                    if slicer.mrmlScene.GetNodeByID(existingId) is not None:
                        slicer.mrmlScene.RemoveNode(slicer.mrmlScene.GetNodeByID(existingId))

    def _assertConnectionsClose(self, widget, path, existingId, *, keepsConnectors,
                                closesScene) -> None:
        """Connect to the stand-in, take `path`, and check what it left."""
        widget._onConnectClicked()
        self._waitForRow(widget, "HS Cube",
                         lambda row: row["state"].startswith(self.STATE_CUBE_COMPLETE),
                         "HS Cube to complete")
        self._waitForRow(widget, "LiveView",
                         lambda row: row["state"].startswith(self.STATE_RECEIVING),
                         "LiveView to receive")
        before = self._moduleConnectors()
        received = self._incomingNodeIds(before)
        self.assertIn(existingId, received, "The connector did not take the LiveView node")
        reader = widget.logic.connections.cubeReader
        self.assertIsNotNone(reader, "Connect started no HS Cube reader")
        path()
        self.assertFalse(widget.logic.connections.connected)
        self.assertIsNone(widget.logic.connections.cubeReader)
        self.assertFalse(reader.running, "The HS Cube reader outlived the connection")
        self.assertIsNone(widget.logic.receivedCubeNode(), "The received cube outlived it")
        after = self._moduleConnectors()
        self.assertEqual([node.GetName() for node in after
                          if node.GetState() != self.IGTL_STATE_OFF], [],
                         "A connector is still running")
        if keepsConnectors:
            self.assertEqual({node.GetID() for node in after}, {node.GetID() for node in before},
                             "Disconnect removed the listed connectors")
        elif closesScene:
            self.assertFalse(any(slicer.mrmlScene.IsNodePresent(node) for node in before),
                             "A connector outlived the scene")
            self.assertEqual(len(after), 3, "The connectors were not listed again")
        else:
            self.assertEqual(after, [], "A connector outlived the application")
        if not closesScene:
            kept = slicer.mrmlScene.GetNodeByID(existingId)
            self.assertIsNotNone(kept, "A node that existed before Connect was removed")
            for key in ("OpenIGTLink.SLIAFlow.DataOrigin",):
                self.assertIsNone(kept.GetAttribute(key),
                                  f"The kept node still carries the sender's {key}")
        for nodeId in set(received) - {existingId}:
            self.assertIsNone(slicer.mrmlScene.GetNodeByID(nodeId),
                              f"{nodeId}, received while connected, was left behind")
        widget._refreshConnections()
        for row in self._connectionRows(widget):
            self.assertEqual(row["state"], self.STATE_NOT_CONNECTED)

    def test_leavingSLIAFlowKeepsTheConnections(self) -> None:
        """Another module can show the connections while SLIAFlow is not on screen."""
        _, widget = self._moduleRepresentationAndWidget()
        with self._runningStandIn() as standIn, self._connectionSettings(
                widget, **self._standInSettings(standIn)):
            widget._onConnectClicked()
            self._waitForRow(widget, "LiveView",
                             lambda row: row["state"].startswith(self.STATE_RECEIVING),
                             "LiveView to receive")
            connectorIds = [node.GetID() for node in self._moduleConnectors()]
            widget.exit()
            self.assertEqual([node.GetID() for node in self._moduleConnectors()], connectorIds,
                             "Leaving SLIAFlow closed the connections")
            self.assertTrue(widget.logic.connections.connected)
            (liveView,) = [node for node in self._moduleConnectors()
                           if node.GetName().startswith("SLIAFlow LiveView")]
            self.assertEqual(liveView.GetState(), self.IGTL_STATE_CONNECTED)
            widget.enter()
            self._waitForRow(widget, "LiveView",
                             lambda row: row["state"].startswith(self.STATE_RECEIVING),
                             "LiveView to still receive on coming back")
            self.assertEqual([node.GetID() for node in self._moduleConnectors()], connectorIds)

    def test_igtModulesShowTheConnectors(self) -> None:
        """IGT > OpenIGTLinkIF lists the ports before Connect, and every module keeps them."""
        if slicer.util.mainWindow() is None:
            self.skipTest("Requires the maintained headful Slicer test target")
        modulesMenu = slicer.util.moduleSelector().modulesMenu()

        def chooseFromModulesMenu(moduleName):
            modulesMenu.moduleAction(moduleName).trigger()
            self.assertEqual(slicer.util.selectedModule(), moduleName)

        def states():
            return sorted(node.GetState() for node in self._moduleConnectors())

        previousModule = slicer.util.selectedModule() or "Data"
        try:
            slicer.util.selectModule("SLIAFlow")
            _, widget = self._moduleRepresentationAndWidget()
            with self._runningStandIn() as standIn, self._connectionSettings(
                    widget, **self._standInSettings(standIn)):
                chooseFromModulesMenu("OpenIGTLinkIF")
                self.assertEqual(states(), [self.IGTL_STATE_OFF] * 3,
                                 "OpenIGTLinkIF does not list the ports while disconnected")
                chooseFromModulesMenu("SLIAFlow")
                widget._onConnectClicked()
                self._waitForRow(widget, "LiveView",
                                 lambda row: row["state"].startswith(self.STATE_RECEIVING),
                                 "LiveView to receive")
                chooseFromModulesMenu("OpenIGTLinkIF")
                self.assertEqual(len(self._moduleConnectors()), 3)
                self.assertIn(self.IGTL_STATE_CONNECTED, states())
                chooseFromModulesMenu("Data")
                self.assertTrue(widget.logic.connections.connected,
                                "Leaving OpenIGTLinkIF closed the connections")
                self.assertIn(self.IGTL_STATE_CONNECTED, states())
                chooseFromModulesMenu("SLIAFlow")
                widget._onConnectClicked()
                chooseFromModulesMenu("OpenIGTLinkIF")
                self.assertEqual(states(), [self.IGTL_STATE_OFF] * 3,
                                 "Disconnect did not leave the ports listed")
        finally:
            slicer.util.selectModule(previousModule)

    def test_liveViewMessageDoesNotLandInTheCameraVolume(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        camera = widget.logic.getOrCreateLiveVolume(widget._parameterNode)
        cameraFrame = np.full((1, 3, 4, 3), 7, dtype=np.uint8)
        slicer.util.updateVolumeFromArray(camera, cameraFrame)
        with self._runningStandIn() as standIn, self._connectionSettings(
                widget, **self._standInSettings(standIn, stereoPort=0, hsCubePort=0)):
            widget._onConnectClicked()
            self._waitForRow(widget, "LiveView",
                             lambda row: row["state"].startswith(self.STATE_RECEIVING),
                             "LiveView to receive")
            self.assertNotIn(camera.GetID(), self._incomingNodeIds(self._moduleConnectors()),
                             "The connector took the camera volume")
            np.testing.assert_array_equal(slicer.util.arrayFromVolume(camera), cameraFrame)

    # ----------------------------------------------------------------------
    # SLIA-037: LiveView from IUMA's acquisition app in the live pane
    #
    # Frames handed to the widget are placeholder fixtures built here, standing
    # for no imagery. They reach it through the poll the logic takes, never
    # through the module's own conversion of a connector node.
    # ----------------------------------------------------------------------

    # The SLIA-037 card: the two sources, the volume, the snapshot name and the
    # captions, as the card states them.
    LIVE_SOURCE_CAMERA = "Laptop camera"
    LIVE_SOURCE_APP = "LiveView from the app"
    APP_LIVE_VIEW_OWNER = "AppLiveView"
    APP_SNAPSHOT_NAME_PATTERN = r"^output_app_liveview_\d{8}-\d{6}(-\d+)?\.png$"
    APP_LIVE_CAPTION = "LiveView received from the app"
    STAND_IN_LIVE_CAPTION = "LiveView from the stand-in for the app, simulated"
    NO_LONGER_UPDATED = "no longer updated"
    # SLIA-036 owner decision 2, worded for LiveView by the SLIA-037 card.
    APP_LIVE_DETAIL = (
        "LiveView colour frame received over OpenIGTLink from 127.0.0.1:18944, the port IUMA's "
        "AcquisitionSystemApp serves its LiveView on, at 2026-10-06 14:25:30; the sender may "
        "have captured it live or replayed it, which SLIAFlow cannot tell apart")
    # SLIA-026: the live pane's upright, unmirrored directions.
    UPRIGHT_DIRECTIONS = ((-1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, 1.0))

    def _connectionsModule(self):
        return self._helperModule("SLIAFlowConnections")

    def _appFrame(self, value, *, simulated=False, detail=None):
        """A 3 x 4 placeholder RGB frame, distinct per pixel, as the connections hand it over."""
        pixels = np.zeros((1, 3, 4, 3), dtype=np.uint8)
        pixels[0, ..., 0] = np.arange(12, dtype=np.uint8).reshape(3, 4) * 5 + value
        pixels[0, ..., 1] = value
        pixels[0, ..., 2] = 200 - value
        return self._connectionsModule().LiveViewFrame(
            pixels=pixels, simulated=simulated, simulationDetail=detail, host="127.0.0.1",
            port=18944, receivedAt=self.RECEIVED_AT)

    @contextlib.contextmanager
    def _appLiveSession(self, **sessionOptions):
        """A capture session whose live pane shows LiveView from the app, fed by the test.

        Headful, the six-panel layout is active, so the pane's captions are drawn.
        """
        layoutManager = slicer.app.layoutManager()
        layoutNode = layoutManager.layoutLogic().GetLayoutNode() if layoutManager else None
        previousLayout = int(layoutNode.GetViewArrangement()) if layoutNode else None
        with self._captureSession(**sessionOptions) as session:
            widget = session["widget"]
            previous = widget._parameterNode.liveSource
            updates = []
            timer = self._FakeCameraTimer()
            session.update(updates=updates, appTimer=timer, layoutManager=layoutManager)
            try:
                if layoutManager is not None:
                    self.assertTrue(widget._activatePresentation())
                widget._parameterNode.liveSource = self.LIVE_SOURCE_APP
                widget._startAppLiveView(poll=lambda: updates.pop(0) if updates else None,
                                         timerFactory=lambda: timer)
                self.assertTrue(widget.logic.appLiveViewActive,
                                "LiveView from the app did not start")
                yield session
            finally:
                widget._stopCamera(clearLiveView=True)
                widget._parameterNode.liveSource = previous
                if layoutManager is not None:
                    widget._deactivatePresentation(restore=True)
                    if int(layoutNode.GetViewArrangement()) != previousLayout:
                        layoutManager.setLayout(previousLayout)

    def _pushAppUpdate(self, session, **update):
        session["updates"].append(self._connectionsModule().LiveViewUpdate(**update))
        session["appTimer"].fire()

    def _pushAppFrame(self, session, value, **frameOptions):
        frame = self._appFrame(value, **frameOptions)
        self._pushAppUpdate(session, connected=True, frame=frame)
        return frame.pixels[0]

    class _FakeLiveViewConnector:
        """The LiveView connector as SLIAFlowConnections reads it, with no socket."""

        def __init__(self, nodes, state):
            self.nodes = list(nodes)
            self.state = state

        def GetState(self):
            return self.state

        def GetNumberOfIncomingMRMLNodes(self):
            return len(self.nodes)

        def GetIncomingMRMLNode(self, index):
            return self.nodes[index]

    def _liveViewConnections(self, nodes):
        """Connections whose LiveView connector is connected and delivers into `nodes`."""
        connections = self._connectionsModule()
        hub = connections.SLIAFlowConnections(openIGTLinkAvailable=lambda: True)
        hub.configure("127.0.0.1", {connections.CHANNEL_LIVE_VIEW: 18944}, 1)
        connector = self._FakeLiveViewConnector(nodes, connections.CONNECTOR_STATE_CONNECTED)
        # What connect() leaves for a started LiveView connector.
        hub._connectors = {connections.CHANNEL_LIVE_VIEW: connector}
        hub._connected = True
        return hub, connector

    def _appLiveArray(self, widget):
        node = widget.logic.appLiveViewNode()
        self.assertIsNotNone(node, "No LiveView from the app volume")
        return np.array(slicer.util.arrayFromVolume(node))[0]

    def _liveBackgroundId(self, widget):
        """The live pane's background volume ID, or None without a layout."""
        sliceWidget = widget._sliceWidgetOrNone(widget.LIVE_VIEW_NAME)
        if sliceWidget is None:
            return None
        return sliceWidget.sliceLogic().GetSliceCompositeNode().GetBackgroundVolumeID()

    def _assertUpright(self, node) -> None:
        matrix = vtk.vtkMatrix4x4()
        node.GetIJKToRASDirectionMatrix(matrix)
        for row in range(3):
            for column in range(3):
                self.assertEqual(matrix.GetElement(row, column),
                                 self.UPRIGHT_DIRECTIONS[row][column], f"direction ({row}, {column})")

    def test_liveSourceDefaultsToTheLaptopCamera(self) -> None:
        representation, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        fresh = parameterModule.SLIAFlowParameterNode(
            slicer.mrmlScene.AddNewNodeByClass("vtkMRMLScriptedModuleNode"))
        self.assertEqual(fresh.liveSource, self.LIVE_SOURCE_CAMERA)
        selector = slicer.util.findChild(representation, "liveSourceSelector")
        self.assertEqual([selector.itemText(index) for index in range(selector.count)],
                         [self.LIVE_SOURCE_CAMERA, self.LIVE_SOURCE_APP])
        previous = widget._parameterNode.liveSource
        try:
            selector.setCurrentIndex(1)
            self.assertEqual(widget._parameterNode.liveSource, self.LIVE_SOURCE_APP,
                             "The choice was not saved in the parameter node")
        finally:
            widget._parameterNode.liveSource = previous

    def test_captureFreezesTheAppLiveView(self) -> None:
        import re

        import qt

        with self._appLiveSession() as session:
            widget = session["widget"]
            frozen = self._pushAppFrame(session, 40)
            self.assertTrue(widget.ui.captureButton.enabled,
                            "Capture is disabled while LiveView from the app is shown")
            widget._onCaptureClicked()
            self.assertTrue(widget.captureInProgress)
            self.assertTrue(widget.liveViewFrozen)
            self._pushAppFrame(session, 90)
            np.testing.assert_array_equal(self._appLiveArray(widget), frozen,
                                          "LiveView from the app kept updating after Capture")
            self.assertIsNone(widget._parameterNode.liveVolume,
                              "A frame from the app landed in the laptop camera volume")

            snapshots = list(session["captures"].glob("*.png"))
            self.assertEqual(len(snapshots), 1)
            self.assertTrue(re.match(self.APP_SNAPSHOT_NAME_PATTERN, snapshots[0].name),
                            snapshots[0].name)
            # Qt's reader is independent of the VTK writer; row 0 is the top.
            image = qt.QImage(str(snapshots[0]))
            self.assertEqual((image.height(), image.width()), frozen.shape[:2])
            for row in range(frozen.shape[0]):
                for column in range(frozen.shape[1]):
                    pixel = int(image.pixel(column, row))
                    observed = ((pixel >> 16) & 255, (pixel >> 8) & 255, pixel & 255)
                    self.assertEqual(observed, tuple(int(v) for v in frozen[row, column]),
                                     f"PNG pixel ({row}, {column})")

    def test_appLiveViewResumesAfterCaptureSuccessAndFailure(self) -> None:
        with self._appLiveSession() as session:
            widget = session["widget"]
            for label, finish in (
                ("success", lambda: self._finishCapture(session)),
                ("failure", lambda: self._finishCapture(session, exitCode=1)),
            ):
                with self.subTest(outcome=label):
                    self._pushAppFrame(session, 20)
                    widget._onCaptureClicked()
                    self.assertTrue(widget.liveViewFrozen)
                    finish()
                    self.assertFalse(widget.liveViewFrozen)
                    moving = self._pushAppFrame(session, 150)
                    np.testing.assert_array_equal(self._appLiveArray(widget), moving,
                                                  f"LiveView did not resume after {label}")

    def test_appLiveViewKeepsItsLastFrameWhenTheConnectionIsLost(self) -> None:
        with self._appLiveSession() as session:
            widget = session["widget"]
            last = self._pushAppFrame(session, 30)
            self._pushAppUpdate(session, connected=False)
            np.testing.assert_array_equal(self._appLiveArray(widget), last,
                                          "The frame on screen was dropped with the connection")
            self.assertTrue(widget.appLiveViewStale)
            if widget._presentationActive:
                self.assertIn(self.NO_LONGER_UPDATED, widget.panelCaption(widget.LIVE_VIEW_NAME))

            widget._onCaptureClicked()
            self.assertFalse(widget.captureInProgress, "Capture ran on a frame no longer updated")
            self.assertFalse(widget.liveViewFrozen)
            self.assertEqual(session["processes"], [])
            self.assertFalse(session["captures"].exists() and any(session["captures"].iterdir()),
                             "Capture saved a snapshot of a frame no longer updated")
            self.assertIn(self.NO_LONGER_UPDATED, widget.ui.statusLabel.text)

            moving = self._pushAppFrame(session, 60)
            self.assertFalse(widget.appLiveViewStale, "A new frame kept the no-longer-updated mark")
            np.testing.assert_array_equal(self._appLiveArray(widget), moving)
            # Manual step 3: the refusal stayed on the Status line while frames arrived.
            self.assertNotIn(self.NO_LONGER_UPDATED, widget.ui.statusLabel.text,
                             "Status kept the refusal after LiveView resumed")
            self.assertIn("again", widget.ui.statusLabel.text)
            if widget._presentationActive:
                self.assertNotIn(self.NO_LONGER_UPDATED,
                                 widget.panelCaption(widget.LIVE_VIEW_NAME))

    def test_appLiveViewStaleCaptionIsNoWiderThanTheLiveOne(self) -> None:
        # Manual step 3: one long line was clipped at the pane's edge and ran
        # into the slice view's corner text. The stand-in caption, legible in
        # step 1, is the widest line the pane may carry.
        with self._appLiveSession() as session:
            widget, layoutManager = session["widget"], session["layoutManager"]
            if layoutManager is None:
                self.skipTest("Requires the maintained headful Slicer test target")
            self._pushAppFrame(session, 30, simulated=True)
            self._pushAppUpdate(session, connected=False)
            self._waitForCaption(widget, layoutManager, widget.LIVE_VIEW_NAME,
                                 (self.NO_LONGER_UPDATED,))
            caption = widget.panelCaption(widget.LIVE_VIEW_NAME)
            textProperty = widget._panelCaptionActors[widget.LIVE_VIEW_NAME].GetTextProperty()
            renderer = vtk.vtkTextRenderer()

            def width(text):
                box = [0, 0, 0, 0]
                self.assertTrue(renderer.GetBoundingBox(textProperty, text, box, 72))
                return box[1] - box[0]

            widest = width(self.STAND_IN_LIVE_CAPTION)
            for line in caption.split("\n"):
                self.assertLessEqual(width(line), widest, f"Caption line too wide: {line!r}")

            # Manual step 3 again: at the bottom, the caption ran into the
            # slice view's own `B:` line and the probe text, which Slicer
            # writes in the bottom-left corner. The caption stays in the top half.
            sliceWidget = layoutManager.sliceWidget(widget.LIVE_VIEW_NAME)
            sliceWidget.sliceView().forceRender()
            viewRenderer = widget._sliceViewRenderer(sliceWidget)
            actor = widget._panelCaptionActors[widget.LIVE_VIEW_NAME]
            box = [0.0, 0.0, 0.0, 0.0]
            actor.GetBoundingBox(viewRenderer, box)  # relative to the anchor
            anchor = actor.GetPositionCoordinate().GetComputedDisplayValue(viewRenderer)
            bottom = anchor[1] + box[2]
            height = viewRenderer.GetSize()[1]
            self.assertGreater(bottom, height / 2,
                               f"The caption reaches the bottom half: from {bottom} px in {height} px")

    def test_appLiveViewRefusesAFrameItCannotShow(self) -> None:
        connections = self._connectionsModule()
        observation = connections.MessageObservation
        accepted = observation(time=0.0, deviceName="LiveView", messageType="IMAGE",
                               size=(4, 3, 1), components=3, scalarType="uint8")
        self.assertIsNone(connections.liveViewRefusal(accepted))
        for name, refused in (
            ("float32", observation(time=0.0, deviceName="LiveView", messageType="IMAGE",
                                    size=(4, 3, 1), components=3, scalarType="float32")),
            ("one component", observation(time=0.0, deviceName="LiveView", messageType="IMAGE",
                                          size=(4, 3, 1), components=1, scalarType="uint8")),
            ("two slices", observation(time=0.0, deviceName="LiveView", messageType="IMAGE",
                                       size=(4, 3, 2), components=3, scalarType="uint8")),
        ):
            with self.subTest(refused=name):
                reason = connections.liveViewRefusal(refused)
                self.assertIsNotNone(reason, f"A {name} frame was accepted")
                self.assertIn("LiveView", reason)

        with self._appLiveSession() as session:
            widget = session["widget"]
            shown = self._pushAppFrame(session, 30)
            self._pushAppUpdate(session, connected=True,
                                refusal="LiveView - IMAGE 4 x 3 x 3 float32")
            np.testing.assert_array_equal(self._appLiveArray(widget), shown,
                                          "A refused frame changed the live pane")
            self.assertIn("LiveView - IMAGE 4 x 3 x 3 float32", widget.ui.statusLabel.text)
            self.assertIn("RGB uint8", widget.ui.statusLabel.text)

    def test_captureRightAfterTheConnectionIsLostIsRefused(self) -> None:
        with self._appLiveSession() as session:
            widget = session["widget"]
            self._pushAppFrame(session, 30)
            # The connection is lost, and the live pane's timer has not run since.
            session["updates"].append(self._connectionsModule().LiveViewUpdate(connected=False))
            widget._onCaptureClicked()
            self.assertFalse(widget.captureInProgress,
                             "Capture ran on the frame of a connection already lost")
            self.assertFalse(widget.liveViewFrozen)
            self.assertEqual(session["processes"], [])
            self.assertFalse(session["captures"].exists() and any(session["captures"].iterdir()),
                             "Capture saved the frame of a connection already lost")
            self.assertTrue(widget.appLiveViewStale)
            self.assertIn(self.NO_LONGER_UPDATED, widget.ui.statusLabel.text)

    def test_appLiveViewFrameOfALostConnectionIsNotNews(self) -> None:
        connections = self._connectionsModule()
        # Each way the loss can be seen: by the Connections rows, on the
        # connector's DisconnectedEvent, or by the live pane's own poll.
        for observer in ("connections", "live pane"):
            with self.subTest(lossSeenBy=observer):
                node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLVectorVolumeNode", "LiveView")
                try:
                    hub, connector = self._liveViewConnections([node])

                    def send(value, simulated, node=node):
                        slicer.util.updateVolumeFromArray(node, self._appFrame(value).pixels)
                        if simulated:
                            node.SetAttribute(connections.DATA_ORIGIN_ATTRIBUTE,
                                              connections.SIMULATED_ORIGIN)

                    send(10, simulated=True)
                    self.assertTrue(hub.takeLiveViewFrame().frame.simulated)
                    # The stand-in sends one more frame and stops before it is taken.
                    send(20, simulated=True)
                    connector.state = connections.CONNECTOR_STATE_WAITING
                    if observer == "connections":
                        hub.refresh()
                    else:
                        self.assertFalse(hub.takeLiveViewFrame().connected)
                    # Another sender connects and has sent nothing yet.
                    connector.state = connections.CONNECTOR_STATE_CONNECTED
                    update = hub.takeLiveViewFrame()
                    self.assertTrue(update.connected)
                    self.assertIsNone(update.frame,
                                      "The lost connection's last frame was handed over as new")
                    send(30, simulated=False)
                    update = hub.takeLiveViewFrame()
                    self.assertIsNotNone(update.frame, "The new sender's frame was not taken")
                    np.testing.assert_array_equal(update.frame.pixels, self._appFrame(30).pixels)
                    self.assertFalse(update.frame.simulated)
                finally:
                    slicer.mrmlScene.RemoveNode(node)

    def test_appLiveViewNamesAMessageThatIsNoImage(self) -> None:
        transform = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLLinearTransformNode", "LiveView")
        try:
            hub, _connector = self._liveViewConnections([transform])
            update = hub.takeLiveViewFrame()
            self.assertIsNone(update.frame)
            self.assertIsNotNone(update.refusal, "A TRANSFORM on the LiveView port went unnamed")
            self.assertIn("LiveView - TRANSFORM", update.refusal)
            self.assertIsNone(hub.takeLiveViewFrame().refusal, "The same message was named twice")
        finally:
            slicer.mrmlScene.RemoveNode(transform)

    def test_appLiveViewFrameProvenance(self) -> None:
        with self._appLiveSession() as session:
            widget = session["widget"]
            self._pushAppFrame(session, 30)
            node = widget.logic.appLiveViewNode()
            self.assertEqual(node.GetAttribute("SLIAFlow.Owner"), self.APP_LIVE_VIEW_OWNER)
            self.assertEqual(node.GetAttribute("SLIAFlow.DataOrigin"), "received")
            self.assertEqual(node.GetAttribute("SLIAFlow.SimulationDetail"), self.APP_LIVE_DETAIL)
            self._assertUpright(node)
            if widget._presentationActive:
                self.assertEqual(widget.panelCaption(widget.LIVE_VIEW_NAME), self.APP_LIVE_CAPTION)

            self._pushAppFrame(session, 50, simulated=True, detail="stand-in fixture detail")
            node = widget.logic.appLiveViewNode()
            self.assertEqual(node.GetAttribute("SLIAFlow.DataOrigin"), "simulated")
            self.assertEqual(node.GetAttribute("SLIAFlow.SimulationDetail"),
                             f"stand-in fixture detail; {self.APP_LIVE_DETAIL}")
            if widget._presentationActive:
                self.assertEqual(widget.panelCaption(widget.LIVE_VIEW_NAME),
                                 self.STAND_IN_LIVE_CAPTION)

    def test_switchingTheLiveSourceStopsTheOneLeft(self) -> None:
        with self._captureSession() as session:
            widget = session["widget"]
            selector = widget.ui.liveSourceSelector
            previous = widget._parameterNode.liveSource
            try:
                widget._parameterNode.liveSource = self.LIVE_SOURCE_CAMERA
                self._startFakeCamera(session)
                self._showFrame(session, 10)
                selector.setCurrentIndex(selector.findText(self.LIVE_SOURCE_APP))
                self.assertFalse(widget.logic.cameraActive, "The laptop camera kept running")
                self.assertFalse(widget.ui.captureButton.enabled)
                self.assertNotEqual(self._liveBackgroundId(widget),
                                    widget._parameterNode.liveVolume.GetID())

                widget._startAppLiveView(poll=lambda: None,
                                         timerFactory=self._FakeCameraTimer)
                self.assertTrue(widget.logic.appLiveViewActive)
                widget.logic.acceptAppLiveViewFrame(self._appFrame(20))
                selector.setCurrentIndex(selector.findText(self.LIVE_SOURCE_CAMERA))
                self.assertFalse(widget.logic.appLiveViewActive,
                                 "LiveView from the app kept running")
                self.assertIsNone(widget.logic.appLiveViewNode(),
                                  "The LiveView from the app volume outlived its source")
            finally:
                widget._parameterNode.liveSource = previous

    def test_appLiveViewIsRemovedOnStopAndSceneClose(self) -> None:
        with self._appLiveSession() as session:
            widget = session["widget"]
            self._pushAppFrame(session, 30)
            widget._onStopCamera()
            self.assertFalse(widget.logic.appLiveViewActive)
            self.assertIsNone(widget.logic.appLiveViewNode(), "Stop kept the app's frame")
            self.assertFalse(widget.ui.captureButton.enabled)

            widget._startAppLiveView(poll=lambda: session["updates"].pop(0)
                                     if session["updates"] else None,
                                     timerFactory=lambda: session["appTimer"])
            self._pushAppFrame(session, 40)
            slicer.mrmlScene.Clear()
            self.assertFalse(widget.logic.appLiveViewActive,
                             "LiveView from the app outlived the scene")
            self.assertIsNone(widget.logic.appLiveViewNode())
            widget.initializeParameterNode()

    def test_cameraSourceShowsNoFrameFromTheApp(self) -> None:
        with self._captureSession() as session:
            widget = session["widget"]
            previous = widget._parameterNode.liveSource
            try:
                widget._parameterNode.liveSource = self.LIVE_SOURCE_CAMERA
                with self._runningStandIn() as standIn, self._connectionSettings(
                        widget, **self._standInSettings(standIn, stereoPort=0, hsCubePort=0)):
                    self._startFakeCamera(session)
                    cameraFrame = self._showFrame(session, 70)
                    widget._onConnectClicked()
                    self._waitForRow(widget, "LiveView",
                                     lambda row: row["state"].startswith(self.STATE_RECEIVING),
                                     "LiveView to receive")
                    self._waitInTheEventLoop(lambda: False, 0.5)
                    self.assertFalse(widget.logic.appLiveViewActive)
                    self.assertIsNone(widget.logic.appLiveViewNode(),
                                      "A frame from the app was shown with the camera chosen")
                    np.testing.assert_array_equal(self._liveArray(widget), cameraFrame)
                    background = self._liveBackgroundId(widget)
                    if background is not None:
                        self.assertEqual(background, widget._parameterNode.liveVolume.GetID())
            finally:
                widget._parameterNode.liveSource = previous

    def test_appLiveViewFromTheStandInReachesTheLivePane(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        camera = widget.logic.getOrCreateLiveVolume(widget._parameterNode)
        cameraFrame = np.full((1, 3, 4, 3), 7, dtype=np.uint8)
        slicer.util.updateVolumeFromArray(camera, cameraFrame)
        previous = widget._parameterNode.liveSource
        try:
            with self._runningStandIn() as standIn, self._connectionSettings(
                    widget, **self._standInSettings(standIn, stereoPort=0, hsCubePort=0)):
                widget._parameterNode.liveSource = self.LIVE_SOURCE_APP
                widget._onConnectClicked()
                widget._startAppLiveView()
                self.assertTrue(self._waitInTheEventLoop(lambda: widget._frameDisplayed,
                                                         self.CONNECTION_TIMEOUT_SEC, 50),
                                "No LiveView frame from the stand-in reached the live pane")
                node = widget.logic.appLiveViewNode()
                (connector,) = [c for c in self._moduleConnectors()
                                if c.GetServerPort() == standIn["basePort"]]
                incoming = [connector.GetIncomingMRMLNode(index)
                            for index in range(connector.GetNumberOfIncomingMRMLNodes())]
                (received,) = [n for n in incoming if n.IsA("vtkMRMLVectorVolumeNode")]
                # The stand-in sends the same preview in every frame.
                np.testing.assert_array_equal(slicer.util.arrayFromVolume(node),
                                              slicer.util.arrayFromVolume(received))
                self.assertNotEqual(node.GetID(), received.GetID())
                self.assertNotEqual(node.GetID(), camera.GetID())
                np.testing.assert_array_equal(slicer.util.arrayFromVolume(camera), cameraFrame,
                                              "A frame from the app landed in the camera volume")
                self.assertEqual(node.GetAttribute("SLIAFlow.DataOrigin"), "simulated")
                self._assertUpright(node)
                background = self._liveBackgroundId(widget)
                if background is not None:
                    self.assertEqual(background, node.GetID())
        finally:
            widget._stopCamera(clearLiveView=True)
            widget._parameterNode.liveSource = previous

    # ----------------------------------------------------------------------
    # SLIA-036: the HS cube received from IUMA's acquisition app
    #
    # Every cube here is a placeholder fixture written by the test, standing
    # for no imagery. Messages are packed by the test's own code from the
    # OpenIGTLink IMAGE layout, in the form measured on the app
    # (docs/hardware/acquisition_app_and_hardware.md 4.1), with a bit-by-bit
    # CRC written here, never by the module under test.
    # ----------------------------------------------------------------------

    # CRC-64/ECMA-182, as OpenIGTLink computes it, and its published check value.
    CRC64_POLYNOMIAL = 0x42F0E1EBA9EA3693
    CRC64_CHECK = 0x6C40DF5F0B497347
    # The SLIA-036 card: the name a received cube runs under, and where Capture
    # writes it for UC1 and UC2 (owner decision 3).
    RECEIVED_CUBE_NAME = "received-from-app"
    RECEIVED_RUN_RELATIVE_PATH = Path("workspace") / "received-cube" / "received-from-app"
    CUBE_SOURCE_APP = "Last cube from the app"
    CUBE_SOURCE_DISK = "Cube on disk"
    RECEIVED_AT = datetime.datetime(2026, 10, 6, 14, 25, 30)

    def _receivedCubeModule(self):
        return self._helperModule("SLIAFlowReceivedCube")

    @classmethod
    def _bitwiseCrc64(cls, data: bytes) -> int:
        crc = 0
        for byte in data:
            crc ^= byte << 56
            for _bit in range(8):
                crc = ((crc << 1) ^ cls.CRC64_POLYNOMIAL) if crc & (1 << 63) else crc << 1
                crc &= (1 << 64) - 1
        return crc

    def _packedBand(self, band, *, bands, offset, headerVersion=1, metadata=None,
                    messageType="IMAGE", components=1, scalarCode=None, subvolume=None,
                    subvolumeOffset=None, bigEndian=False, endianCode=None, imageVersion=1,
                    crc=None, pixelBytes=None) -> bytes:
        """One band of a cube as the app sends it, packed from the OpenIGTLink layout."""
        import struct

        band = np.asarray(band)
        lines, samples = band.shape
        if scalarCode is None:
            scalarCode = 5 if band.dtype.kind == "u" else 10
        if endianCode is None:
            endianCode = 1 if bigEndian else 2
        if pixelBytes is None:
            pixelBytes = band.astype(band.dtype.newbyteorder(">" if bigEndian else "<")).tobytes()
        centre = ((samples - 1) / 2.0, (lines - 1) / 2.0, (bands - 1) / 2.0)
        content = struct.pack(
            "> H B B B B 3H 12f 3H 3H", imageVersion, components, scalarCode, endianCode, 2,
            samples, lines, bands, 1, 0, 0, 0, 1, 0, 0, 0, 1, *centre,
            *(subvolumeOffset or (0, 0, offset)), *(subvolume or (samples, lines, 1)),
        ) + pixelBytes
        if headerVersion >= 2:
            metadata = metadata or {}
            entries = b"".join(struct.pack("> H H I", len(key.encode()), 3, len(value.encode()))
                               for key, value in metadata.items())
            metadataHeader = struct.pack("> H", len(metadata)) + entries
            metadataBody = b"".join(key.encode() + value.encode() for key, value in metadata.items())
            body = (struct.pack("> H H I I", 12, len(metadataHeader), len(metadataBody), 0)
                    + content + metadataHeader + metadataBody)
        else:
            body = content
        header = struct.pack("> H 12s 20s I I Q Q", headerVersion, messageType.encode(), b"HsCube",
                             0, 0, len(body), self._bitwiseCrc64(body) if crc is None else crc)
        return header + body

    def _parsedBand(self, packed):
        module = self._receivedCubeModule()
        return module.parseBandMessage(module.parseHeader(packed[:58]), packed[58:])

    def _band(self, values, offset, *, bands, simulated=False, senderCaptureId=None):
        """A band as the parser hands it to the assembler."""
        values = np.asarray(values)
        lines, samples = values.shape
        metadata = {"SLIAFlow.DataOrigin": "simulated"} if simulated else {}
        if senderCaptureId is not None:
            metadata["SLIAFlow.SenderCaptureId"] = senderCaptureId
        return self._receivedCubeModule().BandMessage(
            "HsCube", 2 if metadata else 1, metadata, values.dtype, samples, lines, bands, offset,
            values)

    @staticmethod
    def _floatCubeValues(bands, *, lines=3, samples=4, shift=0.0):
        values = ((np.arange(bands * lines * samples) % 97) / 64.0 + shift).astype(np.float32)
        return values.reshape(bands, lines, samples)

    @staticmethod
    def _rawCubeValues(bands, *, lines=3, samples=4):
        values = ((np.arange(bands * lines * samples) * 37) % 4096).astype(np.uint16)
        return values.reshape(bands, lines, samples)

    @contextlib.contextmanager
    def _rawSender(self, data: bytes):
        """A local one-client server that sends `data` to the client, then stays open."""
        import socket
        import threading

        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        clients = []

        def serve():
            try:
                client, _address = listener.accept()
            except OSError:
                return
            clients.append(client)
            client.sendall(data)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield listener.getsockname()[1]
        finally:
            for client in clients:
                client.close()
            listener.close()
            thread.join(5.0)

    def _pollUntil(self, reader, predicate, description):
        """Poll a reader until predicate(messages, completed); return both."""
        messages, completed = [], None
        deadline = time.monotonic() + self.CONNECTION_TIMEOUT_SEC
        while time.monotonic() < deadline:
            update = reader.poll()
            messages += update.messages
            completed = update.completed or completed
            if predicate(messages, completed):
                return messages, completed
            time.sleep(0.02)
        self.fail(f"Timed out waiting for {description} after {len(messages)} messages.")

    def test_receivedCubeCrcIsTheOpenIGTLinkCrc64(self) -> None:
        crc64 = self._receivedCubeModule().crc64
        self.assertEqual(crc64(b"123456789"), self.CRC64_CHECK)
        self.assertEqual(crc64(b""), 0)
        # Long enough for the vectorised path, and not a multiple of its rows.
        data = np.random.default_rng(36).integers(0, 256, 2**17 + 13, dtype=np.uint8).tobytes()
        self.assertEqual(crc64(data), self._bitwiseCrc64(data))

    def test_receivedCubeMessageIsParsedInBothHeaderVersions(self) -> None:
        raw = np.arange(12, dtype=np.uint16).reshape(3, 4) * 300
        band = self._parsedBand(self._packedBand(raw, bands=109, offset=56))
        self.assertEqual((band.headerVersion, band.metadata), (1, {}))
        self.assertEqual((band.samples, band.lines, band.bands), (4, 3, 109))
        self.assertEqual((band.offset, band.bandNumber), (56, 57))
        self.assertEqual(band.dtype.name, "uint16")
        self.assertFalse(band.simulated)
        np.testing.assert_array_equal(band.pixels, raw)
        bigEndian = self._parsedBand(self._packedBand(raw, bands=109, offset=0, bigEndian=True))
        np.testing.assert_array_equal(bigEndian.pixels, raw)

        calibrated = np.arange(12, dtype=np.float32).reshape(3, 4) / 8.0
        metadata = {"SLIAFlow.BandNumber": "3", "SLIAFlow.WavelengthNm": "470",
                    "SLIAFlow.DataOrigin": "simulated"}
        band = self._parsedBand(self._packedBand(calibrated, bands=5, offset=2, headerVersion=2,
                                                 metadata=metadata))
        self.assertEqual(band.headerVersion, 2)
        self.assertEqual(band.metadata, metadata)
        self.assertTrue(band.simulated)
        self.assertEqual(band.wavelengthNm, 470.0)
        self.assertEqual(band.dtype.name, "float32")
        np.testing.assert_array_equal(band.pixels, calibrated)

    def test_receivedCubeRefusesBadMessages(self) -> None:
        module = self._receivedCubeModule()
        band = np.zeros((3, 4), dtype=np.uint16)
        for defect, options, fragment in (
            ("bad CRC", {"crc": 1}, "CRC does not match"),
            ("another type", {"messageType": "STRING"}, "not an IMAGE"),
            ("three components", {"components": 3, "pixelBytes": band.tobytes() * 3},
             "3 components"),
            ("int16", {"scalarCode": 4}, "not uint16 or float32"),
            ("two bands at once", {"subvolume": (4, 3, 2)}, "not one whole band"),
            ("offset past the cube", {"subvolumeOffset": (0, 0, 5)}, "not one whole band"),
            ("part of a band", {"subvolume": (4, 2, 1), "pixelBytes": band[:2].tobytes()},
             "not one whole band"),
            ("short pixels", {"pixelBytes": band.tobytes()[:-2]}, "bytes of pixels"),
            ("band number disagrees", {"headerVersion": 2,
                                       "metadata": {"SLIAFlow.BandNumber": "4"}},
             "says it is band 4"),
            # Undefined in OpenIGTLink: read as little endian, 1 became 256.
            ("byte order code 0", {"endianCode": 0}, "byte order code 0"),
            ("byte order code 3", {"endianCode": 3}, "byte order code 3"),
            ("header version 0", {"headerVersion": 0}, "header version 0"),
            ("header version 3", {"headerVersion": 3}, "header version 3"),
            ("image header version 99", {"imageVersion": 99}, "image header version 99"),
            ("no pixels", {"band": np.zeros((2, 0), dtype=np.uint16), "bands": 1, "offset": 0},
             "no pixels"),
        ):
            with self.subTest(defect=defect):
                packing = {"band": band, "bands": 5, "offset": 2, **options}
                with self.assertRaises(module.RefusedMessage) as raised:
                    self._parsedBand(self._packedBand(**packing))
                self.assertIn(fragment, str(raised.exception))

        # Through the reader: a refused message ends the cube being received
        # (contract section 5), and reception resumes at a valid band 1.
        values = np.arange(3 * 12, dtype=np.uint16).reshape(3, 3, 4)
        whole = b"".join(self._packedBand(values[offset], bands=3, offset=offset)
                         for offset in range(3))
        stream = (self._packedBand(values[0] + 1, bands=3, offset=0)
                  + self._packedBand(values[1] + 1, bands=3, offset=1, crc=1)
                  + self._packedBand(values[1] + 1, bands=3, offset=1)
                  + self._packedBand(values[2] + 1, bands=3, offset=2)
                  + whole)
        with self._rawSender(stream) as port:
            reader = module.HsCubeReader("127.0.0.1", port)
            reader.start()
            try:
                messages, completed = self._pollUntil(
                    reader, lambda messages, completed: completed is not None, "the cube")
            finally:
                reader.stop()
        self.assertEqual([message.refusal is not None for message in messages],
                         [False, True, False, False, False, False, False])
        self.assertIn("CRC", messages[1].refusal)
        np.testing.assert_array_equal(completed.values, values)

    def test_receivedCubeAssemblesBandsByOffset(self) -> None:
        """Each band goes to its offset, and a cube is bands 1 to N in order (contract 5)."""
        module = self._receivedCubeModule()
        for dtype in (np.uint16, np.float32):
            with self.subTest(dtype=np.dtype(dtype).name):
                cube = (np.arange(4 * 3 * 5).reshape(4, 3, 5) * 3).astype(dtype)
                assembler = module.CubeAssembler()
                assembler.connectionOpened()
                completed = [assembler.accept(self._band(cube[offset], offset, bands=4),
                                              now=float(offset))
                             for offset in range(4)]
                self.assertEqual(completed[:3], [None, None, None])
                self.assertIsNotNone(completed[3], "Every band arrived and no cube was handed over")
                np.testing.assert_array_equal(completed[3].values, cube)
                self.assertEqual(completed[3].values.dtype, np.dtype(dtype))
                progress = assembler.progress()
                self.assertEqual((progress.bandsReceived, progress.bandsDeclared,
                                  progress.complete), (4, 4, True))
        # SLIA-047: every band arrived, but out of order, so not as one capture.
        cube = np.arange(4 * 3 * 5, dtype=np.uint16).reshape(4, 3, 5)
        assembler = module.CubeAssembler()
        assembler.connectionOpened()
        completed = [assembler.accept(self._band(cube[offset], offset, bands=4), now=float(index))
                     for index, offset in enumerate((2, 0, 3, 1))]
        self.assertEqual(completed, [None] * 4, "Bands out of order were handed over as a cube")
        assembler = module.CubeAssembler()
        assembler.connectionOpened()
        bigEndian = np.array([[1, 258]], dtype=">u2")
        completed = assembler.accept(self._band(bigEndian, 0, bands=1), now=0.0)
        np.testing.assert_array_equal(completed.values[0], [[1, 258]])
        self.assertTrue(completed.values.dtype.isnative)

    def test_receivedCubeStartsANewCube(self) -> None:
        module = self._receivedCubeModule()
        assembler = module.CubeAssembler()
        assembler.connectionOpened()
        cube = np.arange(5 * 12, dtype=np.uint16).reshape(5, 3, 4)
        for offset in (0, 1, 2):
            assembler.accept(self._band(cube[offset], offset, bands=5), now=float(offset))
        # An offset the cube already holds starts the next cube.
        assembler.accept(self._band(cube[1], 1, bands=5), now=3.0)
        progress = assembler.progress()
        self.assertEqual((progress.bandsReceived, progress.bandsDeclared, progress.complete),
                         (1, 5, False))
        self.assertEqual(progress.previousIncompleteDetail, "Missing bands: 4-5.")

        # A size or type that changes ends the cube and starts another.
        assembler.accept(self._band(cube[2], 2, bands=5), now=4.0)
        assembler.accept(self._band(cube[0].astype(np.float32), 0, bands=5), now=5.0)
        progress = assembler.progress()
        self.assertEqual(progress.bandsReceived, 1)
        self.assertIn("Missing bands: 1, 4-5.", progress.previousIncompleteDetail)
        self.assertIn("4 x 3 x 5 float32", progress.previousIncompleteDetail)
        completed = None
        for offset in range(1, 5):
            completed = assembler.accept(
                self._band(cube[offset].astype(np.float32), offset, bands=5), now=6.0 + offset)
        np.testing.assert_array_equal(completed.values, cube.astype(np.float32))

    def test_receivedCubeNamesMissingBands(self) -> None:
        module = self._receivedCubeModule()
        assembler = module.CubeAssembler(idleSec=10.0)
        assembler.connectionOpened()
        cube = np.arange(7 * 12, dtype=np.uint16).reshape(7, 3, 4)
        for offset in (0, 1, 3, 5):
            assembler.accept(self._band(cube[offset], offset, bands=7), now=float(offset))
        assembler.tick(now=14.9)
        self.assertIsNone(assembler.progress().incompleteDetail, "Ended before 10 s of silence")
        assembler.tick(now=15.0)
        self.assertEqual(assembler.progress().incompleteDetail, "Missing bands: 3, 5, 7.")
        self.assertFalse(assembler.assembling, "An incomplete cube was kept")

        # A sender that disconnects leaves its cube incomplete too.
        assembler.accept(self._band(cube[0], 0, bands=7), now=20.0)
        assembler.connectionLost()
        self.assertEqual(assembler.progress().incompleteDetail, "Missing bands: 2-7.")
        self.assertFalse(assembler.assembling)

    def test_receivedCubeLateConnectionMissesFirstBand(self) -> None:
        """Measured on the app: a client that joined late missed band 1 (SLIA-030)."""
        module = self._receivedCubeModule()
        assembler = module.CubeAssembler()
        assembler.connectionOpened()
        cube = np.arange(5 * 12, dtype=np.uint16).reshape(5, 3, 4)
        for offset in (1, 2, 4):
            assembler.accept(self._band(cube[offset], offset, bands=5), now=float(offset))
        assembler.connectionLost()
        self.assertEqual(assembler.progress().incompleteDetail,
                         "Missing bands: 1 (connected after the capture started), 4.")

    def test_receivedCubeLateConnectionNeverMixesTwoCubes(self) -> None:
        """A connection that joined mid-cube must not fill that cube's gaps from the next one."""
        module = self._receivedCubeModule()
        assembler = module.CubeAssembler(idleSec=10.0)
        assembler.connectionOpened()
        first = np.full((5, 3, 4), 1, dtype=np.uint16)
        second = np.full((5, 3, 4), 2, dtype=np.uint16)
        for offset in (3, 4):
            assembler.accept(self._band(first[offset], offset, bands=5), now=0.1 * offset)
        completed = None
        for offset in (0, 1, 2):
            completed = assembler.accept(self._band(second[offset], offset, bands=5),
                                         now=1.0 + 0.1 * offset)
        self.assertIsNone(completed, "Bands of two cubes were put together as one")
        progress = assembler.progress()
        self.assertEqual((progress.bandsReceived, progress.complete), (3, False))
        self.assertEqual(progress.previousIncompleteDetail,
                         "Missing bands: 1-3 (connected after the capture started).")
        # The next cube, received from its first band, completes.
        for offset in (3, 4):
            completed = assembler.accept(self._band(second[offset], offset, bands=5),
                                         now=2.0 + 0.1 * offset)
        np.testing.assert_array_equal(completed.values, second)

    # SLIA-047: where a capture begins and ends, by the processing contract's
    # section 5 (docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md). Captures
    # A and B are placeholder cubes of three bands, all 1 and all 2.

    def _captureBands(self, sequence, *, senderCaptureIds=None):
        """Feed (capture, band number) pairs one second apart; the cubes handed over."""
        module = self._receivedCubeModule()
        assembler = module.CubeAssembler(idleSec=10.0)
        assembler.connectionOpened()
        cubes = []
        for index, (capture, number) in enumerate(sequence):
            values = np.full((3, 4), capture, dtype=np.float32)
            senderCaptureId = None if senderCaptureIds is None else senderCaptureIds[index]
            cube = assembler.accept(self._band(values, number - 1, bands=3,
                                               senderCaptureId=senderCaptureId),
                                    now=float(index))
            if cube is not None:
                cubes.append(cube)
        return assembler, cubes

    def test_receivedCubeNeverMixesTwoCaptures(self) -> None:
        """A1, A3, B2 is no cube, its missing bands named; A1, A3, B1, B2, B3 is B alone."""
        assembler, cubes = self._captureBands([(1, 1), (1, 3), (2, 2)])
        self.assertEqual(cubes, [], "Bands of two captures were handed over as one cube")
        assembler.connectionLost()
        self.assertEqual([dropped.detail for dropped in assembler.takeDropped()],
                         ["Missing bands: 2.", "Missing bands: 1, 3."])

        _assembler, cubes = self._captureBands([(1, 1), (1, 3), (2, 1), (2, 2), (2, 3)])
        self.assertEqual(len(cubes), 1)
        np.testing.assert_array_equal(cubes[0].values, np.full((3, 3, 4), 2, dtype=np.float32))

    def test_receivedCubeSenderCaptureIdSeparatesCaptures(self) -> None:
        """A1, A2, B3 is no cube when the sender names its captures, or names only some bands."""
        for ids in (["a", "a", "b"], ["a", "a", None], [None, "a", "a"]):
            with self.subTest(senderCaptureIds=ids):
                _assembler, cubes = self._captureBands([(1, 1), (1, 2), (2, 3)],
                                                       senderCaptureIds=ids)
                self.assertEqual(cubes, [])

    def test_receivedCubeWithoutSenderCaptureIdTheKnownLimitStays(self) -> None:
        """ADR-0008's known limit, recorded: A1, A2, B3 without the sender's IDs is one cube.

        The app's stream marks neither the start nor the end of a capture, so a
        capture that lost its last band followed by one that lost exactly the
        bands before it cannot be told from one capture.
        """
        _assembler, cubes = self._captureBands([(1, 1), (1, 2), (2, 3)])
        self.assertEqual(len(cubes), 1)
        np.testing.assert_array_equal(cubes[0].values[:, 0, 0], [1, 1, 2])

    def test_receivedCubeRefusesABadCaptureId(self) -> None:
        """A band with the distributor's capture ID must say which contract it follows."""
        module = self._receivedCubeModule()
        band = np.zeros((3, 4), dtype=np.float32)
        captureId = "0123456789abcdef0123456789abcdef"
        accepted = self._parsedBand(self._packedBand(
            band, bands=5, offset=2, headerVersion=2,
            metadata={"SLIAFlow.CaptureId": captureId, "SLIAFlow.ContractVersion": "1.0"}))
        self.assertEqual(accepted.metadata["SLIAFlow.CaptureId"], captureId)
        for defect, metadata, fragment in (
            ("no contract version", {"SLIAFlow.CaptureId": captureId}, "contract version"),
            ("another major version", {"SLIAFlow.CaptureId": captureId,
                                       "SLIAFlow.ContractVersion": "2.0"}, "contract version 2.0"),
            ("not 32 hexadecimal characters", {"SLIAFlow.CaptureId": "A1",
                                               "SLIAFlow.ContractVersion": "1.0"}, "capture ID A1"),
        ):
            with self.subTest(defect=defect):
                with self.assertRaises(module.RefusedMessage) as raised:
                    self._parsedBand(self._packedBand(band, bands=5, offset=2, headerVersion=2,
                                                      metadata=metadata))
                self.assertIn(fragment, str(raised.exception))

    def _packedString(self, text, *, deviceName, metadata) -> bytes:
        """A header version 2 STRING, packed from the OpenIGTLink layout."""
        import struct

        encoded = text.encode()
        content = struct.pack("> H H", 3, len(encoded)) + encoded
        entries = b"".join(struct.pack("> H H I", len(key.encode()), 3, len(value.encode()))
                           for key, value in metadata.items())
        metadataHeader = struct.pack("> H", len(metadata)) + entries
        metadataBody = b"".join(key.encode() + value.encode() for key, value in metadata.items())
        body = (struct.pack("> H H I I", 12, len(metadataHeader), len(metadataBody), 0)
                + content + metadataHeader + metadataBody)
        header = struct.pack("> H 12s 20s I I Q Q", 2, b"STRING", deviceName.encode(), 0, 0,
                             len(body), self._bitwiseCrc64(body))
        return header + body

    def test_distributorStatusIsShownOnTheHsCubeRow(self) -> None:
        """SLIA-047: the distributor's status on the HS Cube port is its text, not a refusal."""
        text = "Dropped an incomplete cube of 109 bands. Missing bands: 57."
        status = self._packedString(text, deviceName="DistributorStatus", metadata={
            "SLIAFlow.ContractVersion": "1.0", "SLIAFlow.State": "skipped",
            "SLIAFlow.Reason": text})
        _, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        with self._rawSender(status) as port, self._connectionSettings(
                widget, liveViewPort=0, stereoPort=0, hsCubePort=port, expectedBands=109):
            widget._onConnectClicked()
            try:
                shown = self._waitInTheEventLoop(
                    lambda: any(text in row["lastMessage"] for row in self._connectionRows(widget)),
                    self.CONNECTION_TIMEOUT_SEC, 100)
                rows = self._connectionRows(widget)
                self.assertTrue(shown, f"The status text is not on the HS Cube row: {rows}")
                (row,) = [row for row in rows if text in row["lastMessage"]]
                self.assertNotIn("Refused", widget.ui.connectionsDetailLabel.text)
                self.assertNotEqual(row["state"], self.STATE_ERROR)
            finally:
                widget._onConnectClicked()

    DISTRIBUTOR_READY_LINE = "[distributor] ready. Press Ctrl+C to stop."

    def test_receivedCubeFromTheDistributorKeepsItsCaptureId(self) -> None:
        """SLIA-047: the stand-in's cube, through the distributor, keeps the distributor's ID."""
        import re

        _, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        with self._runningStandIn() as standIn:
            for attempt in range(1, self.STAND_IN_START_ATTEMPTS + 1):
                slicerPort = self._freeBasePort()
                started = self._startVenvPython(
                    ["-m", "stratum_processing.distributor",
                     "--app-port", str(standIn["basePort"] + 2), "--slicer-port", str(slicerPort),
                     "--uc1-port", str(slicerPort + 1), "--uc2-port", str(slicerPort + 2)],
                    "The distributor", self.DISTRIBUTOR_READY_LINE, folder="processing")
                if started.ready:
                    break
                report = started.report()
                started.stop()
                if not (self.STAND_IN_PORT_TAKEN in report
                        and attempt < self.STAND_IN_START_ATTEMPTS):
                    self.fail(f"The distributor did not start.\n{report}")
            with self._reportingVenvPython(started), self._connectionSettings(
                    widget, **self._standInSettings(standIn, liveViewPort=0, stereoPort=0,
                                                    hsCubePort=slicerPort)):
                widget._onConnectClicked()
                try:
                    arrived = self._waitInTheEventLoop(
                        lambda: widget.logic.receivedCubeNode() is not None,
                        self.CONNECTION_TIMEOUT_SEC)
                    self.assertTrue(arrived, f"No cube from the distributor; rows: "
                                             f"{self._connectionRows(widget)}")
                    node = widget.logic.receivedCubeNode()
                    np.testing.assert_array_equal(slicer.util.arrayFromVolume(node),
                                                  standIn["values"])
                    printed = re.findall(r"capture ID ([0-9a-f]{32})", "".join(started.lines))
                    self.assertTrue(printed, "The distributor printed no capture ID")
                    self.assertEqual(node.GetAttribute("SLIAFlow.CaptureId"), printed[0])
                    self.assertEqual(node.GetAttribute("SLIAFlow.DistributorCaptureId"),
                                     printed[0])
                    self.assertEqual(node.GetAttribute("SLIAFlow.DataOrigin"), "simulated")
                finally:
                    widget._onConnectClicked()

    def test_receivedCubeFromTheStandInInBothHeaderVersions(self) -> None:
        module = self._receivedCubeModule()
        for appHeader, raw in ((False, False), (True, False), (True, True)):
            with self.subTest(appHeader=appHeader, raw=raw), self._runningStandIn(
                    appHeader=appHeader, raw=raw) as standIn:
                reader = module.HsCubeReader("127.0.0.1", standIn["basePort"] + 2)
                reader.start()
                try:
                    _messages, completed = self._pollUntil(
                        reader, lambda messages, completed: completed is not None,
                        "the stand-in's cube")
                finally:
                    reader.stop()
                np.testing.assert_array_equal(completed.values, standIn["values"])
                self.assertEqual(completed.dtype.name, standIn["values"].dtype.name)
                # Only header version 2 carries the stand-in's simulated mark.
                self.assertEqual(completed.simulated, not appHeader)
                if not appHeader:
                    self.assertIn("stand-in", completed.simulationDetail)

    def test_receivedCubeSurvivesABusyMainThread(self) -> None:
        """No band is lost while the main thread is held for 2 s, as a UC1 load can."""
        module = self._receivedCubeModule()
        bands = 40
        # 20 bands/s, faster than the app's measured 8.8 bands/s.
        with self._runningStandIn(bands=bands, bandInterval=0.05, appHeader=True) as standIn:
            reader = module.HsCubeReader("127.0.0.1", standIn["basePort"] + 2)
            reader.start()
            try:
                first, _ = self._pollUntil(reader, lambda messages, completed: messages,
                                           "the first band")
                busyUntil = time.monotonic() + 2.0
                spins = 0
                while time.monotonic() < busyUntil:
                    spins += 1
                rest, completed = self._pollUntil(
                    reader, lambda messages, completed: completed is not None, "the whole cube")
            finally:
                reader.stop()
        self.assertGreater(spins, 0)
        self.assertEqual(len(first) + len(rest), bands)
        self.assertTrue(all(message.refusal is None for message in first + rest))
        np.testing.assert_array_equal(completed.values, standIn["values"])

    @staticmethod
    def _waitInTheEventLoop(predicate, timeoutSec: float, checkMs: int = 500) -> bool:
        """Wait inside Qt's event loop, as Slicer does when no Python runs; True if met.

        A loop of processEvents() and sleep() releases the GIL itself, and
        hides what another Python thread gets while Slicer is idle.
        """
        import qt

        loop = qt.QEventLoop()
        check = qt.QTimer()
        check.setInterval(checkMs)

        def onCheck():
            if predicate():
                loop.quit()

        check.connect("timeout()", onCheck)
        deadline = qt.QTimer()
        deadline.setSingleShot(True)
        deadline.setInterval(int(timeoutSec * 1000))
        deadline.connect("timeout()", loop.quit)
        check.start()
        deadline.start()
        try:
            loop.exec_()
        finally:
            check.stop()
            deadline.stop()
        return predicate()

    def test_receivedCubeArrivesWhileSlicerWaitsForEvents(self) -> None:
        """Bands of a real size arrive while the main thread waits in Qt's event loop.

        Slicer's main thread keeps Python's GIL there. The reader then ran a
        moment every few hundred milliseconds, and the app and the stand-in
        closed the connection after a few bands (SLIA-036 verification).
        """
        _, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        bands = 20
        # 1 MB a band: its CRC and copy take hundreds of GIL hand-overs.
        with self._runningStandIn(bands=bands, samples=512, lines=512,
                                  bandInterval=0) as standIn, self._connectionSettings(
                widget, **self._standInSettings(standIn, liveViewPort=0, stereoPort=0,
                                                expectedBands=bands)):
            widget._onConnectClicked()
            arrived = self._waitInTheEventLoop(
                lambda: widget.logic.receivedCubeNode() is not None, self.CONNECTION_TIMEOUT_SEC)
            self.assertTrue(arrived, f"No cube while Slicer waited for events; rows: "
                                     f"{self._connectionRows(widget)}; detail: "
                                     f"{widget.ui.connectionsDetailLabel.text}")
            np.testing.assert_array_equal(
                slicer.util.arrayFromVolume(widget.logic.receivedCubeNode()), standIn["values"])
            widget._onConnectClicked()
            self.assertFalse(widget.logic.connections._gilYieldTimer.isActive(),
                             "The main thread still sleeps for a reader that was stopped")

    def test_imageSlabMessageIsAssembledByOpenIGTLinkIF(self) -> None:
        """The stand-in's app form is what OpenIGTLinkIF itself reads as one cube."""
        self.assertTrue(hasattr(slicer, "vtkMRMLIGTLConnectorNode"),
                        "OpenIGTLinkIF is not loaded; run-slicer-tests.ps1 must load it")
        with self._runningStandIn(appHeader=True, bandInterval=0.2) as standIn:
            connector = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLIGTLConnectorNode")
            connector.SetSaveWithScene(False)
            try:
                connector.SetTypeClient("127.0.0.1", standIn["basePort"] + 2)
                self.assertTrue(connector.Start())
                assembled = False
                deadline = time.monotonic() + self.CONNECTION_TIMEOUT_SEC
                while not assembled and time.monotonic() < deadline:
                    slicer.app.processEvents()
                    for index in range(connector.GetNumberOfIncomingMRMLNodes()):
                        node = connector.GetIncomingMRMLNode(index)
                        if node is None or node.GetImageData() is None:
                            continue
                        array = slicer.util.arrayFromVolume(node)
                        assembled = (array.shape == standIn["values"].shape
                                     and np.array_equal(array, standIn["values"]))
                    time.sleep(0.01)
                self.assertTrue(assembled, "OpenIGTLinkIF did not assemble the bands into the cube")
            finally:
                connector.Stop()
                incoming = [connector.GetIncomingMRMLNode(index)
                            for index in range(connector.GetNumberOfIncomingMRMLNodes())]
                for node in incoming:
                    if node is not None and slicer.mrmlScene.IsNodePresent(node):
                        slicer.mrmlScene.RemoveNode(node)
                slicer.mrmlScene.RemoveNode(connector)

    # --- The received cube in the module ------------------------------------

    def _receivedCube(self, values, *, simulated=False, detail=None, captureId=None,
                      calibration=None):
        """A complete cube, in the image SLIAFlow assembles into, as the reader hands it over.

        `captureId` is the distributor's, as its bands carry it; None is a cube
        from the app itself.
        """
        values = np.asarray(values)
        image, view = SLIAFlowLogic.allocateReceivedCube(*values.shape, values.dtype)
        view[...] = values
        return self._receivedCubeModule().AssembledCube(
            image, view, "HsCube", simulated, detail, host="127.0.0.1", port=18946,
            receivedAt=self.RECEIVED_AT, captureId=captureId, calibrationDetail=calibration)

    def _deliverReceivedCube(self, widget, cube):
        """Hand a completed cube to the widget the way the Connections timer does."""
        widget.logic.connections._completedCube = cube
        widget._refreshConnections()
        return widget.logic.receivedCubeNode()

    @contextlib.contextmanager
    def _widgetForReceivedCubes(self):
        _, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        try:
            yield widget
        finally:
            widget._forgetReceivedCube()

    def test_receivedCubeProvenance(self) -> None:
        with self._widgetForReceivedCubes() as widget:
            node = self._deliverReceivedCube(widget, self._receivedCube(self._floatCubeValues(109)))
            self.assertIsNotNone(node, "The completed cube was not taken")
            self.assertEqual(node.GetAttribute("SLIAFlow.DataOrigin"), "received")
            self.assertEqual(node.GetAttribute("SLIAFlow.RecordedCase"), self.RECEIVED_CUBE_NAME)
            detail = node.GetAttribute("SLIAFlow.SimulationDetail")
            for fragment in ("calibrated float32 cube", "127.0.0.1:18946",
                             "IUMA's AcquisitionSystemApp", "2026-10-06 14:25:30",
                             "captured it live or replayed a stored cube",
                             "cannot tell apart"):
                with self.subTest(fragment=fragment):
                    self.assertIn(fragment, detail)
            self.assertNotIn("simulated", detail)

    def test_standInCubeStaysSimulated(self) -> None:
        detail = ("stand-in for IUMA's acquisition app, recorded IUMA LCTF capture cube, "
                  "calibrated by IUMA (simulated acquisition)")
        with self._widgetForReceivedCubes() as widget:
            node = self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(109), simulated=True, detail=detail))
            self.assertEqual(node.GetAttribute("SLIAFlow.DataOrigin"), "simulated")
            self.assertTrue(node.GetAttribute("SLIAFlow.SimulationDetail").startswith(detail))

    def test_receivedRawCubeKeepsItsCounts(self) -> None:
        raw = self._rawCubeValues(109)
        with self._widgetForReceivedCubes() as widget:
            cube = self._receivedCube(raw)
            node = self._deliverReceivedCube(widget, cube)
            self.assertIs(node.GetImageData(), cube.owner, "The received cube was copied")
            array = slicer.util.arrayFromVolume(node)
            self.assertEqual(array.dtype, np.uint16)
            np.testing.assert_array_equal(array, raw)
            # Raw counts are previewed against the cube's brightest count, not reflectance 1.0.
            preview = widget.logic.acceptColourPreview(node)
            rgb = np.array(slicer.util.arrayFromVolume(preview))[0]
            fullScale = float(raw.max())
            for channel, nanometres in enumerate(self.PREVIEW_WAVELENGTHS_NM):
                band = self.LCTF_WAVELENGTHS_NM.index(nanometres)
                expected = np.floor(raw[band].astype(np.float64) * 255.0 / fullScale + 0.5)
                np.testing.assert_array_equal(rgb[..., channel], expected.astype(np.uint8))
            chart = widget.logic.showPixelSpectrum(node, 1, 2)
            self.assertEqual(chart.GetYAxisTitle(), "Raw count (uncalibrated)")

    def test_receivedCubeWavelengthsAreAssumedOnlyFor109Bands(self) -> None:
        with self._widgetForReceivedCubes() as widget:
            node = self._deliverReceivedCube(widget, self._receivedCube(self._floatCubeValues(109)))
            self.assertEqual(widget.logic.cubeWavelengths(node),
                             tuple(float(value) for value in self.LCTF_WAVELENGTHS_NM))
            self.assertIn("assumed", node.GetAttribute("SLIAFlow.WavelengthsAssumed"))

            node = self._deliverReceivedCube(widget, self._receivedCube(self._floatCubeValues(5)))
            self.assertEqual(widget.logic.cubeWavelengths(node), ())
            self.assertIsNone(node.GetAttribute("SLIAFlow.WavelengthsAssumed"))
            with self.assertRaises(ValueError):
                widget.logic.showPixelSpectrum(node, 0, 0)
            with self.assertRaises(ValueError):
                widget.logic.acceptColourPreview(node)

    def test_receivedCubeReplacesThePreviousOne(self) -> None:
        with self._widgetForReceivedCubes() as widget:
            first = self._receivedCube(self._floatCubeValues(5))
            firstId = self._deliverReceivedCube(widget, first).GetID()
            second = self._receivedCube(self._rawCubeValues(5))
            secondNode = self._deliverReceivedCube(widget, second)
            owned = [node for node in slicer.util.getNodesByClass("vtkMRMLScalarVolumeNode")
                     if node.GetAttribute("SLIAFlow.Owner") == "ReceivedCube"]
            self.assertEqual([node.GetID() for node in owned], [secondNode.GetID()])
            self.assertIsNone(slicer.mrmlScene.GetNodeByID(firstId))
            # Nothing but this test still holds the first cube's memory.
            self.assertEqual(first.owner.GetReferenceCount(), 1)

    @contextlib.contextmanager
    def _appSourcePresentation(self):
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            self.skipTest("Requires the maintained headful Slicer test target")
        layoutNode = layoutManager.layoutLogic().GetLayoutNode()
        previousLayout = int(layoutNode.GetViewArrangement())
        with self._widgetForReceivedCubes() as widget:
            previousSource = widget._parameterNode.cubeSource
            try:
                self.assertTrue(widget._activatePresentation())
                widget._parameterNode.cubeSource = self.CUBE_SOURCE_APP
                widget._onCubeSourceChanged()
                yield widget, layoutManager
            finally:
                widget.ui.cubeDisplaySelector.setCurrentIndex(0)
                widget._parameterNode.cubeSource = previousSource
                widget._deactivatePresentation(restore=True)
                if int(layoutNode.GetViewArrangement()) != previousLayout:
                    layoutManager.setLayout(previousLayout)

    def test_hsCubePanelWaitsForACubeFromTheApp(self) -> None:
        with self._appSourcePresentation() as (widget, layoutManager):
            composite = layoutManager.sliceWidget(widget.CUBE_VIEW_NAME).sliceLogic() \
                .GetSliceCompositeNode()
            self.assertIn("Waiting for a complete cube from the app",
                          widget.panelMessage(widget.CUBE_VIEW_NAME))
            self.assertIsNone(composite.GetBackgroundVolumeID())
            widget._parameterNode.cubeSource = self.CUBE_SOURCE_DISK
            widget._onCubeSourceChanged()
            self.assertEqual(widget.panelMessage(widget.CUBE_VIEW_NAME),
                             "Waiting for the hyperspectral cube.")

    def test_receivedCubeIsShownInTheHsCubePanel(self) -> None:
        with self._appSourcePresentation() as (widget, layoutManager):
            composite = layoutManager.sliceWidget(widget.CUBE_VIEW_NAME).sliceLogic() \
                .GetSliceCompositeNode()
            node = self._deliverReceivedCube(widget, self._receivedCube(self._floatCubeValues(109)))
            self.assertEqual(composite.GetBackgroundVolumeID(), node.GetID())
            self.assertEqual(widget.panelMessage(widget.CUBE_VIEW_NAME), "")
            self._waitForCaption(widget, layoutManager, widget.CUBE_VIEW_NAME, (
                "Cube received from the app", "calibrated reflectance", "assumed"))
            widget.ui.cubeDisplaySelector.setCurrentIndex(widget.CUBE_DISPLAY_PREVIEW)
            preview = widget.logic.colourPreviewNode()
            self.assertIsNotNone(preview, "No colour preview was built for the received cube")
            self.assertEqual(composite.GetBackgroundVolumeID(), preview.GetID())
            widget.ui.cubeDisplaySelector.setCurrentIndex(widget.CUBE_DISPLAY_BANDS)

            rawNode = self._deliverReceivedCube(widget, self._receivedCube(self._rawCubeValues(109)))
            self.assertEqual(composite.GetBackgroundVolumeID(), rawNode.GetID())
            self._waitForCaption(widget, layoutManager, widget.CUBE_VIEW_NAME, (
                "Cube received from the app", "raw counts, uncalibrated"))

            self._deliverReceivedCube(widget, self._receivedCube(self._floatCubeValues(5)))
            self._waitForCaption(widget, layoutManager, widget.CUBE_VIEW_NAME,
                                 ("wavelength not sent",))

    # --- Capture on a received cube --------------------------------------------

    @contextlib.contextmanager
    def _appSourceCaptureSession(self, **options):
        with self._captureSession(**options) as session:
            widget = session["widget"]
            previousSource = widget._parameterNode.cubeSource
            widget._parameterNode.cubeSource = self.CUBE_SOURCE_APP
            session["runFolder"] = session["root"] / self.RECEIVED_RUN_RELATIVE_PATH
            try:
                yield session
            finally:
                widget._cancelCapture()
                widget._forgetReceivedCube()
                widget._parameterNode.cubeSource = previousSource

    def _captureReceivedCube(self, session, values):
        widget = session["widget"]
        node = self._deliverReceivedCube(widget, self._receivedCube(values))
        self._startFakeCamera(session)
        self._showFrame(session, 10)
        widget._onCaptureClicked()
        return node

    def _assertCaptureRuns(self, widget):
        self.assertTrue(widget.captureInProgress,
                        f"The capture ended at once: {widget.ui.statusLabel.text} / "
                        f"{widget.ui.vascularStatusLabel.text}")

    def test_captureWithoutAReceivedCubeIsRefused(self) -> None:
        with self._appSourceCaptureSession(uc2=True) as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 10)
            widget._onCaptureClicked()
            self.assertFalse(widget.captureInProgress)
            self.assertFalse(widget.liveViewFrozen)
            self.assertIn("no complete cube has been received", widget.ui.statusLabel.text)
            self.assertEqual(session["processes"], [])
            self.assertEqual(list(session["captures"].glob("*.png")), [], "A snapshot was saved")

    def test_captureOnAReceivedFloat32CubeRunsUc1AndUc2(self) -> None:
        calibrated = self._helperModule("SLIAFlowCalibratedCube")
        values = self._floatCubeValues(109)
        with self._appSourceCaptureSession(uc2=True) as session:
            widget = session["widget"]
            node = self._captureReceivedCube(session, values)
            self._assertCaptureRuns(widget)
            self.assertEqual([Path(process.program).name for process in session["processes"]],
                             [self.UC2_EXECUTABLE_NAME, "stratum.opt.intermediate.exe"])
            runFolder = session["runFolder"]
            written = np.fromfile(runFolder / "LCTF_Calibrated_Cube_Single.dat",
                                  dtype="<f4").reshape(values.shape)
            np.testing.assert_array_equal(written, values)
            cube = calibrated.loadCalibratedCube(runFolder / "LCTF_Calibrated_Cube_Single.hdr")
            self.assertEqual(cube.wavelengths,
                             tuple(float(value) for value in self.LCTF_WAVELENGTHS_NM))
            self.assertEqual(self._uc2Process(session).arguments,
                             [runFolder.resolve().as_posix()])
            self.assertEqual(widget.logic.currentRun.case.name, self.RECEIVED_CUBE_NAME)
            # HS Cube keeps the received node, now this capture's.
            self.assertEqual(widget.logic.receivedCubeNode().GetID(), node.GetID())
            self.assertEqual(node.GetAttribute("SLIAFlow.CaptureId"), widget._captureId)

            self._finishUc2(session, seed=3)
            self._finishCapture(session, seed=4)
            self.assertFalse(widget.captureInProgress)
            self.assertIsNotNone(widget.logic.outputNode("imageRGB.bmp"))
            self.assertIsNotNone(widget.logic.vascularMapNode())
            self.assertIn("the cube received from the app", widget.ui.statusLabel.text)
            self.assertIn("received from the app", widget.ui.resultStatusLabel.text)
            self.assertNotIn("recorded cube", widget.ui.resultStatusLabel.text.lower())

    def test_captureOnADistributedCubeKeepsTheDistributorsCaptureId(self) -> None:
        """SLIA-047 review: Capture gives its run an ID of its own and keeps the distributor's."""
        distributorId = "0123456789abcdef0123456789abcdef"
        with self._appSourceCaptureSession(uc2=True) as session:
            widget = session["widget"]
            node = self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(109), captureId=distributorId))
            self.assertEqual(node.GetAttribute("SLIAFlow.DistributorCaptureId"), distributorId)
            self._startFakeCamera(session)
            self._showFrame(session, 10)
            widget._onCaptureClicked()
            self._assertCaptureRuns(widget)
            self.assertNotEqual(widget._captureId, distributorId)
            self.assertEqual(node.GetAttribute("SLIAFlow.CaptureId"), widget._captureId)
            # The cube can still be matched to the distributor's cube and its messages.
            self.assertEqual(node.GetAttribute("SLIAFlow.DistributorCaptureId"), distributorId)
            self._finishUc2(session, seed=3)
            self._finishCapture(session, seed=4)
            self.assertEqual(node.GetAttribute("SLIAFlow.DistributorCaptureId"), distributorId)

    def test_cubeFromTheAppHasNoDistributorCaptureId(self) -> None:
        with self._widgetForReceivedCubes() as widget:
            node = self._deliverReceivedCube(widget, self._receivedCube(self._floatCubeValues(5)))
            self.assertIsNone(node.GetAttribute("SLIAFlow.DistributorCaptureId"))
            self.assertRegex(node.GetAttribute("SLIAFlow.CaptureId"), r"^[0-9a-f]{32}$")

    def test_aDistributedCubeSentAgainAfterAReconnectionIsKept(self) -> None:
        """SLIA-047 review, contract section 10: Slicer ignores the distributor's replay.

        The distributor sends its newest cube again, under its capture ID, to a
        Slicer that connects again. It comes through the reader as a new cube;
        the received node and what was made from it stay. A cube with another
        capture ID, or one from the app itself, is new and replaces it.
        """
        module = self._receivedCubeModule()
        distributorId = "0123456789abcdef0123456789abcdef"
        otherId = "f" * 32
        asked = "A spectrum the operator asked for"
        with self._widgetForReceivedCubes() as widget:
            connections = widget.logic.connections
            previousSource = widget._parameterNode.cubeSource
            widget._parameterNode.cubeSource = self.CUBE_SOURCE_APP

            def throughTheReader(cube):
                update = module.ReaderUpdate(module.STATE_CONNECTED, 0.0, [],
                                             module.CubeProgress(5, 5, True), cube)

                class OneUpdate:
                    def poll(self):
                        return update

                connections._reader = OneUpdate()
                try:
                    connections._followReader(None, 0.0)
                finally:
                    connections._reader = None
                widget._refreshConnections()
                return widget.logic.receivedCubeNode()

            try:
                node = throughTheReader(self._receivedCube(self._floatCubeValues(5),
                                                           captureId=distributorId))
                widget.ui.spectrumLabel.setText(asked)
                replay = self._receivedCube(self._floatCubeValues(5), captureId=distributorId)
                self.assertTrue(widget.logic.holdsReceivedCube(replay))
                self.assertEqual(throughTheReader(replay).GetID(), node.GetID())
                self.assertEqual(widget.ui.spectrumLabel.text, asked)

                fromTheApp = self._receivedCube(self._floatCubeValues(5))
                self.assertFalse(widget.logic.holdsReceivedCube(fromTheApp))
                newer = throughTheReader(self._receivedCube(self._floatCubeValues(5),
                                                            captureId=otherId))
                self.assertNotEqual(newer.GetID(), node.GetID())
                self.assertEqual(newer.GetAttribute("SLIAFlow.DistributorCaptureId"), otherId)
                self.assertNotEqual(widget.ui.spectrumLabel.text, asked,
                                    "A new cube did not reset the spectrum")
            finally:
                widget._parameterNode.cubeSource = previousSource

    def test_outputsOfAReceivedCubeCarryItsProvenance(self) -> None:
        with self._appSourceCaptureSession(uc2=True) as session:
            widget = session["widget"]
            self._captureReceivedCube(session, self._floatCubeValues(109))
            self._assertCaptureRuns(widget)
            self._finishUc2(session, seed=3)
            self._finishCapture(session, seed=4)
            received = "calibrated float32 cube received over OpenIGTLink from 127.0.0.1:18946"
            outputs = [widget.logic.outputNode(name) for name in self.UC1_OUTPUT_FILE_NAMES]
            for node, producer in ([(node, "real UC1 pipeline") for node in outputs]
                                   + [(widget.logic.vascularMapNode(),
                                       "real UC2 blood-vessel enhancement")]):
                with self.subTest(node=node.GetName()):
                    self.assertEqual(node.GetAttribute("SLIAFlow.DataOrigin"), "received")
                    self.assertEqual(node.GetAttribute("SLIAFlow.RecordedCase"),
                                     self.RECEIVED_CUBE_NAME)
                    self.assertTrue(node.GetAttribute("SLIAFlow.SimulationDetail").startswith(
                        f"{producer}, {received}"), node.GetAttribute("SLIAFlow.SimulationDetail"))

    def test_resultKeepsTheOriginOfItsOwnCube(self) -> None:
        """A stand-in result stays described as the stand-in's after a capture on the app's fails."""
        with self._appSourceCaptureSession(uc2=True) as session:
            widget = session["widget"]
            standIn = self._receivedCube(self._floatCubeValues(109), simulated=True,
                                         detail="stand-in fixture")
            self._deliverReceivedCube(widget, standIn)
            self._startFakeCamera(session)
            self._showFrame(session, 10)
            widget._onCaptureClicked()
            self._assertCaptureRuns(widget)
            self._finishUc2(session, seed=3)
            self._finishCapture(session, seed=4)
            self.assertIn("stand-in", widget.ui.resultStatusLabel.text)

            # The app's cube, with no wavelengths to map: the capture fails at once
            # and the stand-in's result stays shown.
            self._captureReceivedCube(session, self._floatCubeValues(5))
            self.assertFalse(widget.captureInProgress)
            self.assertIn("received from the app", widget.ui.statusLabel.text)
            self.assertIn("stand-in", widget.ui.resultStatusLabel.text)
            self.assertNotIn("received from the app", widget.ui.resultStatusLabel.text)

    def test_runCubeKeptByADisconnectIsRemovedWhenItsCaptureEnds(self) -> None:
        with self._appSourceCaptureSession(uc2=True) as session:
            widget = session["widget"]
            self._captureReceivedCube(session, self._floatCubeValues(109))
            self._assertCaptureRuns(widget)
            runCube = session["runFolder"] / "LCTF_Calibrated_Cube_Single.dat"
            # Disconnect while UC1 and UC2 still read it.
            widget._forgetReceivedCube()
            self.assertTrue(runCube.exists(), "The cube a running capture reads was removed")
            self._finishUc2(session, seed=3)
            self.assertTrue(runCube.exists(), "Removed while UC1 still reads it")
            self._finishCapture(session, seed=4)
            self.assertFalse(widget.captureInProgress)
            self.assertFalse(runCube.exists(), "The run cube outlived its capture")
            self.assertFalse(runCube.with_suffix(".hdr").exists())

    def test_captureOnAReceivedUint16CubeRunsNothing(self) -> None:
        with self._appSourceCaptureSession(uc2=True) as session:
            widget = session["widget"]
            node = self._captureReceivedCube(session, self._rawCubeValues(109))
            self.assertEqual(session["processes"], [], "A run was started on raw counts")
            self.assertFalse(widget.captureInProgress)
            self.assertFalse(widget.liveViewFrozen)
            for label in (widget.ui.statusLabel, widget.ui.vascularStatusLabel):
                with self.subTest(label=label.objectName):
                    self.assertIn("raw uint16", label.text)
                    self.assertIn("calibrated float32 stream", label.text)
            self.assertFalse((session["runFolder"] / "LCTF_Calibrated_Cube_Single.dat").exists())
            self.assertEqual(widget.logic.receivedCubeNode().GetID(), node.GetID(),
                             "The raw cube left HS Cube")

    def test_captureOnAReceivedCubeOfAnotherBandCountIsRefused(self) -> None:
        with self._appSourceCaptureSession(uc2=True) as session:
            widget = session["widget"]
            self._captureReceivedCube(session, self._floatCubeValues(5))
            self.assertEqual(session["processes"], [])
            self.assertFalse(widget.captureInProgress)
            self.assertIn("no wavelengths", widget.ui.statusLabel.text)
            self.assertIn("not classified", widget.ui.statusLabel.text)

    def test_cubeCompletedDuringACaptureWaitsForItsEnd(self) -> None:
        first = self._floatCubeValues(109)
        second = self._floatCubeValues(109, shift=0.5)
        with self._appSourceCaptureSession() as session:
            widget = session["widget"]
            node = self._captureReceivedCube(session, first)
            self._assertCaptureRuns(widget)
            self._deliverReceivedCube(widget, self._receivedCube(second))
            self.assertEqual(widget.logic.receivedCubeNode().GetID(), node.GetID(),
                             "A new cube replaced the one the capture runs on")
            np.testing.assert_array_equal(slicer.util.arrayFromVolume(node), first)
            self._finishCapture(session, seed=4)
            self.assertFalse(widget.captureInProgress)
            np.testing.assert_array_equal(
                slicer.util.arrayFromVolume(widget.logic.receivedCubeNode()), second)

    # --- Lifetime --------------------------------------------------------------------

    def test_receivedCubeIsFreedOnDisconnectAndSceneClose(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        with self._fixtureDirectory() as root:
            widget.logic.setRunEnvironment(repositoryRoot=root)
            runCube = root / self.RECEIVED_RUN_RELATIVE_PATH / "LCTF_Calibrated_Cube_Single.dat"
            try:
                with self._runningStandIn() as standIn, self._connectionSettings(
                        widget, **self._standInSettings(standIn, liveViewPort=0, stereoPort=0)):
                    widget._onConnectClicked()
                    self._waitForRow(widget, "HS Cube",
                                     lambda row: row["state"].startswith(self.STATE_CUBE_COMPLETE),
                                     "HS Cube to complete")
                    self.assertIsNotNone(widget.logic.receivedCubeNode(),
                                         "The completed cube was not taken")
                    # As left by an earlier Capture on a received cube.
                    runCube.parent.mkdir(parents=True, exist_ok=True)
                    runCube.write_bytes(b"test fixture")
                    widget._onConnectClicked()
                    self.assertIsNone(widget.logic.receivedCubeNode(), "Disconnect kept the cube")
                    self.assertFalse(runCube.exists(), "Disconnect kept the cube written for a run")

                self._deliverReceivedCube(widget, self._receivedCube(self._floatCubeValues(5)))
                widget._heldReceivedCube = self._receivedCube(self._floatCubeValues(5))
                runCube.write_bytes(b"test fixture")
                slicer.mrmlScene.Clear()
                self.assertIsNone(widget._heldReceivedCube, "Scene close kept a held cube")
                self.assertFalse(runCube.exists(), "Scene close kept the cube written for a run")
            finally:
                widget.initializeParameterNode()
                widget.logic.setRunEnvironment(repositoryRoot=None)

    def test_readerStopsOnCleanup(self) -> None:
        """Reload calls cleanup() on the old widget: its HS Cube reader must not outlive it."""
        _, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        names = ("liveViewPort", "stereoPort", "hsCubePort")
        previous = {name: getattr(widget._parameterNode, name) for name in names}
        try:
            widget._parameterNode.liveViewPort = 0
            widget._parameterNode.stereoPort = 0
            widget._parameterNode.hsCubePort = self._freeBasePort()
            widget._refreshConnections()
            widget._onConnectClicked()
            reader = widget.logic.connections.cubeReader
            self.assertIsNotNone(reader)
            self.assertTrue(reader.running)
            slicer.util.reloadScriptedModule("SLIAFlow")
            self.assertFalse(reader.running, "The HS Cube reader outlived the module")
        finally:
            if widget.logic.connections.connected:
                widget._onConnectClicked()
            _, current = self._moduleRepresentationAndWidget()
            current.initializeParameterNode()
            for name, value in previous.items():
                setattr(current._parameterNode, name, value)
            current._refreshConnections()

    # ----------------------------------------------------------------------
    # SLIA-021: the UC2 blood-vessel map in Enhanced Vascularization
    #
    # As for UC1, every cube, build and PNG below is a placeholder fixture in a
    # temporary directory. No test reads input/ or runs the staged UC2 build;
    # scripts/development/check-uc2.py runs the real build on S-N-002-04.
    # ----------------------------------------------------------------------

    # Patch 0002's fixed band indices and the wavelengths they must be on the
    # cube, from docs/development/uc2_changes.md.
    UC2_BANDS = ((4, 480.0), (16, 540.0), (50, 710.0))
    UC2_RUN_TIMEOUT_SEC = 30
    UC2_EXECUTABLE_NAME = "uc2_bvmap.exe"
    UC2_MAP_NAME = "S-N-002-04-BVMap.png"
    UC2_DETAIL = (
        "real UC2 blood-vessel enhancement, recorded IUMA LCTF capture S-N-002-04, calibrated by "
        "IUMA (simulated acquisition)"
    )

    def _makeFixtureUc2Build(self, root: Path) -> dict:
        """A placeholder staged UC2 build: the binary and its runtime, never run."""
        buildRoot = root / "build" / "uc2"
        source = buildRoot / "source"
        source.mkdir(parents=True)
        (source / self.UC2_EXECUTABLE_NAME).write_bytes(b"test fixture, never run")
        (source / "msys-2.0.dll").write_bytes(b"test fixture, never loaded")
        return {
            "uc2BuildRoot": buildRoot,
            "uc2Executable": source / self.UC2_EXECUTABLE_NAME,
            "uc2Runtime": source / "msys-2.0.dll",
            "uc2RunDirectory": buildRoot / "run",
            "uc2Lock": buildRoot / ".uc2-runner.lock",
        }

    @staticmethod
    def _uc2PngBytes(rgbTopFirst) -> bytes:
        """An 8-bit RGB PNG, top row first, as stb_image_write lays one out.

        Written here with zlib alone, so the reader is checked against neither
        VTK's nor Qt's own writer.
        """
        import struct
        import zlib

        rgb = np.asarray(rgbTopFirst, dtype=np.uint8)
        lines, samples = rgb.shape[:2]

        def chunk(kind: bytes, body: bytes) -> bytes:
            return (struct.pack(">I", len(body)) + kind + body
                    + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))

        rows = b"".join(b"\0" + rgb[line].tobytes() for line in range(lines))
        return (b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", samples, lines, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(rows))
                + chunk(b"IEND", b""))

    def _uc2Fixture(self, root: Path) -> dict:
        fixture = self._makeFixtureRepository(root)
        fixture.update(self._makeFixtureUc2Build(root))
        return fixture

    def _startUc2Run(self, fixture, header=None, **runOptions):
        """Prepare a Uc2Run on the fixture cube (or `header`) with a fake process."""
        uc2Run = self._helperModule("SLIAFlowUc2Run")
        cube = self._helperModule("SLIAFlowCalibratedCube").loadCalibratedCube(
            header or fixture["calibratedHeader"])
        build = uc2Run.Uc2Build(fixture["uc2BuildRoot"])
        factory, processes = self._fakeProcessFactory()
        results = []
        run = uc2Run.Uc2Run(build, cube, results.append, processFactory=factory, **runOptions)
        return run, cube, build, processes, results

    def _uc2Process(self, session):
        """The fake UC2 process of the latest capture."""
        processes = [process for process in session["processes"]
                     if Path(process.program).name == self.UC2_EXECUTABLE_NAME]
        self.assertTrue(processes, "Capture did not start a UC2 process")
        return processes[-1]

    def _finishUc2(self, session, *, seed=0, exitCode=0, stdout=b"", writeMap=True):
        """Write the map the fake UC2 process stands for, then end that process."""
        run = session["widget"].logic.currentUc2Run
        self.assertIsNotNone(run, "Capture did not start a UC2 run")
        image = self._fixtureImage(lines=run.cube.lines, samples=run.cube.samples, seed=seed)
        if writeMap:
            run.build.outputPath(run.cube).write_bytes(self._uc2PngBytes(image))
        process = self._uc2Process(session)
        if stdout:
            process.emitOutput(stdout=stdout)
        process.emitFinished(exitCode)
        return image

    def test_uc2RunsTheStagedBuildOnTheCubeFolder(self) -> None:
        uc2Run = self._helperModule("SLIAFlowUc2Run")
        self.assertEqual(uc2Run.RUN_TIMEOUT_SEC, self.UC2_RUN_TIMEOUT_SEC)
        self.assertEqual(tuple(uc2Run.UC2_BANDS), self.UC2_BANDS)
        with self._fixtureDirectory() as root:
            fixture = self._uc2Fixture(root)
            fixture["uc2RunDirectory"].mkdir(parents=True)
            leftover = fixture["uc2RunDirectory"] / self.UC2_MAP_NAME
            leftover.write_bytes(b"left by an earlier run")
            cubeFiles = sorted(path.name for path in fixture["cubeFolder"].iterdir())

            run, cube, build, processes, results = self._startUc2Run(fixture)
            run.start()
            try:
                self.assertEqual(len(processes), 1)
                process = processes[0]
                self.assertTrue(process.started)
                self.assertEqual(Path(process.program), fixture["uc2Executable"])
                # The folder, not a file: patch 0001 finds the cube in it.
                self.assertEqual(process.arguments, [fixture["cubeFolder"].resolve().as_posix()])
                self.assertEqual(Path(process.workingDirectory), fixture["uc2RunDirectory"])
                for shell in ("cmd", "powershell", "pwsh", "bash", "/c"):
                    self.assertNotIn(shell, str(process.program).lower())
                self.assertTrue(fixture["uc2Lock"].is_file(), "The lock is not held during the run")
                self.assertFalse(leftover.exists(), "A previous run's map was not cleared")
                self.assertTrue(run.running)
            finally:
                run.cancel()
            self.assertFalse(fixture["uc2Lock"].exists())
            self.assertTrue(process.killed)
            self.assertEqual(results, [], "A cancelled run was reported")
            self.assertEqual(sorted(path.name for path in fixture["cubeFolder"].iterdir()),
                             cubeFiles, "UC2's run wrote into the cube's folder")

    def test_uc2PreRunChecksRefuseBeforeStarting(self) -> None:
        uc2Run = self._helperModule("SLIAFlowUc2Run")
        with self._fixtureDirectory() as root:
            fixture = self._uc2Fixture(root)

            def refused(expectedFragment, header=None, prepare=None):
                run, _cube, _build, processes, _results = self._startUc2Run(fixture, header)
                if prepare is not None:
                    prepare()
                with self.assertRaises(uc2Run.Uc2RunError) as raised:
                    run.start()
                self.assertIn(expectedFragment, str(raised.exception))
                self.assertEqual(processes, [], "A process was created for a refused run")
                return raised.exception

            with self.subTest(defect="missing executable"):
                fixture["uc2Executable"].rename(fixture["uc2Executable"].with_suffix(".off"))
                refused("build-uc2.ps1")
                fixture["uc2Executable"].with_suffix(".off").rename(fixture["uc2Executable"])
                self.assertFalse(fixture["uc2Lock"].exists(), "A refused run left the lock behind")

            with self.subTest(defect="missing runtime"):
                fixture["uc2Runtime"].rename(fixture["uc2Runtime"].with_suffix(".off"))
                refused("msys-2.0.dll")
                fixture["uc2Runtime"].with_suffix(".off").rename(fixture["uc2Runtime"])

            with self.subTest(defect="cube not on the LCTF grid"):
                # 440 nm first, as the HSI Human Brain Database grid: index 4 is
                # 460 nm, so UC2 would read the wrong bands.
                header, _values = self._writeFixtureCalibratedCube(
                    root / "input" / "off-grid", wavelengths=tuple(range(440, 440 + 5 * 109, 5)))
                refused("480", header=header)

            with self.subTest(defect="data file UC2 does not open"):
                header, _values = self._writeFixtureCalibratedCube(
                    root / "input" / "raw-suffix", dataSuffix=".raw")
                refused("LCTF_Calibrated_Cube_Single.dat", header=header)

            with self.subTest(defect="cube changed after Capture"):
                data = fixture["calibratedHeader"].with_suffix(".dat")
                original = data.read_bytes()
                try:
                    refused("bytes", prepare=lambda: data.write_bytes(original[:-4]))
                finally:
                    data.write_bytes(original)

            with self.subTest(defect="lock held"):
                fixture["uc2Lock"].write_text("12345\n", encoding="ascii")
                try:
                    refused(uc2Run.LOCK_FILE_NAME)
                    self.assertTrue(fixture["uc2Lock"].is_file(),
                                    "SLIAFlow deleted a lock it does not hold")
                finally:
                    fixture["uc2Lock"].unlink()

    def test_uc2MapIsReadTopRowFirstAndChecked(self) -> None:
        uc2Run = self._helperModule("SLIAFlowUc2Run")
        with self._fixtureDirectory() as root:
            image = self._fixtureImage(lines=3, samples=4, seed=5)
            path = root / self.UC2_MAP_NAME
            path.write_bytes(self._uc2PngBytes(image))
            np.testing.assert_array_equal(uc2Run.readBvMapPng(path, 3, 4), image,
                                          "The map is flipped, mirrored or channel-swapped")
            with self.subTest(defect="other size"):
                with self.assertRaises(uc2Run.Uc2RunError):
                    uc2Run.readBvMapPng(path, 4, 3)
            with self.subTest(defect="not a PNG"):
                other = root / "other.png"
                other.write_bytes(b"not a PNG")
                with self.assertRaises(uc2Run.Uc2RunError):
                    uc2Run.readBvMapPng(other, 3, 4)

    def test_uc2RunFailsOnExitCodeErrorLineOrMissingMap(self) -> None:
        """UC2 exits 0 after several failures, so its error lines are read too."""
        with self._fixtureDirectory() as root:
            fixture = self._uc2Fixture(root)
            for label, exitCode, stdout, writeMap, fragment in (
                ("error line, exit 0", 0, b"Error reading band 16 from 'x'\n", True,
                 "Error reading band"),
                ("exit code", 1, b"", True, "code 1"),
                ("no map", 0, b"Image successfully saved\n", False, "did not write"),
            ):
                with self.subTest(failure=label):
                    run, cube, build, processes, results = self._startUc2Run(fixture)
                    run.start()
                    if writeMap:
                        build.outputPath(cube).write_bytes(
                            self._uc2PngBytes(self._fixtureImage(lines=cube.lines,
                                                                 samples=cube.samples)))
                    processes[0].emitOutput(stdout=stdout)
                    processes[0].emitFinished(exitCode)
                    self.assertEqual(len(results), 1)
                    self.assertFalse(results[0].success)
                    self.assertIsNone(results[0].image)
                    self.assertIn(fragment, results[0].message)
                    self.assertFalse(fixture["uc2Lock"].exists())

            with self.subTest(outcome="success"):
                run, cube, build, processes, results = self._startUc2Run(fixture)
                run.start()
                image = self._fixtureImage(lines=cube.lines, samples=cube.samples, seed=2)
                build.outputPath(cube).write_bytes(self._uc2PngBytes(image))
                processes[0].emitFinished(0)
                self.assertTrue(results[0].success, results[0].message)
                np.testing.assert_array_equal(results[0].image, image)
                self.assertFalse(fixture["uc2Lock"].exists())

            with self.subTest(failure="stale map"):
                run, cube, build, processes, results = self._startUc2Run(fixture)
                run.start()
                path = build.outputPath(cube)
                path.write_bytes(self._uc2PngBytes(self._fixtureImage(lines=cube.lines,
                                                                      samples=cube.samples)))
                earlier = time.time() - 120.0
                os.utime(path, (earlier, earlier))
                processes[0].emitFinished(0)
                self.assertFalse(results[0].success)
                self.assertIn("earlier run", results[0].message)

    def test_captureShowsTheVascularMapAlongsideUc1(self) -> None:
        with self._captureSession(uc2=True) as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            # UC2 starts first, and UC1 still runs as before.
            self.assertEqual([Path(process.program).name for process in session["processes"]],
                             [self.UC2_EXECUTABLE_NAME, "stratum.opt.intermediate.exe"])
            self.assertIn(self.CALIBRATED_CUBE_NAME, widget.ui.vascularStatusLabel.text)
            captureId = widget._captureId

            image = self._finishUc2(session, seed=3)
            self.assertTrue(widget.captureInProgress, "The capture ended before UC1 finished")
            self.assertTrue(widget.liveViewFrozen)
            node = widget.logic.vascularMapNode()
            self.assertIsNotNone(node, "The UC2 map was not accepted")
            np.testing.assert_array_equal(np.array(slicer.util.arrayFromVolume(node))[0], image)
            self.assertEqual(self._ijkToRasDirections(node), self.UPRIGHT_LIVE_DIRECTIONS)
            self.assertEqual(node.GetName(), self.UC2_MAP_NAME)
            for attribute, expected in (
                ("SLIAFlow.DataOrigin", "simulated"),
                ("SLIAFlow.RecordedCase", self.CALIBRATED_CUBE_NAME),
                ("SLIAFlow.SimulationDetail", self.UC2_DETAIL),
                ("SLIAFlow.CaptureId", captureId),
            ):
                with self.subTest(attribute=attribute):
                    self.assertEqual(node.GetAttribute(attribute), expected)
            parameters = node.GetAttribute("SLIAFlow.Uc2Parameters")
            for fragment in ("480, 540, 710 nm", "high_in 0.15", "high_out 0.8", "gamma 1",
                             "bValue 3"):
                self.assertIn(fragment, parameters)
            status = widget.ui.vascularStatusLabel.text.lower()
            for fragment in (self.CALIBRATED_CUBE_NAME.lower(), "simulated acquisition", "high_in 0.15",
                             "not comparable between captures", self.NOT_VALIDATED_FRAGMENT):
                self.assertIn(fragment, status)

            self._finishCapture(session, seed=4)
            self.assertFalse(widget.captureInProgress)
            self.assertIsNotNone(widget.logic.outputNode("imageRGB.bmp"))
            self.assertEqual(widget.logic.vascularMapNode().GetID(), node.GetID(),
                             "UC1 replaced the UC2 map")

            with self.subTest(order="UC1 first"):
                self._showFrame(session, 31)
                widget._onCaptureClicked()
                self.assertIsNone(widget.logic.vascularMapNode(),
                                  "The previous capture's map stayed during the new one")
                self._finishCapture(session, seed=5)
                self.assertTrue(widget.captureInProgress, "The capture ended before UC2 finished")
                self.assertTrue(widget.liveViewFrozen)
                self._finishUc2(session, seed=6)
                self.assertFalse(widget.captureInProgress)
                self.assertFalse(widget.liveViewFrozen)
                self.assertEqual(widget.logic.vascularMapNode().GetAttribute("SLIAFlow.CaptureId"),
                                 widget._captureId)

    def test_uc2FailureOrRefusalLeavesUc1Alone(self) -> None:
        widget = self._moduleRepresentationAndWidget()[1]
        # The panel names what failed and where to read why, nothing else.
        for word in self.PANEL_TEXT_FORBIDDEN_WORDS:
            self.assertNotIn(word, widget.VASCULAR_FAILED_MESSAGE.lower())

        with self.subTest(case="UC2 fails"), self._captureSession(uc2=True) as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            self._finishUc2(session, stdout=b"Error reading band 16 from 'x'\n")
            self.assertIsNone(widget.logic.vascularMapNode())
            self.assertIn("Error reading band", widget.ui.vascularStatusLabel.text)
            if widget._presentationActive:
                self.assertEqual(widget.panelMessage(widget.VASCULAR_VIEW_NAME),
                                 widget.VASCULAR_FAILED_MESSAGE)
            self.assertTrue(widget.captureInProgress)
            self._finishCapture(session, seed=1)
            self.assertFalse(widget.captureInProgress)
            self.assertIsNotNone(widget.logic.outputNode("imageRGB.bmp"),
                                 "A UC2 failure failed UC1")
            self.assertIn("Done", widget.ui.statusLabel.text)

        with self.subTest(case="UC2 not built"), self._captureSession() as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            self.assertEqual(len(session["processes"]), 1, "A process was created for UC2")
            self.assertIn("build-uc2.ps1", widget.ui.vascularStatusLabel.text)
            self._finishCapture(session, seed=1)
            self.assertFalse(widget.captureInProgress)
            self.assertIsNotNone(widget.logic.outputNode("imageRGB.bmp"))

        with self.subTest(case="UC1 fails"), self._captureSession(uc2=True) as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            self._finishCapture(session, exitCode=1)
            self.assertIn("Failed", widget.ui.statusLabel.text)
            self.assertTrue(widget.captureInProgress, "A UC1 failure ended UC2's run")
            image = self._finishUc2(session, seed=2)
            self.assertFalse(widget.captureInProgress)
            np.testing.assert_array_equal(
                np.array(slicer.util.arrayFromVolume(widget.logic.vascularMapNode()))[0], image)

    def test_cancellingTheCaptureKillsUc2AndReleasesItsLock(self) -> None:
        with self._captureSession(uc2=True) as session:
            widget = session["widget"]
            self._startFakeCamera(session)
            self._showFrame(session, 30)
            widget._onCaptureClicked()
            process = self._uc2Process(session)
            self.assertTrue(session["uc2Lock"].is_file())
            widget._cancelCapture()
            self.assertTrue(process.killed)
            self.assertFalse(session["uc2Lock"].exists(), "The UC2 lock outlived the cancel")
            self.assertIsNone(widget.logic.currentUc2Run)
            self.assertFalse(widget.captureInProgress)
            self.assertFalse(widget.liveViewFrozen)
            self.assertNotIn("Computing", widget.ui.vascularStatusLabel.text)

    def test_vascularMapReachesItsPanelAndNowhereElse(self) -> None:
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            self.skipTest("Requires the maintained headful Slicer test target")
        layoutNode = layoutManager.layoutLogic().GetLayoutNode()
        previousLayout = int(layoutNode.GetViewArrangement())
        with self._captureSession(uc2=True) as session:
            widget = session["widget"]
            try:
                self.assertTrue(widget._activatePresentation())
                vascularWidget = layoutManager.sliceWidget(widget.VASCULAR_VIEW_NAME)
                composite = vascularWidget.sliceLogic().GetSliceCompositeNode()
                self.assertIsNone(composite.GetBackgroundVolumeID())

                self._startFakeCamera(session)
                self._showFrame(session, 30)
                widget._onCaptureClicked()
                self._finishUc2(session, seed=7)
                self._finishCapture(session, seed=8)

                node = widget.logic.vascularMapNode()
                self.assertEqual(composite.GetBackgroundVolumeID(), node.GetID())
                self.assertIsNone(composite.GetForegroundVolumeID())
                self.assertIsNone(composite.GetLabelVolumeID())
                self.assertEqual(widget.panelMessage(widget.VASCULAR_VIEW_NAME), "",
                                 "The waiting text stayed over the map")
                self.assertEqual(widget.panelCaption(widget.VASCULAR_VIEW_NAME),
                                 "Enhanced vascularization for recorded cube S-N-002-04")
                for viewName in widget.VIEW_NAMES:
                    if viewName == widget.VASCULAR_VIEW_NAME:
                        continue
                    otherComposite = (
                        layoutManager.sliceWidget(viewName).sliceLogic().GetSliceCompositeNode()
                    )
                    self.assertNotIn(node.GetID(), (otherComposite.GetBackgroundVolumeID(),
                                                    otherComposite.GetForegroundVolumeID()),
                                     f"The map reached {viewName}")

                # A new capture takes the map down until its own arrives.
                self._showFrame(session, 31)
                widget._onCaptureClicked()
                self.assertIsNone(composite.GetBackgroundVolumeID())
                self.assertIn("waiting", widget.panelMessage(widget.VASCULAR_VIEW_NAME).lower())
            finally:
                widget._forgetVascularMap()
                widget._deactivatePresentation(restore=True)
                if int(layoutNode.GetViewArrangement()) != previousLayout:
                    layoutManager.setLayout(previousLayout)

    # ------------------------------------------------------------------
    # SLIA-048: UC2 as a separate process, its map received and shown
    # ------------------------------------------------------------------

    UC2_CAPTURE_A = "a" * 32
    UC2_CAPTURE_B = "b" * 32
    UC2_RUN_1 = "1" * 32
    UC2_RUN_2 = "2" * 32
    UC2_RUN_3 = "3" * 32
    SEPARATE_PROCESSES = "Separate processes"
    INSIDE_SLICER = "Inside Slicer"
    CONTRACT = {"SLIAFlow.ContractVersion": "1.0"}

    def _resultsModule(self):
        return self._helperModule("SLIAFlowResults")

    @contextlib.contextmanager
    def _separatedSettings(self, widget, **values):
        """Separate processes, with these settings, for one test; everything put back after.

        The app's LiveView and Stereo ports, and UC1's (SLIA-049), are left out
        unless given.
        """
        widget.initializeParameterNode()
        parameters = widget._parameterNode
        values.setdefault("processingMode", self.SEPARATE_PROCESSES)
        values.setdefault("liveViewPort", 0)
        values.setdefault("stereoPort", 0)
        values.setdefault("uc1Port", 0)
        names = ("igtlHost", "liveViewPort", "stereoPort", "hsCubePort", "expectedBands",
                 "processingMode", "uc1Port", "uc2Port")
        previous = {name: getattr(parameters, name) for name in names}
        connections = widget.logic.connections
        timings = {name: getattr(connections, name) for name in ("notRunningGraceSec",)}
        try:
            for name, value in values.items():
                if name in timings:
                    setattr(connections, name, value)
                else:
                    setattr(parameters, name, value)
            widget._refreshConnections()
            yield parameters
        finally:
            if connections.connected:
                widget._onConnectClicked()
            widget._forgetReceivedCube()
            for name, value in timings.items():
                setattr(connections, name, value)
            widget.initializeParameterNode()
            for name, value in previous.items():
                setattr(widget._parameterNode, name, value)
            widget._refreshConnections()

    class _LocalServer:
        """One client at a time on 127.0.0.1: greets each, keeps what it sends, can drop it.

        While `refuseClients` is set, a client is closed as soon as it connects,
        as a process that is not running would refuse it.
        """

        def __init__(self, greeting: bytes = b"") -> None:
            import socket

            self.greeting = greeting
            self.refuseClients = False
            self.received = bytearray()
            self.accepted = 0
            self._client = None
            self._lock = threading.Lock()
            self._stop = threading.Event()
            self._listener = socket.socket()
            self._listener.bind(("127.0.0.1", 0))
            self._listener.listen(1)
            self._listener.settimeout(0.2)
            self.port = self._listener.getsockname()[1]
            self._thread = threading.Thread(target=self._serve, daemon=True)
            self._thread.start()

        def _serve(self) -> None:
            import socket

            while not self._stop.is_set():
                try:
                    client, _address = self._listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    return
                if self.refuseClients:
                    client.close()
                    continue
                client.settimeout(0.2)
                with self._lock:
                    self._client = client
                    self.accepted += 1
                try:
                    client.sendall(self.greeting)
                    while not self._stop.is_set() and self._client is client:
                        try:
                            data = client.recv(65536)
                        except socket.timeout:
                            continue
                        if not data:
                            break
                        with self._lock:
                            self.received += data
                except OSError:
                    pass
                with self._lock:
                    if self._client is client:
                        self._client = None
                client.close()

        def send(self, data: bytes) -> None:
            self._client.sendall(data)

        def dropClient(self) -> None:
            import socket

            with self._lock:
                client, self._client = self._client, None
            if client is not None:
                try:
                    client.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        def close(self) -> None:
            self._stop.set()
            self.dropClient()
            self._listener.close()
            self._thread.join(5.0)

    @contextlib.contextmanager
    def _localServer(self, greeting: bytes = b""):
        server = self._LocalServer(greeting)
        try:
            yield server
        finally:
            server.close()

    def _uc2Status(self, state, *, captureId=None, workId=None, runId=None, reason=None,
                   runSeconds=None):
        metadata = dict(self.CONTRACT, **{"SLIAFlow.State": state})
        for key, value in (("CaptureId", captureId), ("WorkId", workId), ("RunId", runId),
                           ("Reason", reason), ("RunSeconds", runSeconds)):
            if value is not None:
                metadata[f"SLIAFlow.{key}"] = value
        return self._resultsModule().WorkerStatus("UC2Status", reason or state, metadata)

    @staticmethod
    def _uc2Pixels(seed, *, lines=3, samples=4):
        return np.random.default_rng(seed).integers(0, 256, (lines, samples, 3), dtype=np.uint8)

    def _uc2Outcome(self, captureId, pixels, *, runId, workId=None, origin="received",
                    detail=None, calibration=None):
        """`origin` and `detail` are the map's; by default those of a received cube."""
        module = self._resultsModule()
        workId = workId or captureId
        status = self._uc2Status("finished", captureId=captureId, workId=workId, runId=runId,
                                 runSeconds="0.5")
        metadata = dict(self.CONTRACT, **{
            "SLIAFlow.CaptureId": captureId, "SLIAFlow.WorkId": workId, "SLIAFlow.RunId": runId,
            "SLIAFlow.DataOrigin": origin, "SLIAFlow.OutputFile": "received-from-app-BVMap.png",
            "SLIAFlow.OutputIndex": "1", "SLIAFlow.OutputCount": "1"})
        if detail is not None:
            metadata["SLIAFlow.SimulationDetail"] = detail
        if calibration is not None:
            metadata["SLIAFlow.CalibrationDetail"] = calibration
        return module.WorkerOutcome(status, (module.ResultImage("UC2Result", metadata, pixels),))

    def _uc2Failure(self, captureId, reason, *, runId=None):
        status = self._uc2Status("failed", captureId=captureId, workId=captureId, runId=runId,
                                 reason=reason, runSeconds="0.1" if runId else None)
        return self._resultsModule().WorkerOutcome(status)

    def _deliverUc2Events(self, widget, *events):
        """Hand UC2's events to the widget the way the Connections timer does."""
        widget.logic.connections._workerEvents["UC2"] += list(events)
        widget._refreshConnections()

    def _packedResultImage(self, pixels, metadata, *, deviceName="UC2Result", headerVersion=2,
                           components=3, scalarCode=3, pixelBytes=None) -> bytes:
        """A result image as the contract's section 6 has it, packed from the OpenIGTLink layout."""
        import struct

        pixels = np.asarray(pixels)
        lines, samples = pixels.shape[:2]
        if pixelBytes is None:
            pixelBytes = pixels.tobytes()
        content = struct.pack(
            "> H B B B B 3H 12f 3H 3H", 1, components, scalarCode, 2, 2,
            samples, lines, 1, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0,
            0, 0, 0, samples, lines, 1) + pixelBytes
        if headerVersion >= 2:
            entries = b"".join(struct.pack("> H H I", len(key.encode()), 3, len(value.encode()))
                               for key, value in metadata.items())
            metadataHeader = struct.pack("> H", len(metadata)) + entries
            metadataBody = b"".join(key.encode() + value.encode()
                                    for key, value in metadata.items())
            body = (struct.pack("> H H I I", 12, len(metadataHeader), len(metadataBody), 0)
                    + content + metadataHeader + metadataBody)
        else:
            body = content
        header = struct.pack("> H 12s 20s I I Q Q", headerVersion, b"IMAGE", deviceName.encode(),
                             0, 0, len(body), self._bitwiseCrc64(body))
        return header + body

    def _assertUc2MapShown(self, widget, captureId, runId, pixels):
        node = widget.logic.vascularMapNode()
        self.assertIsNotNone(node, f"No map; status: {widget.ui.vascularStatusLabel.text}")
        self.assertEqual(node.GetAttribute("SLIAFlow.CaptureId"), captureId)
        self.assertEqual(node.GetAttribute("SLIAFlow.RunId"), runId)
        self.assertEqual(node.GetAttribute("SLIAFlow.RecordedCase"), "received-from-app")
        np.testing.assert_array_equal(slicer.util.arrayFromVolume(node)[0], pixels)
        self.assertIs(widget._vascularMapNode(), node)

    def test_inSlicerProcessingHasNoUc2Row(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        widget.initializeParameterNode()
        with self._separatedSettings(widget, processingMode=self.INSIDE_SLICER, hsCubePort=18946,
                                     liveViewPort=18944, stereoPort=18945) as parameters:
            self.assertEqual([row["channel"] for row in self._connectionRows(widget)],
                             ["LiveView", "Stereo", "HS Cube"])
            self.assertIsNone(widget.logic.connections.uc2Row())
            self.assertFalse(widget.ui.captureAvailabilityLabel.visible)
            self.assertEqual(widget.ui.processingModeSelector.currentText, self.INSIDE_SLICER)
            self.assertEqual(parameters.uc2Port, 18956)
            # Only the app's ports have a listed connector, either way of running.
            parameters.processingMode = self.SEPARATE_PROCESSES
            widget._refreshConnections()
            rows = self._connectionRows(widget)
            self.assertEqual([row["channel"] for row in rows],
                             ["LiveView", "Stereo", "HS Cube", "UC2"])
            self.assertEqual(rows[-1]["port"], "18956")
            self.assertEqual(rows[-1]["state"], "Not connected")
            names = [node.GetName() for node in widget.logic.connections.connectorNodes()]
            self.assertEqual(len(names), 3, names)
            self.assertFalse(any("UC2" in name for name in names), names)
            parameters.processingMode = self.INSIDE_SLICER
            widget._refreshConnections()
            self.assertEqual([row["channel"] for row in self._connectionRows(widget)],
                             ["LiveView", "Stereo", "HS Cube"])
            self.assertIn("Press Capture", widget.ui.vascularStatusLabel.text)

    def test_uc2MapIsShownOnlyWithItsOwnCube(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        mapA, mapB, lateA = self._uc2Pixels(1), self._uc2Pixels(2), self._uc2Pixels(3)
        own = {"origin": "simulated", "detail": "placeholder source"}
        with self._separatedSettings(widget):
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), simulated=True, detail=own["detail"],
                captureId=self.UC2_CAPTURE_A))
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_A, mapA,
                                                            runId=self.UC2_RUN_1, **own))
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, mapA)
            self.assertIn("Not validated", widget.ui.vascularStatusLabel.text)

            # A new cube takes the map down until its own arrives.
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5, shift=1.0), simulated=True, detail=own["detail"],
                captureId=self.UC2_CAPTURE_B))
            self.assertIsNone(widget.logic.vascularMapNode())
            # A late map of the first cube is not shown with the second.
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_A, lateA,
                                                            runId=self.UC2_RUN_2, **own))
            self.assertIsNone(widget.logic.vascularMapNode())
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_B, mapB,
                                                            runId=self.UC2_RUN_3, **own))
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_B, self.UC2_RUN_3, mapB)
            # The same outcome again, as after a reconnection, changes nothing.
            node = widget.logic.vascularMapNode()
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_B, mapB,
                                                            runId=self.UC2_RUN_3, **own))
            self.assertIs(widget.logic.vascularMapNode(), node)

    def test_uc2MapBeforeItsCubeWaitsForIt(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        early = self._uc2Pixels(4)
        own = {"origin": "simulated", "detail": "placeholder source"}
        with self._separatedSettings(widget):
            self._deliverUc2Events(widget, self._uc2Status("running", captureId=self.UC2_CAPTURE_A,
                                                           workId=self.UC2_CAPTURE_A,
                                                           runId=self.UC2_RUN_1),
                                   self._uc2Outcome(self.UC2_CAPTURE_A, early,
                                                    runId=self.UC2_RUN_1, **own))
            self.assertIsNone(widget.logic.vascularMapNode())
            self.assertNotIn("Computing", widget.ui.vascularStatusLabel.text)
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), simulated=True, detail=own["detail"],
                captureId=self.UC2_CAPTURE_A))
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, early)
            node = widget.logic.vascularMapNode()
            self.assertEqual(node.GetAttribute("SLIAFlow.DataOrigin"), "simulated")
            self.assertIn("real UC2 blood-vessel enhancement",
                          node.GetAttribute("SLIAFlow.SimulationDetail"))
            self.assertEqual(node.GetAttribute("SLIAFlow.WorkId"), self.UC2_CAPTURE_A)

    def test_uc2FailureReasonIsOnThePanel(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        reason = ("The cube received from the app is raw uint16 counts, and UC2 needs a "
                  "calibrated float32 cube.")
        with self._separatedSettings(widget):
            self._deliverReceivedCube(widget, self._receivedCube(
                self._rawCubeValues(5), captureId=self.UC2_CAPTURE_A))
            self._deliverUc2Events(widget, self._uc2Status(
                "running", captureId=self.UC2_CAPTURE_A, workId=self.UC2_CAPTURE_A,
                runId=self.UC2_RUN_1))
            self.assertIn("Computing", widget.ui.vascularStatusLabel.text)
            self._deliverUc2Events(widget, self._uc2Failure(self.UC2_CAPTURE_A, reason))
            self.assertIsNone(widget.logic.vascularMapNode())
            status = widget.ui.vascularStatusLabel.text
            self.assertIn("failed", status)
            self.assertIn(reason, status)
            # The next cube, and its map, clear the failure.
            pixels = self._uc2Pixels(5)
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), captureId=self.UC2_CAPTURE_B))
            self.assertNotIn(reason, widget.ui.vascularStatusLabel.text)
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_B, pixels,
                                                            runId=self.UC2_RUN_2))
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_B, self.UC2_RUN_2, pixels)

    def test_uc2FailureMarksTheMapPrevious(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        pixels = self._uc2Pixels(6)
        reason = "UC2 ran longer than 60 s and was stopped."
        with self._separatedSettings(widget):
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A))
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_A, pixels,
                                                            runId=self.UC2_RUN_1))
            self._deliverUc2Events(widget, self._uc2Failure(self.UC2_CAPTURE_A, reason,
                                                            runId=self.UC2_RUN_2))
            # The map stays, said to be from an earlier run, with the reason.
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, pixels)
            status = widget.ui.vascularStatusLabel.text
            self.assertIn("Previous map", status)
            self.assertIn(reason, status)
            if slicer.app.layoutManager() is not None and widget._activatePresentation():
                try:
                    widget._showVascularMap()
                    self.assertTrue(widget.panelCaption(widget.VASCULAR_VIEW_NAME).startswith(
                        widget.VASCULAR_PREVIOUS_CAPTION))
                finally:
                    widget._deactivatePresentation(restore=True)
            # A later success on the same capture is current again.
            newer = self._uc2Pixels(7)
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_A, newer,
                                                            runId=self.UC2_RUN_3))
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_3, newer)
            self.assertNotIn("Previous map", widget.ui.vascularStatusLabel.text)

    def test_uc2InvalidReplacementKeepsTheValidMap(self) -> None:
        """A rerun's map that cannot be shown leaves the valid one, and says why, until replaced."""
        from unittest import mock

        _, widget = self._moduleRepresentationAndWidget()
        pixels, newer = self._uc2Pixels(8), self._uc2Pixels(10)
        wrongSize = self._uc2Pixels(9, lines=4, samples=3)
        with self._separatedSettings(widget):
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A))
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_A, pixels,
                                                            runId=self.UC2_RUN_1))
            node = widget.logic.vascularMapNode()
            # A rerun of the same capture whose map is not the cube's size.
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_A, wrongSize,
                                                            runId=self.UC2_RUN_2))
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, pixels)
            self.assertIs(widget.logic.vascularMapNode(), node)
            status = widget.ui.vascularStatusLabel.text
            self.assertIn("Previous map", status)
            self.assertIn("does not fit", status)
            # What UC2 does next does not take the reason away.
            self._deliverUc2Events(widget, self._uc2Status("waiting"))
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, pixels)
            self.assertIn("does not fit", widget.ui.vascularStatusLabel.text)
            # A map that fits but cannot be put in the scene leaves the valid one too.
            with mock.patch.object(widget.logic, "acceptReceivedVascularMap",
                                   side_effect=RuntimeError("no room in the scene")):
                self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_A, newer,
                                                                runId=self.UC2_RUN_3))
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, pixels)
            self.assertIn("no room in the scene", widget.ui.vascularStatusLabel.text)
            # A valid replacement is shown, and the reason goes.
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_A, newer,
                                                            runId="4" * 32))
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, "4" * 32, newer)
            status = widget.ui.vascularStatusLabel.text
            self.assertNotIn("Previous map", status)
            self.assertNotIn("no room in the scene", status)

    def test_calibrationDetailIsReadFromTheBands(self) -> None:
        """SLIA-051: the distributor's calibration detail and the stand-in's capture name."""
        module = self._receivedCubeModule()
        assembler = module.CubeAssembler()
        values = self._floatCubeValues(2)
        cube = None
        for offset in range(2):
            band = self._band(values[offset], offset, bands=2)
            band.metadata.update({"SLIAFlow.CalibrationDetail": "calibrated here",
                                  "SLIAFlow.RecordedCapture": "S-N-900-01"})
            cube = assembler.accept(band, 0.0)
        self.assertEqual(cube.calibrationDetail, "calibrated here")
        self.assertEqual(cube.recordedCapture, "S-N-900-01")

    def test_calibrationDetailIsShownAndCheckedOnTheMap(self) -> None:
        """SLIA-051 criterion 4: Slicer shows it, and refuses a map without the cube's own."""
        _, widget = self._moduleRepresentationAndWidget()
        pixels, calibration = self._uc2Pixels(15), "calibrated by the distributor, provisional"
        for simulated, detail in ((False, None), (True, "placeholder source")):
            origin = "simulated" if simulated else "received"
            with self.subTest(origin=origin), self._separatedSettings(widget):
                cube = self._deliverReceivedCube(widget, self._receivedCube(
                    self._floatCubeValues(5), simulated=simulated, detail=detail,
                    captureId=self.UC2_CAPTURE_A, calibration=calibration))
                self.assertIn(calibration, cube.GetAttribute("SLIAFlow.SimulationDetail"))
                # The last one says the cube's words, all in its simulation detail.
                joined = "; ".join(text for text in (detail, calibration) if text)
                for number, (otherDetail, other) in enumerate((
                        (detail, None), (detail, "another calibration"), (joined, None)), start=4):
                    self._deliverUc2Events(widget, self._uc2Outcome(
                        self.UC2_CAPTURE_A, pixels, runId=str(number) * 32, origin=origin,
                        detail=otherDetail, calibration=other))
                    self.assertIsNone(widget.logic.vascularMapNode())
                    self.assertIn("provenance", widget.ui.vascularStatusLabel.text)
                self._deliverUc2Events(widget, self._uc2Outcome(
                    self.UC2_CAPTURE_A, pixels, runId=self.UC2_RUN_1, origin=origin,
                    detail=detail, calibration=calibration))
                self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, pixels)
                self.assertIn(calibration, widget.logic.vascularMapNode().GetAttribute(
                    "SLIAFlow.SimulationDetail"))

    def test_uc1ImagesDeclareOneCalibration(self) -> None:
        """SLIA-051 criterion 4: five images of which one says another calibration are refused."""
        module = self._resultsModule()
        images = self._uc1Outcome(self.UC2_CAPTURE_A, self._uc1Images(3),
                                  runId=self.UC2_RUN_1).images
        for image in images:
            image.metadata["SLIAFlow.CalibrationDetail"] = "calibrated here"
        self.assertIsNone(module.uc1BundleRefusal(images))
        images[4].metadata["SLIAFlow.CalibrationDetail"] = "another calibration"
        self.assertIn("one provenance", module.uc1BundleRefusal(images))

    def test_uc1CalibrationInTheSimulationDetailIsNotTheSame(self) -> None:
        """SLIA-051: one image's calibration moved into its simulation detail is refused."""
        module = self._resultsModule()
        images = self._uc1Outcome(
            self.UC2_CAPTURE_A, self._uc1Images(3), runId=self.UC2_RUN_1,
            provenance=[("simulated", "placeholder source")] * 5).images
        for image in images:
            image.metadata["SLIAFlow.CalibrationDetail"] = "calibrated here"
        self.assertIsNone(module.uc1BundleRefusal(images))
        del images[2].metadata["SLIAFlow.CalibrationDetail"]
        images[2].metadata["SLIAFlow.SimulationDetail"] = "placeholder source; calibrated here"
        refusal = module.uc1BundleRefusal(images)
        self.assertIsNotNone(refusal)
        self.assertIn("one provenance", refusal)
        self.assertIn("(placeholder source), calibration calibrated here", refusal)
        self.assertIn("(placeholder source; calibrated here)", refusal)

    def test_uc2MapWithoutTheCubesProvenanceChangesNothing(self) -> None:
        """The map must declare the origin and simulation detail of the cube on HS Cube."""
        _, widget = self._moduleRepresentationAndWidget()
        pixels, newer = self._uc2Pixels(13), self._uc2Pixels(14)
        source = "placeholder source"
        cases = (
            ("simulated", source, (("received", None), ("received", source),
                                   ("simulated", "another source"), ("simulated", None))),
            ("received", None, (("simulated", source), ("simulated", None),
                                ("received", source))),
        )
        for origin, detail, others in cases:
            with self.subTest(cube=(origin, detail)), self._separatedSettings(widget):
                self._deliverReceivedCube(widget, self._receivedCube(
                    self._floatCubeValues(5), simulated=origin == "simulated", detail=detail,
                    captureId=self.UC2_CAPTURE_A))
                # The first map of a cube is refused as a replacement is.
                self._deliverUc2Events(widget, self._uc2Outcome(
                    self.UC2_CAPTURE_A, newer, runId="9" * 32, origin=others[0][0],
                    detail=others[0][1]))
                self.assertIsNone(widget.logic.vascularMapNode())
                self.assertIn("provenance", widget.ui.vascularStatusLabel.text)
                self._deliverUc2Events(widget, self._uc2Outcome(
                    self.UC2_CAPTURE_A, pixels, runId=self.UC2_RUN_1, origin=origin,
                    detail=detail))
                self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, pixels)
                node = widget.logic.vascularMapNode()
                self.assertEqual(node.GetAttribute("SLIAFlow.DataOrigin"), origin)
                for number, (otherOrigin, otherDetail) in enumerate(others, start=4):
                    with self.subTest(declared=(otherOrigin, otherDetail)):
                        self._deliverUc2Events(widget, self._uc2Outcome(
                            self.UC2_CAPTURE_A, newer, runId=str(number) * 32,
                            origin=otherOrigin, detail=otherDetail))
                        self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1,
                                                pixels)
                        self.assertIs(widget.logic.vascularMapNode(), node)
                        status = widget.ui.vascularStatusLabel.text
                        self.assertIn("Previous map", status)
                        self.assertIn("provenance", status)
                # The cube's own provenance again is accepted.
                self._deliverUc2Events(widget, self._uc2Outcome(
                    self.UC2_CAPTURE_A, newer, runId=self.UC2_RUN_2, origin=origin,
                    detail=detail))
                self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_2, newer)
                self.assertNotIn("Previous map", widget.ui.vascularStatusLabel.text)

    def test_uc2FailedInstallInOnePollKeepsTheInstalledMap(self) -> None:
        """Two maps in one poll, the newest not installable: the map in the scene stays.

        The one between them was never installed, so it is not what is shown instead.
        """
        from unittest import mock

        _, widget = self._moduleRepresentationAndWidget()
        pixels, between, newest = self._uc2Pixels(8), self._uc2Pixels(10), self._uc2Pixels(12)
        with self._separatedSettings(widget):
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A))
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_A, pixels,
                                                            runId=self.UC2_RUN_1))
            node = widget.logic.vascularMapNode()
            with mock.patch.object(widget.logic, "acceptReceivedVascularMap",
                                   side_effect=RuntimeError("no room in the scene")) as accept:
                self._deliverUc2Events(
                    widget,
                    self._uc2Outcome(self.UC2_CAPTURE_A, between, runId=self.UC2_RUN_2),
                    self._uc2Outcome(self.UC2_CAPTURE_A, newest, runId=self.UC2_RUN_3))
            self.assertEqual(accept.call_count, 1)
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, pixels)
            self.assertIs(widget.logic.vascularMapNode(), node)
            status = widget.ui.vascularStatusLabel.text
            self.assertIn("Previous map", status)
            self.assertIn("no room in the scene", status)
            # A later valid map is shown.
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_A, newest,
                                                            runId="4" * 32))
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, "4" * 32, newest)

    def test_uc2LinkLostIsShownAndRecovers(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        greeting = self._packedString("UC2 is waiting for a cube.", deviceName="UC2Status",
                                      metadata=dict(self.CONTRACT, **{"SLIAFlow.State": "waiting"}))
        with self._localServer(greeting) as server, self._separatedSettings(
                widget, hsCubePort=0, uc2Port=server.port, notRunningGraceSec=0.5):
            widget._onConnectClicked()

            def uc2State():
                row = self._rowFor(widget, "UC2")
                return row["state"] if row else None

            self.assertTrue(self._waitInTheEventLoop(lambda: uc2State() == "Connected",
                                                     self.CONNECTION_TIMEOUT_SEC, 100),
                            f"UC2 did not connect: {self._connectionRows(widget)}")
            self.assertIn("UC2 is waiting for a cube.", self._rowFor(widget, "UC2")["lastMessage"])
            self.assertNotIn("UC2 is not connected", widget.ui.vascularStatusLabel.text)
            self.assertNotIn("lost", widget.ui.vascularStatusLabel.text)

            # The process stops: the row and the Status panel say so.
            server.refuseClients = True
            server.dropClient()
            self.assertTrue(self._waitInTheEventLoop(
                lambda: "lost" in widget.ui.vascularStatusLabel.text,
                self.CONNECTION_TIMEOUT_SEC, 100),
                f"The loss was not shown: {widget.ui.vascularStatusLabel.text!r}")
            self.assertTrue(self._waitInTheEventLoop(
                lambda: uc2State() == "UC2 not running", self.CONNECTION_TIMEOUT_SEC, 100),
                f"The row does not say UC2 is not running: {self._connectionRows(widget)}")
            self.assertIn("Nothing answers on", widget.ui.vascularStatusLabel.text)

            # It is back: the reader connects again by itself.
            server.refuseClients = False
            self.assertTrue(self._waitInTheEventLoop(
                lambda: uc2State() == "Connected" and server.accepted >= 2,
                self.CONNECTION_TIMEOUT_SEC, 100),
                f"UC2 did not reconnect: {self._connectionRows(widget)}")
            self.assertTrue(self._waitInTheEventLoop(
                lambda: "lost" not in widget.ui.vascularStatusLabel.text, 2.0, 100),
                widget.ui.vascularStatusLabel.text)

    def _distributorGreeting(self) -> bytes:
        return self._packedString("Connected to the app; waiting for a cube.",
                                  deviceName="DistributorStatus",
                                  metadata=dict(self.CONTRACT, **{"SLIAFlow.State": "waiting"}))

    def _sentStrings(self, data: bytes) -> list:
        """The STRING messages in what Slicer sent, read as the reader reads them."""
        module = self._receivedCubeModule()
        messages, offset = [], 0
        while offset + 58 <= len(data):
            header = module.parseHeader(data[offset:offset + 58])
            body = data[offset + 58:offset + 58 + header.bodySize]
            messages.append(module.parseStringMessage(header, body))
            offset += 58 + header.bodySize
        return messages

    def test_separatedCaptureSendsOneRequest(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        with self._localServer(self._distributorGreeting()) as server, self._separatedSettings(
                widget, hsCubePort=server.port, uc2Port=0):
            widget._onConnectClicked()
            self.assertTrue(self._waitInTheEventLoop(
                lambda: widget.logic.connections.distributorConnected,
                self.CONNECTION_TIMEOUT_SEC, 100), "The distributor's status did not arrive")
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A))
            self.assertTrue(widget.ui.captureButton.enabled,
                            widget.ui.captureAvailabilityLabel.text)
            captures = widget.logic.capturesDirectory
            before = set(captures.glob("*")) if captures.exists() else set()

            widget._onCaptureClicked()
            self.assertTrue(self._waitInTheEventLoop(lambda: len(server.received) > 58, 5.0, 50))
            # A second press while unanswered sends nothing.
            widget._onCaptureClicked()
            time.sleep(0.2)
            (request,) = self._sentStrings(bytes(server.received))
            self.assertEqual(request.deviceName, "CaptureRequest")
            self.assertEqual(request.metadata["SLIAFlow.CaptureId"], self.UC2_CAPTURE_A)
            self.assertEqual(request.metadata["SLIAFlow.ContractVersion"], "1.1")
            requestId = request.metadata["SLIAFlow.RequestId"]
            self.assertTrue(self._receivedCubeModule().isContractId(requestId), requestId)
            # Nothing is frozen, saved or run in Slicer.
            self.assertFalse(widget.captureInProgress)
            self.assertFalse(widget.liveViewFrozen)
            self.assertFalse(widget.ui.captureButton.enabled)
            self.assertEqual(widget.ui.captureAvailabilityLabel.text,
                             widget.CAPTURE_REQUEST_PENDING)

            text = f"Capture {self.UC2_CAPTURE_A} is offered again to UC1 and UC2."
            server.send(self._packedString(text, deviceName="CaptureReply", metadata=dict(
                self.CONTRACT, **{"SLIAFlow.State": "accepted",
                                  "SLIAFlow.CaptureId": self.UC2_CAPTURE_A,
                                  "SLIAFlow.RequestId": requestId})))
            self.assertTrue(self._waitInTheEventLoop(
                lambda: "accepted" in widget.ui.statusLabel.text, 5.0, 100),
                widget.ui.statusLabel.text)
            self.assertIn(text, widget.ui.statusLabel.text)
            self.assertTrue(widget.ui.captureButton.enabled)
            self.assertEqual(len(self._sentStrings(bytes(server.received))), 1)
            after = set(captures.glob("*")) if captures.exists() else set()
            self.assertEqual(after, before, "Capture saved a file")

    def test_separatedCaptureIsDisabledWithTheReason(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        label = widget.ui.captureAvailabilityLabel
        with self._localServer(self._distributorGreeting()) as server, self._separatedSettings(
                widget, hsCubePort=server.port, uc2Port=0):
            self.assertFalse(widget.ui.captureButton.enabled)
            self.assertEqual(label.text, widget.CAPTURE_NEEDS_DISTRIBUTOR)
            self.assertFalse(widget.ui.cubeSourceSelector.enabled)
            widget._onConnectClicked()
            self.assertTrue(self._waitInTheEventLoop(
                lambda: label.text == widget.CAPTURE_NEEDS_DISTRIBUTED_CUBE,
                self.CONNECTION_TIMEOUT_SEC, 100), label.text)
            self.assertFalse(widget.ui.captureButton.enabled)
            # A cube that did not come through the distributor cannot be asked for again.
            self._deliverReceivedCube(widget, self._receivedCube(self._floatCubeValues(5)))
            self.assertEqual(label.text, widget.CAPTURE_NEEDS_DISTRIBUTED_CUBE)
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5, shift=1.0), captureId=self.UC2_CAPTURE_A))
            self.assertTrue(widget.ui.captureButton.enabled, label.text)
            self.assertEqual(label.text, "")

            # No reply in time: unknown, and Capture is available again.
            widget.CAPTURE_REPLY_TIMEOUT_SEC = 0.5
            try:
                widget._onCaptureClicked()
                self.assertEqual(label.text, widget.CAPTURE_REQUEST_PENDING)
                self.assertTrue(self._waitInTheEventLoop(
                    lambda: "unknown" in widget.ui.statusLabel.text, 5.0, 100),
                    widget.ui.statusLabel.text)
                self.assertIn("within 0.5 s", widget.ui.statusLabel.text)
                self.assertTrue(widget.ui.captureButton.enabled, label.text)
            finally:
                del widget.CAPTURE_REPLY_TIMEOUT_SEC

            # A reply lost to a disconnection is unknown too.
            widget._onCaptureClicked()
            widget._onConnectClicked()
            self.assertIn("unknown", widget.ui.statusLabel.text)
            self.assertIn("before the HS Cube connection closed", widget.ui.statusLabel.text)
            self.assertEqual(label.text, widget.CAPTURE_NEEDS_DISTRIBUTOR)

    def test_resultImageIsParsedAndChecked(self) -> None:
        module = self._resultsModule()
        received = self._receivedCubeModule()
        pixels = self._uc2Pixels(8, lines=5, samples=7)
        metadata = dict(self.CONTRACT, **{
            "SLIAFlow.CaptureId": self.UC2_CAPTURE_A, "SLIAFlow.WorkId": self.UC2_CAPTURE_A,
            "SLIAFlow.RunId": self.UC2_RUN_1, "SLIAFlow.DataOrigin": "received",
            "SLIAFlow.OutputFile": "received-from-app-BVMap.png", "SLIAFlow.OutputIndex": "1",
            "SLIAFlow.OutputCount": "1"})

        def parsed(packed):
            return module.parseResultImage(received.parseHeader(packed[:58]), packed[58:],
                                           "UC2Result")

        image = parsed(self._packedResultImage(pixels, metadata))
        # Row 0 is the top of the picture, as UC2 wrote it.
        np.testing.assert_array_equal(image.pixels, pixels)
        self.assertEqual((image.captureId, image.runId, image.outputIndex, image.outputCount),
                         (self.UC2_CAPTURE_A, self.UC2_RUN_1, 1, 1))
        self.assertIsNone(module.uc2BundleRefusal((image,)))

        def without(key):
            return {name: value for name, value in metadata.items() if name != key}

        for defect, packing, fragment in (
            ("one component", {"components": 1, "pixelBytes": pixels[..., 0].tobytes()},
             "not RGB uint8"),
            ("float pixels", {"scalarCode": 10}, "not RGB uint8"),
            ("pixels short", {"pixelBytes": pixels.tobytes()[:-3]}, "bytes of pixels"),
            ("another device", {"deviceName": "UC1Result"}, "not UC2Result"),
            ("header version 1", {"headerVersion": 1}, "header version 1"),
            ("no run ID", {"metadata": without("SLIAFlow.RunId")}, "no SLIAFlow.RunId"),
            ("output 2 of 1", {"metadata": dict(metadata, **{"SLIAFlow.OutputIndex": "2"})},
             "output 2 of 1"),
            ("unknown origin", {"metadata": dict(metadata, **{"SLIAFlow.DataOrigin": "live"})},
             "data origin"),
            ("no contract version", {"metadata": without("SLIAFlow.ContractVersion")},
             "no contract version"),
        ):
            with self.subTest(defect=defect):
                packing = dict(packing)
                values = packing.pop("metadata", metadata)
                with self.assertRaises(received.RefusedMessage) as raised:
                    parsed(self._packedResultImage(pixels, values, **packing))
                self.assertIn(fragment, str(raised.exception))
        other = parsed(self._packedResultImage(pixels, dict(
            metadata, **{"SLIAFlow.OutputFile": "received-from-app-other.png"})))
        self.assertIn("-BVMap.png", module.uc2BundleRefusal((other,)))

    def test_resultStatusIsChecked(self) -> None:
        module = self._resultsModule()
        received = self._receivedCubeModule()

        def parsed(metadata, deviceName="UC2Status"):
            packed = self._packedString("status", deviceName=deviceName,
                                        metadata=dict(self.CONTRACT, **metadata))
            message = received.parseStringMessage(received.parseHeader(packed[:58]), packed[58:])
            return module.parseWorkerStatus(message, "UC2Status")

        ids = {"SLIAFlow.CaptureId": self.UC2_CAPTURE_A, "SLIAFlow.WorkId": self.UC2_CAPTURE_A}
        run = dict(ids, **{"SLIAFlow.RunId": self.UC2_RUN_1})
        self.assertEqual(parsed({"SLIAFlow.State": "waiting"}).state, "waiting")
        self.assertEqual(parsed(dict(run, **{"SLIAFlow.State": "running"})).runId, self.UC2_RUN_1)
        finished = parsed(dict(run, **{"SLIAFlow.State": "finished",
                                       "SLIAFlow.RunSeconds": "0.7"}))
        self.assertAlmostEqual(finished.runSeconds, 0.7)
        # A refusal before a run starts has no run ID and no time.
        refused = parsed(dict(ids, **{"SLIAFlow.State": "failed", "SLIAFlow.Reason": "raw"}))
        self.assertIsNone(refused.runId)
        self.assertEqual(refused.reason, "raw")
        for defect, metadata, deviceName, fragment in (
            ("unknown state", {"SLIAFlow.State": "done"}, "UC2Status", "state 'done'"),
            ("running without run ID", dict(ids, **{"SLIAFlow.State": "running"}), "UC2Status",
             "no SLIAFlow.RunId"),
            ("finished without time", dict(run, **{"SLIAFlow.State": "finished"}), "UC2Status",
             "no SLIAFlow.RunSeconds"),
            ("failed run without time", dict(run, **{"SLIAFlow.State": "failed"}), "UC2Status",
             "no SLIAFlow.RunSeconds"),
            ("negative time", dict(run, **{"SLIAFlow.State": "finished",
                                           "SLIAFlow.RunSeconds": "-1"}), "UC2Status",
             "SLIAFlow.RunSeconds '-1'"),
            ("bad capture ID", {"SLIAFlow.State": "running", "SLIAFlow.CaptureId": "A1",
                                "SLIAFlow.WorkId": self.UC2_CAPTURE_A,
                                "SLIAFlow.RunId": self.UC2_RUN_1}, "UC2Status", "A1"),
            ("another device", {"SLIAFlow.State": "waiting"}, "UC1Status", "not UC2Status"),
        ):
            with self.subTest(defect=defect):
                with self.assertRaises(received.RefusedMessage) as raised:
                    parsed(metadata, deviceName)
                self.assertIn(fragment, str(raised.exception))

    def test_uc2MapDecodersAgree(self) -> None:
        """The UC2 process decodes UC2's PNG with OpenCV, Slicer with VTK: the same pixels."""
        try:
            import cv2
        except ImportError:
            self.skipTest("OpenCV is not installed in this Slicer (Install Camera Support); "
                          "check_uc2_process.py and manual step 4 compare the decoders.")
        uc2Run = self._helperModule("SLIAFlowUc2Run")
        pixels = self._uc2Pixels(9, lines=37, samples=53)
        with self._fixtureDirectory() as folder:
            path = folder / "received-from-app-BVMap.png"
            # Written by OpenCV, as UC2 writes it: BGR in memory.
            self.assertTrue(cv2.imwrite(str(path), np.ascontiguousarray(pixels[..., ::-1])))
            fromVtk = uc2Run.decodePngWithVtk(path.read_bytes(), path.name)
            encoded = np.fromfile(str(path), dtype=np.uint8)
            fromOpenCv = cv2.cvtColor(cv2.imdecode(encoded, cv2.IMREAD_UNCHANGED),
                                      cv2.COLOR_BGR2RGB)
        np.testing.assert_array_equal(fromVtk, pixels)
        np.testing.assert_array_equal(fromOpenCv, pixels)

    # ------------------------------------------------------------------
    # SLIA-049: UC1 as a separate process, its five images received and shown
    # ------------------------------------------------------------------

    UC1_FILES = ("pca.bmp", "svm.bmp", "knn.bmp", "kmeans.bmp", "imageRGB.bmp")

    def _uc1Status(self, state, *, captureId=None, workId=None, runId=None, reason=None,
                   runSeconds=None):
        metadata = dict(self.CONTRACT, **{"SLIAFlow.State": state})
        for key, value in (("CaptureId", captureId), ("WorkId", workId), ("RunId", runId),
                           ("Reason", reason), ("RunSeconds", runSeconds)):
            if value is not None:
                metadata[f"SLIAFlow.{key}"] = value
        return self._resultsModule().WorkerStatus("UC1Status", reason or state, metadata)

    @staticmethod
    def _uc1Images(seed, *, lines=3, samples=4):
        """Five RGB images, one per UC1 file, that stand for no imagery."""
        generator = np.random.default_rng(seed)
        return tuple(generator.integers(0, 256, (lines, samples, 3), dtype=np.uint8)
                     for _file in range(5))

    def _uc1ImageMetadata(self, captureId, runId, index, *, workId=None, files=None,
                          origin="received", detail=None, count=5):
        files = files or self.UC1_FILES
        declared = {} if detail is None else {"SLIAFlow.SimulationDetail": detail}
        return dict(self.CONTRACT, **declared, **{
            "SLIAFlow.CaptureId": captureId, "SLIAFlow.WorkId": workId or captureId,
            "SLIAFlow.RunId": runId, "SLIAFlow.DataOrigin": origin,
            "SLIAFlow.OutputFile": files[index - 1], "SLIAFlow.OutputIndex": str(index),
            "SLIAFlow.OutputCount": str(count)})

    def _uc1Outcome(self, captureId, images, *, runId, workId=None, files=None, provenance=None):
        """`provenance` is each image's (origin, detail); by default that of a received cube."""
        module = self._resultsModule()
        provenance = provenance or [("received", None)] * len(images)
        workId = workId or captureId
        status = self._uc1Status("finished", captureId=captureId, workId=workId, runId=runId,
                                 runSeconds="2.5")
        return module.WorkerOutcome(status, tuple(
            module.ResultImage("UC1Result", self._uc1ImageMetadata(
                captureId, runId, index, workId=workId, files=files, count=len(images),
                origin=provenance[index - 1][0], detail=provenance[index - 1][1]), pixels)
            for index, pixels in enumerate(images, start=1)))

    def _uc1Failure(self, captureId, reason, *, runId=None):
        status = self._uc1Status("failed", captureId=captureId, workId=captureId, runId=runId,
                                 reason=reason, runSeconds="0.1" if runId else None)
        return self._resultsModule().WorkerOutcome(status)

    def _deliverUc1Events(self, widget, *events):
        """Hand UC1's events to the widget the way the Connections timer does."""
        widget.logic.connections._workerEvents["UC1"] += list(events)
        widget._refreshConnections()

    def _packedUc1Finished(self, captureId, runId) -> bytes:
        return self._packedString("UC1 finished.", deviceName="UC1Status", metadata=dict(
            self.CONTRACT, **{"SLIAFlow.State": "finished", "SLIAFlow.CaptureId": captureId,
                              "SLIAFlow.WorkId": captureId, "SLIAFlow.RunId": runId,
                              "SLIAFlow.RunSeconds": "2.5"}))

    def _packedUc1Image(self, captureId, runId, index, pixels) -> bytes:
        return self._packedResultImage(pixels, self._uc1ImageMetadata(captureId, runId, index),
                                       deviceName="UC1Result")

    def _assertUc1ResultShown(self, widget, captureId, runId, images, *, stale=False):
        status = widget.ui.resultStatusLabel.text
        for fileName, pixels in zip(self.UC1_FILES, images, strict=True):
            node = widget.logic.outputNode(fileName)
            self.assertIsNotNone(node, f"No {fileName}; status: {status}")
            self.assertEqual(node.GetAttribute("SLIAFlow.CaptureId"), captureId)
            self.assertEqual(node.GetAttribute("SLIAFlow.RunId"), runId)
            self.assertEqual(node.GetAttribute("SLIAFlow.WorkId"), captureId)
            self.assertEqual(node.GetAttribute("SLIAFlow.RecordedCase"), "received-from-app")
            np.testing.assert_array_equal(slicer.util.arrayFromVolume(node)[0], pixels)
        self.assertEqual(widget._resultCaptureId, captureId)
        self.assertEqual(widget._resultStale, stale, status)
        self.assertEqual(bool(widget.staleResultLine()), stale)
        self.assertIn("Previous result" if stale else "not validated", status)

    def _assertNoUc1Result(self, widget):
        for fileName in self.UC1_FILES:
            self.assertIsNone(widget.logic.outputNode(fileName), fileName)
        self.assertIsNone(widget._resultCaseName)

    def _waitForUc1Row(self, widget, state):
        def uc1State():
            row = self._rowFor(widget, "UC1")
            return row["state"] if row else None

        self.assertTrue(self._waitInTheEventLoop(lambda: uc1State() == state,
                                                 self.CONNECTION_TIMEOUT_SEC, 100),
                        f"UC1 is not {state}: {self._connectionRows(widget)}")

    def _uc1Greeting(self) -> bytes:
        return self._packedString("UC1 is waiting for a cube.", deviceName="UC1Status",
                                  metadata=dict(self.CONTRACT, **{"SLIAFlow.State": "waiting"}))

    def test_uc1ResultIsShownWithItsCube(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        images = self._uc1Images(1)
        simulated = [("simulated", None)] * 5
        with self._separatedSettings(widget, uc1Port=18954) as parameters:
            rows = self._connectionRows(widget)
            self.assertEqual([row["channel"] for row in rows], ["HS Cube", "UC1", "UC2"])
            self.assertEqual(rows[1]["port"], "18954")
            self.assertNotIn("does not run", widget.ui.resultStatusLabel.text)
            self.assertIn("UC1 process", widget.ui.resultStatusLabel.text)
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), simulated=True, captureId=self.UC2_CAPTURE_A))
            self._deliverUc1Events(widget, self._uc1Outcome(
                self.UC2_CAPTURE_A, images, runId=self.UC2_RUN_1, provenance=simulated))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, images)
            node = widget.logic.outputNode("svm.bmp")
            self.assertEqual(node.GetAttribute("SLIAFlow.DataOrigin"), "simulated")
            # The selector, provenance line and status work as in-Slicer.
            parameters.resultOutput = "knn.bmp"
            widget._updateResultStatus()
            self.assertIn("knn.bmp", widget.ui.resultStatusLabel.text)
            self.assertIn(self.UC2_CAPTURE_A, widget.ui.resultSourceValueLabel.text)
            # The same outcome again, as after a reconnection, changes nothing.
            nodes = [widget.logic.outputNode(name) for name in self.UC1_FILES]
            self._deliverUc1Events(widget, self._uc1Outcome(
                self.UC2_CAPTURE_A, images, runId=self.UC2_RUN_1, provenance=simulated))
            self.assertEqual([widget.logic.outputNode(name) for name in self.UC1_FILES], nodes)
            # Separate processes off: what was received is gone.
            parameters.processingMode = self.INSIDE_SLICER
            widget._refreshConnections()
            self._assertNoUc1Result(widget)
            self.assertIsNone(widget.logic.connections.uc1Row())

    def test_uc1ResultWithAWrongImageChangesNothing(self) -> None:
        from unittest import mock

        _, widget = self._moduleRepresentationAndWidget()
        images = self._uc1Images(2)
        with self._separatedSettings(widget):
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A))
            self._deliverUc1Events(widget, self._uc1Outcome(self.UC2_CAPTURE_A, images,
                                                            runId=self.UC2_RUN_1))
            nodes = [widget.logic.outputNode(name) for name in self.UC1_FILES]
            # One image not the cube's size.
            wrongSize = list(self._uc1Images(3))
            wrongSize[3] = self._uc1Images(3, lines=4, samples=3)[3]
            self._deliverUc1Events(widget, self._uc1Outcome(self.UC2_CAPTURE_A, wrongSize,
                                                            runId=self.UC2_RUN_2))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, images,
                                       stale=True)
            self.assertEqual([widget.logic.outputNode(name) for name in self.UC1_FILES], nodes)
            self.assertIn("does not fit", widget.ui.resultStatusLabel.text)
            self.assertIn("kmeans.bmp", widget.ui.resultStatusLabel.text)
            # Two images swapped.
            swapped = list(self.UC1_FILES)
            swapped[0], swapped[1] = swapped[1], swapped[0]
            self._deliverUc1Events(widget, self._uc1Outcome(
                self.UC2_CAPTURE_A, self._uc1Images(4), runId=self.UC2_RUN_3, files=swapped))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, images,
                                       stale=True)
            self.assertIn("not pca.bmp, svm.bmp", widget.ui.resultStatusLabel.text)
            # A result that fits but cannot be put in the scene.
            newer = self._uc1Images(5)
            with mock.patch.object(widget.logic, "acceptReceivedUc1Result",
                                   side_effect=RuntimeError("no room in the scene")):
                self._deliverUc1Events(widget, self._uc1Outcome(self.UC2_CAPTURE_A, newer,
                                                                runId="4" * 32))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, images,
                                       stale=True)
            self.assertIn("no room in the scene", widget.ui.resultStatusLabel.text)
            # A whole, fitting replacement is shown, and the reason goes.
            self._deliverUc1Events(widget, self._uc1Outcome(self.UC2_CAPTURE_A, newer,
                                                            runId="5" * 32))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, "5" * 32, newer)
            self.assertNotIn("no room in the scene", widget.ui.resultStatusLabel.text)

    def test_uc1BundleIsCheckedWhole(self) -> None:
        module = self._resultsModule()
        images = self._uc1Images(6)

        def bundled(statusAndImages):
            bundler = module.ResultBundler(module.uc1BundleRefusal)
            events, refusals = [], []
            for item in statusAndImages:
                if isinstance(item, module.WorkerStatus):
                    found, refusal = bundler.status(item, 0.0)
                else:
                    found, refusal = bundler.image(item)
                events += found
                if refusal:
                    refusals.append(refusal)
            return events, refusals

        whole = self._uc1Outcome(self.UC2_CAPTURE_A, images, runId=self.UC2_RUN_1)
        events, refusals = bundled([whole.status, *whole.images])
        self.assertEqual(refusals, [])
        self.assertEqual(len(events), 1)
        self.assertEqual([image.outputFile for image in events[0].images], list(self.UC1_FILES))
        # The expected file at each number.
        swapped = list(self.UC1_FILES)
        swapped[2], swapped[3] = swapped[3], swapped[2]
        wrongOrder = self._uc1Outcome(self.UC2_CAPTURE_A, images, runId=self.UC2_RUN_1,
                                      files=swapped)
        events, refusals = bundled([wrongOrder.status, *wrongOrder.images])
        self.assertEqual(events, [])
        self.assertEqual(len(refusals), 1)
        self.assertIn("UC1's result is", refusals[0])
        # Four images of five, then another status: none is kept.
        events, refusals = bundled([whole.status, *whole.images[:4],
                                    self._uc1Status("waiting")])
        self.assertEqual([event.state for event in events], ["waiting"])
        self.assertIn("another status came first", refusals[0])
        # An image of another run, even of the same capture, is never joined.
        other = self._uc1Outcome(self.UC2_CAPTURE_A, images, runId=self.UC2_RUN_2)
        events, refusals = bundled([whole.status, *whole.images[:3], other.images[3],
                                    *whole.images[4:]])
        self.assertEqual(events, [])
        self.assertIn("does not belong", refusals[0])
        # Four images that say four are whole, but not UC1's result.
        four = self._uc1Outcome(self.UC2_CAPTURE_A, images[:4], runId=self.UC2_RUN_1)
        events, refusals = bundled([four.status, *four.images])
        self.assertEqual(events, [])
        self.assertIn("UC1's result is", refusals[0])
        # Five images of one run that do not declare one provenance (contract section 6).
        for first, others in ((("received", None), ("simulated", None)),
                              (("simulated", "one source"), ("simulated", "another")),
                              (("simulated", None), ("simulated", "one source"))):
            with self.subTest(first=first, others=others):
                mixed = self._uc1Outcome(self.UC2_CAPTURE_A, images, runId=self.UC2_RUN_1,
                                         provenance=[first] + [others] * 4)
                events, refusals = bundled([mixed.status, *mixed.images])
                self.assertEqual(events, [])
                self.assertEqual(len(refusals), 1)
                self.assertIn("provenance", refusals[0])

    def test_uc1ResultWithoutTheCubesProvenanceChangesNothing(self) -> None:
        """A result must declare the origin and simulation detail of the cube on HS Cube."""
        _, widget = self._moduleRepresentationAndWidget()
        images = self._uc1Images(18)
        own = ("simulated", "placeholder source")
        with self._separatedSettings(widget):
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), simulated=True, detail=own[1],
                captureId=self.UC2_CAPTURE_A))
            self._deliverUc1Events(widget, self._uc1Outcome(
                self.UC2_CAPTURE_A, images, runId=self.UC2_RUN_1, provenance=[own] * 5))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, images)
            nodes = [widget.logic.outputNode(name) for name in self.UC1_FILES]
            for number, provenance in enumerate((
                    [("received", None)] * 5, [("received", own[1])] * 5,
                    [("simulated", "another source")] * 5, [("simulated", None)] * 5,
                    [own] * 4 + [("received", own[1])]), start=4):
                with self.subTest(provenance=provenance):
                    self._deliverUc1Events(widget, self._uc1Outcome(
                        self.UC2_CAPTURE_A, self._uc1Images(19), runId=str(number) * 32,
                        provenance=provenance))
                    self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, images,
                                               stale=True)
                    self.assertEqual([widget.logic.outputNode(name) for name in self.UC1_FILES],
                                     nodes)
                    self.assertIn("provenance", widget.ui.resultStatusLabel.text)
            # The same source again is accepted.
            newer = self._uc1Images(20)
            self._deliverUc1Events(widget, self._uc1Outcome(
                self.UC2_CAPTURE_A, newer, runId=self.UC2_RUN_2, provenance=[own] * 5))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_2, newer)

    def test_uc1FailureReasonIsOnThePanel(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        reason = "UC1 failed on the GPU: Cuda Error: out of memory in kmeans"
        with self._separatedSettings(widget):
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A))
            self._deliverUc1Events(widget, self._uc1Status(
                "running", captureId=self.UC2_CAPTURE_A, workId=self.UC2_CAPTURE_A,
                runId=self.UC2_RUN_1))
            self.assertIn("UC1 is running", widget.ui.resultStatusLabel.text)
            self._deliverUc1Events(widget, self._uc1Failure(self.UC2_CAPTURE_A, reason,
                                                            runId=self.UC2_RUN_1))
            self._assertNoUc1Result(widget)
            status = widget.ui.resultStatusLabel.text
            self.assertIn("UC1 failed", status)
            self.assertIn(reason, status)
            # A cube skipped for a newer one says so.
            self._deliverUc1Events(widget, self._uc1Status(
                "skipped", captureId=self.UC2_CAPTURE_A, workId=self.UC2_CAPTURE_A,
                reason="A newer cube came before this one ran."))
            self.assertIn("did not run", widget.ui.resultStatusLabel.text)
            self.assertIn("A newer cube came", widget.ui.resultStatusLabel.text)
            # The next cube, and its result, clear the failure.
            images = self._uc1Images(7)
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), captureId=self.UC2_CAPTURE_B))
            self.assertNotIn(reason, widget.ui.resultStatusLabel.text)
            self._deliverUc1Events(widget, self._uc1Outcome(self.UC2_CAPTURE_B, images,
                                                            runId=self.UC2_RUN_2))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_B, self.UC2_RUN_2, images)

    def test_uc1AndUc2AreIndependent(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        images, pixels = self._uc1Images(8), self._uc2Pixels(8)
        with self._separatedSettings(widget, uc1Port=18954):
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A))
            # UC1 fails, UC2's map is shown.
            self._deliverUc1Events(widget, self._uc1Failure(self.UC2_CAPTURE_A, "no GPU",
                                                            runId=self.UC2_RUN_1))
            self._deliverUc2Events(widget, self._uc2Outcome(self.UC2_CAPTURE_A, pixels,
                                                            runId=self.UC2_RUN_1))
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, pixels)
            self.assertIn("no GPU", widget.ui.resultStatusLabel.text)
            self.assertNotIn("no GPU", widget.ui.vascularStatusLabel.text)
            # The other way round.
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), captureId=self.UC2_CAPTURE_B))
            self._deliverUc2Events(widget, self._uc2Failure(self.UC2_CAPTURE_B, "UC2 broke",
                                                            runId=self.UC2_RUN_2))
            self._deliverUc1Events(widget, self._uc1Outcome(self.UC2_CAPTURE_B, images,
                                                            runId=self.UC2_RUN_2))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_B, self.UC2_RUN_2, images)
            self.assertIsNone(widget.logic.vascularMapNode())
            self.assertIn("UC2 broke", widget.ui.vascularStatusLabel.text)
            self.assertNotIn("UC2 broke", widget.ui.resultStatusLabel.text)

        # On the links: UC1 not running, UC2 sending its map.
        cube = self._receivedCube(self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A)
        greeting = self._packedString("UC2 is waiting for a cube.", deviceName="UC2Status",
                                      metadata=dict(self.CONTRACT, **{"SLIAFlow.State": "waiting"}))
        with self._localServer() as uc1Server, self._localServer(greeting) as uc2Server, \
                self._separatedSettings(widget, hsCubePort=0, uc1Port=uc1Server.port,
                                        uc2Port=uc2Server.port, notRunningGraceSec=0.5):
            # Nothing listens on UC1's port, as when it does not run. A server that
            # accepts and closes is seen as connected for a moment, then as lost.
            uc1Server.close()
            widget._onConnectClicked()
            self._deliverReceivedCube(widget, cube)
            self._waitForUc1Row(widget, "UC1 not running")
            self.assertTrue(self._waitInTheEventLoop(
                lambda: (self._rowFor(widget, "UC2") or {}).get("state") == "Connected",
                self.CONNECTION_TIMEOUT_SEC, 100), self._connectionRows(widget))
            self.assertIn("UC1 is not connected", widget.ui.resultStatusLabel.text)
            uc2Server.send(self._packedString(
                "UC2 finished.", deviceName="UC2Status", metadata=dict(self.CONTRACT, **{
                    "SLIAFlow.State": "finished", "SLIAFlow.CaptureId": self.UC2_CAPTURE_A,
                    "SLIAFlow.WorkId": self.UC2_CAPTURE_A, "SLIAFlow.RunId": self.UC2_RUN_3,
                    "SLIAFlow.RunSeconds": "0.5"})))
            uc2Server.send(self._packedResultImage(pixels, dict(self.CONTRACT, **{
                "SLIAFlow.CaptureId": self.UC2_CAPTURE_A, "SLIAFlow.WorkId": self.UC2_CAPTURE_A,
                "SLIAFlow.RunId": self.UC2_RUN_3, "SLIAFlow.DataOrigin": "received",
                "SLIAFlow.OutputFile": "received-from-app-BVMap.png",
                "SLIAFlow.OutputIndex": "1", "SLIAFlow.OutputCount": "1"})))
            self.assertTrue(self._waitInTheEventLoop(
                lambda: widget.logic.vascularMapNode() is not None,
                self.CONNECTION_TIMEOUT_SEC, 100), widget.ui.vascularStatusLabel.text)
            self._assertUc2MapShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_3, pixels)
            self.assertNotIn("not connected", widget.ui.vascularStatusLabel.text)

    def _connectUc1(self, widget, server, cube):
        widget._onConnectClicked()
        self._deliverReceivedCube(widget, cube)
        self._waitForUc1Row(widget, "Connected")

    def test_uc1CutAfterThirdImageThenWhole(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        first, second = self._uc1Images(9), self._uc1Images(10)
        cube = self._receivedCube(self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A)
        with self._localServer(self._uc1Greeting()) as server, self._separatedSettings(
                widget, hsCubePort=0, uc1Port=server.port):
            self._connectUc1(widget, server, cube)
            self._deliverUc1Events(widget, self._uc1Outcome(self.UC2_CAPTURE_A, first,
                                                            runId=self.UC2_RUN_1))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, first)
            server.send(self._packedUc1Finished(self.UC2_CAPTURE_A, self.UC2_RUN_2))
            for index in (1, 2, 3):
                server.send(self._packedUc1Image(self.UC2_CAPTURE_A, self.UC2_RUN_2, index,
                                                 second[index - 1]))
            self.assertTrue(self._waitInTheEventLoop(
                lambda: "3 images" in ((self._rowFor(widget, "UC1") or {}).get("received") or ""),
                self.CONNECTION_TIMEOUT_SEC, 100), self._connectionRows(widget))
            server.dropClient()
            self.assertTrue(self._waitInTheEventLoop(
                lambda: server.accepted >= 2 and server._client is not None,
                self.CONNECTION_TIMEOUT_SEC, 100), self._connectionRows(widget))
            self._waitForUc1Row(widget, "Connected")
            # Three images, then the cut: nothing changed on screen.
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, first)
            # The process sends the last result again: all five appear.
            server.send(self._packedUc1Finished(self.UC2_CAPTURE_A, self.UC2_RUN_2))
            for index, pixels in enumerate(second, start=1):
                server.send(self._packedUc1Image(self.UC2_CAPTURE_A, self.UC2_RUN_2, index,
                                                 pixels))
            self.assertTrue(self._waitInTheEventLoop(
                lambda: widget._resultCaptureId == self.UC2_CAPTURE_A and (
                    widget.logic.outputNode("pca.bmp").GetAttribute("SLIAFlow.RunId")
                    == self.UC2_RUN_2), self.CONNECTION_TIMEOUT_SEC, 100),
                widget.ui.resultStatusLabel.text)
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_2, second)

    def test_uc1RestartMidResultIsNotJoined(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        old, new = self._uc1Images(11), self._uc1Images(12)
        cube = self._receivedCube(self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A)
        with self._localServer(self._uc1Greeting()) as server, self._separatedSettings(
                widget, hsCubePort=0, uc1Port=server.port):
            self._connectUc1(widget, server, cube)
            server.send(self._packedUc1Finished(self.UC2_CAPTURE_A, self.UC2_RUN_1))
            for index in (1, 2, 3):
                server.send(self._packedUc1Image(self.UC2_CAPTURE_A, self.UC2_RUN_1, index,
                                                 old[index - 1]))
            self.assertTrue(self._waitInTheEventLoop(
                lambda: "3 images" in ((self._rowFor(widget, "UC1") or {}).get("received") or ""),
                self.CONNECTION_TIMEOUT_SEC, 100), self._connectionRows(widget))
            # UC1 restarts: the rest of the old run comes without its status.
            server.dropClient()
            self.assertTrue(self._waitInTheEventLoop(
                lambda: server.accepted >= 2 and server._client is not None,
                self.CONNECTION_TIMEOUT_SEC, 100), self._connectionRows(widget))
            for index in (4, 5):
                server.send(self._packedUc1Image(self.UC2_CAPTURE_A, self.UC2_RUN_1, index,
                                                 old[index - 1]))
            # Then the new run, whole, of the same capture.
            server.send(self._packedUc1Finished(self.UC2_CAPTURE_A, self.UC2_RUN_2))
            for index, pixels in enumerate(new, start=1):
                server.send(self._packedUc1Image(self.UC2_CAPTURE_A, self.UC2_RUN_2, index,
                                                 pixels))
            self.assertTrue(self._waitInTheEventLoop(
                lambda: widget.logic.outputNode("pca.bmp") is not None,
                self.CONNECTION_TIMEOUT_SEC, 100), widget.ui.resultStatusLabel.text)
            # Neither the old run's last images nor its first three were shown.
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_2, new)

    def test_uc1NewCubeMarksTheResultPrevious(self) -> None:
        _, widget = self._moduleRepresentationAndWidget()
        imagesA, lateA, imagesB = self._uc1Images(13), self._uc1Images(14), self._uc1Images(15)
        with self._separatedSettings(widget):
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A))
            self._deliverUc1Events(widget, self._uc1Outcome(self.UC2_CAPTURE_A, imagesA,
                                                            runId=self.UC2_RUN_1))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, imagesA)
            # A new cube: the result stays, marked as previous.
            self._deliverReceivedCube(widget, self._receivedCube(
                self._floatCubeValues(5, shift=1.0), captureId=self.UC2_CAPTURE_B))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, imagesA,
                                       stale=True)
            self.assertEqual(widget.staleResultLine(), widget.STALE_RESULT_MESSAGE)
            # A late result of the first cube is not shown with the second.
            self._deliverUc1Events(widget, self._uc1Outcome(self.UC2_CAPTURE_A, lateA,
                                                            runId=self.UC2_RUN_2))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, imagesA,
                                       stale=True)
            # The second cube's own result is current.
            self._deliverUc1Events(widget, self._uc1Outcome(self.UC2_CAPTURE_B, imagesB,
                                                            runId=self.UC2_RUN_3))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_B, self.UC2_RUN_3, imagesB)
            # A later failure of the same cube marks it previous again, with the reason.
            self._deliverUc1Events(widget, self._uc1Failure(self.UC2_CAPTURE_B, "UC1 timed out",
                                                            runId="4" * 32))
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_B, self.UC2_RUN_3, imagesB,
                                       stale=True)
            self.assertIn("UC1 timed out", widget.ui.resultStatusLabel.text)
            # It is still of the cube on HS Cube, so neither text says otherwise.
            rerunLine = "PREVIOUS RESULT - a later run on this cube failed"
            self.assertEqual(widget.staleResultLine(), rerunLine)
            self.assertNotIn("not from the current capture", widget.ui.resultStatusLabel.text)
            if slicer.app.layoutManager() is not None and widget._activatePresentation():
                try:
                    widget._showResult()
                    self.assertEqual(widget._staleLineActor.GetInput(), rerunLine)
                    # The next cube makes it another capture's, on the same line.
                    self._deliverReceivedCube(widget, self._receivedCube(
                        self._floatCubeValues(5), captureId="c" * 32))
                    self._assertUc1ResultShown(widget, self.UC2_CAPTURE_B, self.UC2_RUN_3,
                                               imagesB, stale=True)
                    self.assertEqual(widget._staleLineActor.GetInput(),
                                     widget.STALE_RESULT_MESSAGE)
                finally:
                    widget._deactivatePresentation(restore=True)

    def test_uc1ResultStaysAsPreviousAfterDisconnect(self) -> None:
        """Disconnect keeps UC1's result, as previous; the replay makes it current again."""
        _, widget = self._moduleRepresentationAndWidget()
        images = self._uc1Images(16)
        cube = self._receivedCube(self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A)
        outcome = self._uc1Outcome(self.UC2_CAPTURE_A, images, runId=self.UC2_RUN_1)
        with self._localServer(self._uc1Greeting()) as server, self._separatedSettings(
                widget, hsCubePort=0, uc1Port=server.port):
            self._connectUc1(widget, server, cube)
            self._deliverUc1Events(widget, outcome)
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, images)
            nodes = [widget.logic.outputNode(name) for name in self.UC1_FILES]
            widget._onConnectClicked()
            self.assertFalse(widget.logic.connections.connected)
            self.assertIsNone(widget.logic.receivedCubeNode())
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, images,
                                       stale=True)
            # Connected again, the replayed result waits for its cube.
            widget._onConnectClicked()
            self._deliverUc1Events(widget, outcome)
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, images,
                                       stale=True)
            self._deliverReceivedCube(widget, cube)
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, images)
            self.assertEqual([widget.logic.outputNode(name) for name in self.UC1_FILES], nodes)

    def test_uc1FailedRerunReplayedAfterReconnect(self) -> None:
        """Disconnect after a failed rerun: only the failure is replayed, and the line is right."""
        _, widget = self._moduleRepresentationAndWidget()
        images = self._uc1Images(21)
        cube = self._receivedCube(self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A)
        failure = self._uc1Failure(self.UC2_CAPTURE_A, "UC1 timed out", runId=self.UC2_RUN_2)
        rerunLine = "PREVIOUS RESULT - a later run on this cube failed"
        for failureFirst in (True, False):
            with self.subTest(failureFirst=failureFirst), \
                    self._localServer(self._uc1Greeting()) as server, \
                    self._separatedSettings(widget, hsCubePort=0, uc1Port=server.port):
                self._connectUc1(widget, server, cube)
                self._deliverUc1Events(widget, self._uc1Outcome(self.UC2_CAPTURE_A, images,
                                                                runId=self.UC2_RUN_1))
                self._deliverUc1Events(widget, failure)
                self.assertEqual(widget.staleResultLine(), rerunLine)
                widget._onConnectClicked()
                self.assertFalse(widget.logic.connections.connected)
                widget._onConnectClicked()
                if failureFirst:
                    self._deliverUc1Events(widget, failure)
                    self._deliverReceivedCube(widget, cube)
                else:
                    self._deliverReceivedCube(widget, cube)
                    self._deliverUc1Events(widget, failure)
                self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, images,
                                           stale=True)
                self.assertEqual(widget.staleResultLine(), rerunLine)
                status = widget.ui.resultStatusLabel.text
                self.assertIn("earlier run on this cube", status)
                self.assertIn("UC1 timed out", status)
                # A failure on another cube does not say so of this result.
                self._deliverReceivedCube(widget, self._receivedCube(
                    self._floatCubeValues(5), captureId=self.UC2_CAPTURE_B))
                self._deliverUc1Events(widget, self._uc1Failure(
                    self.UC2_CAPTURE_B, "UC1 broke", runId=self.UC2_RUN_3))
                self.assertEqual(widget.staleResultLine(), widget.STALE_RESULT_MESSAGE)
            widget._forgetResult()

    def test_uc1ImagesSurviveABusyMainThread(self) -> None:
        """ADR-0008, Validation: five UC1 images sent while Slicer's UI is busy."""
        _, widget = self._moduleRepresentationAndWidget()
        images = self._uc1Images(17)
        cube = self._receivedCube(self._floatCubeValues(5), captureId=self.UC2_CAPTURE_A)
        messages = [self._packedUc1Finished(self.UC2_CAPTURE_A, self.UC2_RUN_1)] + [
            self._packedUc1Image(self.UC2_CAPTURE_A, self.UC2_RUN_1, index, pixels)
            for index, pixels in enumerate(images, start=1)]
        with self._localServer(self._uc1Greeting()) as server, self._separatedSettings(
                widget, hsCubePort=0, uc1Port=server.port):
            self._connectUc1(widget, server, cube)
            sender = threading.Thread(
                target=lambda: [server.send(message) for message in messages], daemon=True)
            sender.start()
            # No event is handled and nothing is polled meanwhile.
            busyUntil = time.monotonic() + 2.0
            while time.monotonic() < busyUntil:
                pass
            sender.join(5.0)
            self.assertFalse(sender.is_alive())
            self._assertNoUc1Result(widget)
            self.assertTrue(self._waitInTheEventLoop(
                lambda: widget.logic.outputNode("pca.bmp") is not None,
                self.CONNECTION_TIMEOUT_SEC, 100), widget.ui.resultStatusLabel.text)
            self._assertUc1ResultShown(widget, self.UC2_CAPTURE_A, self.UC2_RUN_1, images)

    def test_uc1RunSharesTheRunEnd(self) -> None:
        """The in-Slicer UC1 and UC2 runs, and the UC1 and UC2 processes, end a run one way."""
        uc1Run = self._helperModule("SLIAFlowUc1Run")
        uc2Run = self._helperModule("SLIAFlowUc2Run")
        for runClass in (uc1Run.Uc1Run, uc2Run.Uc2Run):
            self.assertTrue(issubclass(runClass, uc1Run.BuildRun), runClass)
            for name in ("start", "cancel", "_takeProcess", "_abandon", "_awaitFinish",
                         "_onProcessFinished"):
                self.assertNotIn(name, vars(runClass), f"{runClass.__name__}.{name}")
        for buildClass in (uc1Run.Uc1Build, uc2Run.Uc2Build):
            self.assertTrue(issubclass(buildClass, uc1Run.LockedBuild), buildClass)
            for name in ("acquireLock", "recordProgram", "stampLock", "releaseLock"):
                self.assertNotIn(name, vars(buildClass), f"{buildClass.__name__}.{name}")
        self.assertIs(uc2Run.reclaimLock, uc1Run.reclaimLock)
        self.assertEqual((uc1Run.Uc1Build.PROGRAM_NAME, uc2Run.Uc2Build.PROGRAM_NAME),
                         ("UC1", "UC2"))
