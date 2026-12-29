"""The UC1 and UC2 apps' windows (SLIA-057 acceptance criteria), in Qt's offscreen mode.

The processes are the ones of test_uc1.py and test_uc2.py, with the same fake
programs, builds and sender, on 127.0.0.1. Every cube is a placeholder test
fixture standing for no imagery. The names of the selector, the notice and the
default image are the card's and Slicer's, written here.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

import numpy
import shiboken6

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QPoint, QRect  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractButton,
    QAbstractSlider,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QLabel,
    QLineEdit,
    QMenu,
    QMenuBar,
)

from stratum_processing import (  # noqa: E402
    protocol,
    uc1,
    uc1_app,
    uc2,
    uc2_app,
    window,
    worker,
)

from . import support, test_uc1, test_uc2  # noqa: E402

NOTICE = "Prototype only - not clinically validated"
# The card's names of UC1's five images, and the file of each.
SELECTOR = {"SVM": "svm.bmp", "KNN": "knn.bmp", "K-means": "kmeans.bmp", "PCA": "pca.bmp",
            "RGB image": "imageRGB.bmp"}
CONTROLS = (QAbstractButton, QAbstractSlider, QAbstractSpinBox, QComboBox, QLineEdit, QMenu,
            QMenuBar)
ADDRESS = "127.0.0.1:1"


def qtApplication(test: unittest.TestCase, *objects) -> QApplication:
    """Qt's application, for a test that leaves no Qt object behind.

    After the cleanups the test adds from here on, every window and `objects`, which are
    in none, are destroyed on this thread. Left to Python, they are destroyed by
    whichever thread it collects garbage on, and that crashes Qt if it is running.
    """
    if not hasattr(test, "qtObjects"):
        test.qtObjects = []
        test.addCleanup(destroyQtObjects, test.qtObjects)
    test.qtObjects.extend(objects)
    return QApplication.instance() or QApplication(["tests"])


def destroyQtObjects(objects: list) -> None:
    for thing in [*objects, *QApplication.topLevelWidgets()]:
        if shiboken6.isValid(thing):
            shiboken6.delete(thing)
    objects.clear()


def pixelsOf(image: QImage) -> numpy.ndarray:
    """A QImage as (lines, samples, 3) uint8, top row first."""
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    rows = numpy.frombuffer(image.constBits(), dtype=numpy.uint8)
    rows = rows.reshape(image.height(), image.bytesPerLine())
    return rows[:, :3 * image.width()].reshape(image.height(), image.width(), 3).copy()


def onScreen(shown, label) -> bool:
    """Whether a label is whole on screen: Qt calls one scrolled out of sight visible too."""
    return (label.isVisible()
            and label.visibleRegion().boundingRect() == label.rect()
            and shown.rect().contains(QRect(label.mapTo(shown, QPoint(0, 0)), label.size())))


def visibleText(shown) -> str:
    """The text of every label that is whole on screen in a window."""
    # What was just told is laid out first.
    QApplication.processEvents()
    return "\n".join(label.text() for label in shown.findChildren(QLabel)
                     if onScreen(shown, label))


def outputsOf(value: int) -> dict:
    """Five plain images, each of a value of its own above `value`."""
    return {fileName: numpy.full((3, 4, 3), value + index, dtype=numpy.uint8)
            for index, fileName in enumerate(test_uc1.OUTPUT_FILES)}


def received(name: str, workId: str | None = None) -> worker.WorkerEvent:
    return worker.WorkerEvent(worker.EVENT_RECEIVED, name, workId or name)


def notReceived(reason: str) -> worker.WorkerEvent:
    return worker.WorkerEvent(worker.EVENT_NOT_RECEIVED, reason=reason)


def running(name: str, workId: str | None = None) -> worker.WorkerEvent:
    return worker.WorkerEvent(protocol.STATE_RUNNING, name, workId or name)


def finished(name: str, outputs: dict, origin="simulated", detail="a fixture"):
    return worker.WorkerEvent(protocol.STATE_FINISHED, name, name, seconds=2.71, origin=origin,
                              detail=detail, outputs=outputs)


def failed(name: str, reason: str, workId: str | None = None) -> worker.WorkerEvent:
    return worker.WorkerEvent(protocol.STATE_FAILED, name, workId or name, reason=reason)


class WindowTest(unittest.TestCase):
    """The windows alone, told events by the test."""

    def setUp(self) -> None:
        self.application = qtApplication(self)

    def show(self, windowType):
        shown = windowType("UC1" if windowType is uc1_app.Uc1Window else "UC2", ADDRESS)
        shown.show()
        shown.showStarted()
        self.addCleanup(shown.hide)
        return shown

    def tell(self, shown, *events) -> None:
        for event in events:
            shown.apply(event)
        self.application.processEvents()

    def test_cornersKeepTheirPlaceOnScreen(self) -> None:
        corners = {(0, 0): (255, 0, 0), (0, -1): (0, 255, 0), (-1, 0): (0, 0, 255),
                   (-1, -1): (255, 255, 0)}
        pixels = numpy.full((40, 80, 3), 90, dtype=numpy.uint8)
        for (row, column), colour in corners.items():
            pixels[row, column] = colour
        shown = self.show(uc2_app.Uc2Window)
        self.tell(shown, received("a"), finished("a", {"map.png": pixels}))
        numpy.testing.assert_array_equal(pixelsOf(shown.view.image), pixels)
        # What is painted: as large as fits, in proportion, and only colours of the image.
        rect = shown.view.imageRect()
        self.assertAlmostEqual(rect.width() / rect.height(), 2.0, delta=0.02)
        self.assertTrue(rect.width() == shown.view.width()
                        or rect.height() == shown.view.height())
        painted = shown.view.grab()
        ratio = painted.devicePixelRatio()
        self.assertEqual(ratio, float(os.environ.get("QT_SCALE_FACTOR", "1")))
        # In the screen's pixels, and only the whole ones: a scaled edge can fall inside one.
        top, left = math.ceil(rect.top() * ratio), math.ceil(rect.left() * ratio)
        bottom = math.floor((rect.top() + rect.height()) * ratio)
        right = math.floor((rect.left() + rect.width()) * ratio)
        painted = pixelsOf(painted.toImage())[top:bottom, left:right]
        for (row, column), colour in corners.items():
            self.assertEqual(tuple(painted[row, column]), colour, (row, column))
        self.assertEqual({tuple(colour) for colour in painted.reshape(-1, 3).tolist()},
                         {*corners.values(), (90, 90, 90)})

    def assertOnScreen(self, shown, label) -> None:
        """The whole label is inside the window, and all its lines are inside the label."""
        self.assertTrue(onScreen(shown, label), label.text())
        self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()), label.text())

    def test_longTextsLeaveTheStateOnTheScreen(self) -> None:
        path = "C:\\" + "\\".join(["a-long-folder-name"] * 12)
        captures = [character * 32 for character in "abc"]
        for windowType in (uc1_app.Uc1Window, uc2_app.Uc2Window):
            for reason in ("W" * 120, path, "x" * 1000, "example data " * 100, "a line\n" * 100):
                for size in (None, (540, 520)):
                    with self.subTest(windowType=windowType, reason=reason[:9], size=size):
                        self.checkLongText(windowType, reason, size, captures)

    def checkLongText(self, windowType, reason: str, size, captures) -> None:
        shown = self.show(windowType)
        if size is not None:
            shown.resize(*size)
        opened, screen = shown.width(), shown.screen().availableSize()
        first, second, third = captures
        outputs = outputsOf(1)
        if windowType is uc1_app.Uc1Window:
            shown.selector.setCurrentText("SVM")  # The longest meaning.
        else:
            outputs = {"map.png": outputs["pca.bmp"]}
        address = worker.WorkerEvent(worker.EVENT_DISTRIBUTOR, connected=True)
        steps = (
            ((address, received(first), finished(first, outputs, detail=reason)),
             first, "Finished in 2.7 s"),
            ((received(second), running(second)), first, f"Computing {shown._name} on capture"),
            ((failed(second, reason),), first, f"Failed on capture {second}"),
            ((notReceived("Refused: " + " ".join(reason.split()) + "\nDropped: "
                          + " ".join(reason.split())),), first, "Refused: "),
            ((received(third), finished(third, outputs, reason, reason)),
             third, f"capture {third}"),
        )
        for events, capture, state in steps:
            self.tell(shown, *events)
            bar = shown.detailsArea.verticalScrollBar()
            for place in ("top", "bottom"):
                for _round in range(3):  # The scroll bar takes its place after the text.
                    self.application.processEvents()
                bar.setValue(bar.maximum() if place == "bottom" else 0)
                for label in (shown.heading, shown.origin, shown.status):
                    self.assertOnScreen(shown, label)
                self.assertIn("Data: ", shown.origin.text())
                self.assertIn(f"Capture {capture}", shown.origin.text())
                self.assertIn(state, shown.status.text())
            self.assertIn("Dropped: " if "Refused: " == state else state, shown.status.text())
            self.assertEqual(shown.width(), opened)
            self.assertLessEqual(shown.height(), screen.height())
            self.assertGreaterEqual(shown.view.height(), shown.view.minimumHeight())
            # The whole text can be read: it is in the details, which scroll to its end.
            self.assertIn(" ".join(reason.split()), " ".join(shown.details.text().split()))
            content, viewport = shown.detailsArea.widget(), shown.detailsArea.viewport()
            self.assertTrue(shown.detailsArea.isVisible())
            self.assertEqual(content.width(), viewport.width())
            self.assertGreaterEqual(shown.details.height(),
                                    shown.details.heightForWidth(shown.details.width()))
            self.assertEqual(bar.maximum(), content.height() - viewport.height())
        # Texts that fit need no details.
        self.tell(shown, received("d"), finished("d", outputs))
        self.assertFalse(shown.detailsArea.isVisible())

    def test_windowsAtEachScreenScale(self) -> None:
        # Qt reads the scale once, when it starts.
        for scale in ("1", "1.25"):
            with self.subTest(scale=scale):
                done = subprocess.run(
                    [sys.executable, "-m", "unittest",
                     "tests.test_windows.WindowTest.test_cornersKeepTheirPlaceOnScreen",
                     "tests.test_windows.WindowTest.test_longTextsLeaveTheStateOnTheScreen"],
                    cwd=support.PROCESSING_ROOT, capture_output=True, text=True, timeout=60,
                    env=dict(os.environ, QT_SCALE_FACTOR=scale))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_selectorShowsTheImagesOfOneRun(self) -> None:
        shown = self.show(uc1_app.Uc1Window)
        selector = shown.selector
        self.assertEqual([selector.itemText(index) for index in range(selector.count())],
                         list(SELECTOR))
        # Slicer's default (SLIAFlowParameterNode.DEFAULT_RESULT_OUTPUT).
        self.assertEqual(selector.currentText(), "RGB image")
        first, second = outputsOf(10), outputsOf(100)
        self.tell(shown, received("a"), finished("a", first))
        for name, fileName in SELECTOR.items():
            selector.setCurrentText(name)
            numpy.testing.assert_array_equal(pixelsOf(shown.view.image), first[fileName])
        selector.setCurrentText("K-means")
        self.assertIn("no fixed meaning", visibleText(shown))
        self.tell(shown, received("b"), finished("b", second))
        self.assertEqual(selector.currentText(), "K-means")
        numpy.testing.assert_array_equal(pixelsOf(shown.view.image), second["kmeans.bmp"])
        selector.setCurrentText("PCA")
        self.assertIn("PCA is not a classification", visibleText(shown))
        numpy.testing.assert_array_equal(pixelsOf(shown.view.image), second["pca.bmp"])

    def test_uc2WindowHasNoControl(self) -> None:
        shown = self.show(uc2_app.Uc2Window)
        self.tell(shown, received("a"), finished("a", {"map.png": outputsOf(1)["pca.bmp"]}))
        for control in CONTROLS:
            # The scroll bar of the texts exists, unseen: it appears only for a very long text.
            self.assertEqual([found for found in shown.findChildren(control)
                              if found.isVisible()], [], control)
        self.assertEqual(shown.actions(), [])

    def test_newerCubeMarksTheImageAsPrevious(self) -> None:
        shown = self.show(uc1_app.Uc1Window)
        first, second = outputsOf(10), outputsOf(100)
        self.tell(shown, received("a"), running("a"), finished("a", first))
        self.assertNotIn("PREVIOUS", visibleText(shown))
        self.tell(shown, received("b"))
        self.assertIn("PREVIOUS", visibleText(shown))
        self.tell(shown, running("b"))
        self.assertIn("PREVIOUS", visibleText(shown))
        numpy.testing.assert_array_equal(pixelsOf(shown.view.image), first["imageRGB.bmp"])
        self.tell(shown, finished("b", second))
        self.assertNotIn("PREVIOUS", visibleText(shown))
        numpy.testing.assert_array_equal(pixelsOf(shown.view.image), second["imageRGB.bmp"])

    def test_failedRunKeepsTheImageAsPrevious(self) -> None:
        shown = self.show(uc1_app.Uc1Window)
        first = outputsOf(10)
        self.tell(shown, received("a"), finished("a", first), received("b"), running("b"),
                  failed("b", "UC1 timed out."))
        self.assertIn("PREVIOUS", visibleText(shown))
        self.assertIn("UC1 timed out.", visibleText(shown))
        numpy.testing.assert_array_equal(pixelsOf(shown.view.image), first["imageRGB.bmp"])

    def test_cubeThatWasNotReceivedMarksTheImageAsPrevious(self) -> None:
        shown = self.show(uc1_app.Uc1Window)
        self.tell(shown, received("a"), running("a"), finished("a", outputsOf(10)),
                  notReceived("Missing bands: 3."))
        text = visibleText(shown)
        self.assertIn("PREVIOUS", text)
        self.assertIn("Missing bands: 3.", text)
        self.assertNotIn("Finished", text)
        # The origin is still that of the image.
        self.assertIn("simulated - a fixture", text)
        self.assertIn("Capture a", text)
        # The next whole cube ends it.
        self.tell(shown, received("b"))
        self.assertNotIn("Missing bands", visibleText(shown))
        self.tell(shown, running("b"), finished("b", outputsOf(20)))
        self.assertNotIn("PREVIOUS", visibleText(shown))

    def test_olderRunEndingAfterALostCubeIsPrevious(self) -> None:
        for outcome in (finished("a", outputsOf(10)), failed("a", "UC1 timed out.")):
            with self.subTest(kind=outcome.kind):
                shown = self.show(uc1_app.Uc1Window)
                self.tell(shown, received("z"), running("z"), finished("z", outputsOf(1)),
                          received("a"), running("a"), notReceived("Missing bands: 3."))
                self.assertIn("Computing UC1 on capture a", visibleText(shown))
                self.assertIn("Missing bands: 3.", visibleText(shown))
                self.tell(shown, outcome)
                self.assertIn("PREVIOUS", visibleText(shown))
                self.assertIn("Missing bands: 3.", visibleText(shown))
                self.assertNotIn("Finished", visibleText(shown))
                self.assertNotIn("Computing", visibleText(shown))

    def test_rerunOfOneCaptureIsAnotherRun(self) -> None:
        shown = self.show(uc1_app.Uc1Window)
        self.tell(shown, received("a"), running("a"))
        self.assertNotIn("waiting to run again", visibleText(shown))
        self.tell(shown, received("a", "rerun"))
        self.assertIn("It is waiting to run again", visibleText(shown))
        self.tell(shown, finished("a", outputsOf(10)))
        self.assertIn("PREVIOUS RUN of this capture", visibleText(shown))
        self.assertIn("Cube received: capture a", visibleText(shown))
        self.tell(shown, running("a", "rerun"))
        self.assertIn("Computing UC1 on capture a", visibleText(shown))
        self.assertNotIn("waiting to run again", visibleText(shown))
        self.tell(shown, failed("a", "UC1 timed out.", "rerun"))
        self.assertIn("PREVIOUS RUN of this capture", visibleText(shown))
        self.assertNotIn("not from the newest cube", visibleText(shown))
        self.assertIn("Failed on capture a: UC1 timed out.", visibleText(shown))
        # Another capture, or a lost cube, is another cube.
        for event in (received("b"), notReceived("Missing bands: 3.")):
            self.tell(shown, received("a", "again"), event)
            self.assertIn("PREVIOUS RESULT - not from the newest cube", visibleText(shown))
            self.assertNotIn("PREVIOUS RUN", visibleText(shown))

    def test_resultOfAnOlderCubeIsPrevious(self) -> None:
        shown = self.show(uc1_app.Uc1Window)
        self.tell(shown, received("a"), running("a"), received("b"))
        self.assertIn("A newer cube is waiting", visibleText(shown))
        self.tell(shown, finished("a", outputsOf(10)))
        self.assertIn("PREVIOUS", visibleText(shown))
        self.assertNotIn("Finished", visibleText(shown))

    def test_everyStateIsShownAsText(self) -> None:
        for windowType in (uc1_app.Uc1Window, uc2_app.Uc2Window):
            with self.subTest(windowType=windowType):
                shown = self.show(windowType)
                self.assertIn(NOTICE, visibleText(shown))
                self.assertIn("No distributor", visibleText(shown))
                self.assertIn(ADDRESS, visibleText(shown))
                self.assertIsNone(shown.view.image)
                self.tell(shown, worker.WorkerEvent(worker.EVENT_DISTRIBUTOR, connected=True))
                self.assertNotIn("No distributor", visibleText(shown))
                self.assertIn("Waiting for a cube", visibleText(shown))
                self.tell(shown, received("a"), running("a"))
                self.assertIn("Computing", visibleText(shown))
                outputs = outputsOf(1)
                if windowType is uc2_app.Uc2Window:
                    outputs = {"map.png": outputs["pca.bmp"]}
                self.tell(shown, finished("a", outputs))
                self.assertNotIn("Computing", visibleText(shown))
                self.assertIn("Finished in 2.7 s", visibleText(shown))
                self.assertIn("simulated - a fixture", visibleText(shown))
                self.tell(shown, received("b"), finished("b", outputs, "received", None))
                self.assertIn("received from the app", visibleText(shown))
                self.assertNotIn("simulated", visibleText(shown))
                self.assertIn(NOTICE, visibleText(shown))
                self.tell(shown, worker.WorkerEvent(worker.EVENT_DISTRIBUTOR, connected=False))
                self.assertIn("No distributor", visibleText(shown))
                self.tell(shown, worker.WorkerEvent(worker.EVENT_READER_ENDED, reason="It ended."))
                self.assertIn("It ended.", visibleText(shown))
                self.assertNotIn("trying again", visibleText(shown))


class AppMixin:
    """Runs a `WorkerApp` of the test case's process in the test's Qt loop."""

    def startApp(self, module, processClass, settings, windowType, processType):
        self.application = qtApplication(self)
        self.report = []
        arguments = argparse.Namespace(stop_on_stdin_close=False, duration=None)
        app = window.WorkerApp(arguments, processClass, settings, processType, "a test",
                               windowType)
        qtApplication(self, app, *app.runs)
        app.exitCodes = []
        app.done.connect(app.exitCodes.append)
        self.addCleanup(app.window.hide)
        self.addCleanup(app.process.stop)
        app.window.show()
        app.start()
        return app

    def pump(self, predicate, description: str, timeoutSec: float = support.WAIT_SEC) -> float:
        """Run Qt's loop until `predicate()`; returns the longest time it was held."""
        deadline = time.monotonic() + timeoutSec
        longest = 0.0
        while not predicate():
            self.assertLess(time.monotonic(), deadline, f"Timed out waiting for {description}")
            before = time.monotonic()
            self.application.processEvents()
            longest = max(longest, time.monotonic() - before)
            time.sleep(0.005)
        return longest


class Uc1AppTest(AppMixin, test_uc1.Uc1TestCase):

    def startUc1App(self, **settings):
        options = dict(distributorPort=self.sender.port, resultPort=0, buildRoot=self.buildRoot,
                       workRoot=self.workRoot)
        options.update(settings)
        return self.startApp(uc1_app, uc1.Uc1Process, uc1.Uc1Settings(**options),
                             uc1_app.Uc1Window, test_uc1.FakeUc1Process)

    def test_windowRespondsDuringARunAndItsStop(self) -> None:
        test_uc1.FakeUc1Process.environment.update(FAKE_UC1_MODE="sleep", FAKE_UC1_SLEEP="60")
        app = self.startUc1App()
        self.sendCube(test_uc1.cubeValues(31))
        self.pump(lambda: self.runs(), "the fake UC1 to start")
        self.pump(lambda: "Computing UC1" in visibleText(app.window), "the running status")
        end = time.monotonic() + 1.0
        held = self.pump(lambda: time.monotonic() > end, "a second of the run")
        self.assertLess(held, 0.5)
        ((pid, _folder),) = self.runs()
        # A stop that waits: the window goes on meanwhile.
        originalStop = app.process.stop

        def slowStop():
            time.sleep(1.5)
            return originalStop()

        app.process.stop = slowStop
        asked = time.monotonic()
        app.window.close()
        self.assertLess(time.monotonic() - asked, 0.5)
        self.assertTrue(app.window.isVisible())
        self.assertIn("Stopping UC1", visibleText(app.window))
        app.window.close()
        self.assertLess(self.pump(lambda: app.exitCodes, "the stop"), 0.5)
        self.assertEqual(app.exitCodes, [0])
        self.assertFalse(support.processAlive(int(pid)))
        self.assertFalse((self.buildRoot / test_uc1.LOCK).exists())
        self.assertFalse(any((self.workRoot / "received-from-app").glob("*")))

    def test_failedStartIsShown(self) -> None:
        owner = self.startUc1()
        taken = self.root / "build" / "another-root"
        aFile = self.root / "a-file"
        aFile.write_text("not a folder", encoding="ascii")
        lockIsAFolder = self.root / "build" / "lock-is-a-folder"
        (lockIsAFolder / worker.WORK_LOCK_NAME).mkdir(parents=True)
        cases = (
            (dict(), "Another UC1 process"),
            (dict(workRoot=taken, resultPort=owner.resultPort), str(owner.resultPort)),
            (dict(workRoot=taken, buildRoot=self.root / "none"), "build-uc1.ps1"),
            (dict(workRoot=aFile), f"The work root {aFile} cannot be used: "),
            (dict(workRoot=lockIsAFolder), f"The work root {lockIsAFolder} cannot be used: "),
            # An address kept for documentation: never this computer's, so nothing listens.
            (dict(workRoot=taken, listenHost="192.0.2.1"), "192.0.2.1:0 cannot be opened"),
            # Refused before any name is looked up.
            (dict(workRoot=taken, distributorHost="a" * 90), "the host is not a valid name"),
            (dict(workRoot=taken, distributorHost=""), "the host is empty"),
            (dict(workRoot=taken, distributorPort=65536), "127.0.0.1:65536 cannot be used: the port"),
            (dict(workRoot=taken, distributorPort=0), "127.0.0.1:0 cannot be used: the port"),
        )
        for settings, reason in cases:
            with self.subTest(reason=reason):
                app = self.startUc1App(**settings)
                self.assertIn("UC1 could not start", visibleText(app.window))
                self.assertIn(reason, visibleText(app.window))
                self.application.processEvents()
                self.assertTrue(app.window.isVisible())
                self.assertEqual(app.exitCodes, [])
                app.window.close()
                self.pump(lambda app=app: app.exitCodes, "the app to end")
                self.assertEqual(app.exitCodes, [1])

    def test_refusedCubeIsShown(self) -> None:
        app = self.startUc1App()
        self.sendCube(test_uc1.cubeValues(32))
        self.pump(lambda: "Finished" in visibleText(app.window), "the first result")
        self.assertNotIn("PREVIOUS", visibleText(app.window))
        self.sendCube(test_uc1.cubeValues(33, dtype=numpy.uint16))
        self.pump(lambda: "Failed" in visibleText(app.window), "the refusal")
        self.assertIn(test_uc1.workCube.RAW_REFUSAL, visibleText(app.window))
        self.assertIn("PREVIOUS", visibleText(app.window))

    def test_lostCubeIsShownUntilAWholeOneArrives(self) -> None:
        app = self.startUc1App()
        values = test_uc1.cubeValues(37)
        captureId, workId = self.sendCube(values)
        self.pump(lambda: "Finished" in visibleText(app.window), "the first result")
        lost = test_uc1.cubeValues(38)
        self.sender.send(*(support.packedBand(lost, band + 1) for band in range(test_uc1.BANDS)
                           if band + 1 != 3))
        self.pump(lambda: "Missing bands: 3." in visibleText(app.window), "the lost cube")
        self.assertIn("PREVIOUS", visibleText(app.window))
        self.assertNotIn("Finished", visibleText(app.window))
        self.assertIn(captureId, visibleText(app.window))
        # On a new connection the distributor offers its newest work again: if that is the
        # image's own, the image is current, and nothing runs.
        self.sender.disconnect()
        self.pump(lambda: "No distributor" in visibleText(app.window), "the disconnection")
        self.sendCube(values, captureId, workId)
        self.pump(lambda: "Finished" in visibleText(app.window), "the same work again")
        self.assertNotIn("PREVIOUS", visibleText(app.window))
        self.assertNotIn("Missing bands", visibleText(app.window))
        self.assertEqual(len(self.runs()), 1)

    def test_workIdOfAnotherCaptureIsNotAReplay(self) -> None:
        app = self.startUc1App()
        values = test_uc1.cubeValues(39)
        captureId, workId = self.sendCube(values)
        self.pump(lambda: "Finished" in visibleText(app.window), "the first result")
        other, _workId = self.sendCube(test_uc1.cubeValues(40), workId=workId)
        self.pump(lambda: "PREVIOUS RESULT" in visibleText(app.window), "the conflict")
        self.assertIn(f"A cube of capture {other} came with work ID {workId}, which is of "
                      f"capture {captureId}", visibleText(app.window))
        self.assertNotIn("Finished", visibleText(app.window))
        # The genuine replay is still one.
        self.sendCube(values, captureId, workId)
        self.pump(lambda: "Finished" in visibleText(app.window), "the replay")
        self.assertNotIn("PREVIOUS", visibleText(app.window))
        self.assertEqual(len(self.runs()), 1)

    def test_readerThatEndsByItselfIsShown(self) -> None:
        def fail(*_arguments):
            raise RuntimeError("a defect")

        # The socket's thread, and the thread that follows it.
        for name, ending in (("reader", "its thread stopped"), ("process", "a defect")):
            with self.subTest(name):
                hook = threading.excepthook
                threading.excepthook = lambda arguments: None
                self.addCleanup(setattr, threading, "excepthook", hook)
                app = self.startUc1App(workRoot=self.root / "build" / name)
                client = self.connect(app.process)
                self.pump(lambda app=app: "Waiting for a cube" in visibleText(app.window),
                          "the connection")
                if name == "reader":
                    app.process._reader._assembler.accept = fail
                    self.sender.send(support.packedBand(test_uc1.cubeValues(41), 1))
                else:
                    app.process._follow = fail
                self.pump(lambda app=app: "no longer reads the distributor"
                          in visibleText(app.window), "the reader's end")
                self.assertIn(ending, visibleText(app.window))
                self.assertNotIn("trying again", visibleText(app.window))
                client.waitFor(lambda c: any("no longer reads" in message.text
                                             for message in self.statuses(c)), "Slicer's status")
                app.window.close()
                self.pump(lambda app=app: app.exitCodes, "the app to end")
                self.assertEqual(app.exitCodes, [0])

    def test_onePollTellsWhatCameLastLast(self) -> None:
        """A poll gives the cube and what was lost apart; the window must end on the newest."""
        whole, lost = numpy.ones((3, 2, 2), numpy.float32), numpy.ones((3, 2, 2), numpy.float32)

        def bands(values, *numbers, **options):
            captureId = uuid.uuid4().hex
            cube = SimpleNamespace(dataOrigin="simulated", wavelengths=(), simulationDetail=None,
                                   senderCaptureId=None, calibrationDetail=None)
            return [support.packedBand(values, number, metadata=protocol.bandMetadata(
                cube, captureId, number - 1, captureId), **options) for number in numbers]

        complete, dropped = bands(whole, 1, 2, 3), bands(lost, 1, 3)
        refused = bands(lost, 1, deviceName="Other")
        # All its bands arrive, but there is no memory for it.
        noMemory = bands(numpy.ones((3, 2, 7), numpy.float32), 1, 2, 3)

        def allocate(count, lines, samples, dtype):
            if samples == 7:
                raise MemoryError()
            return worker.receivedCube.allocateNumpyCube(count, lines, samples, dtype)

        missing, device = "Missing bands: 2.", "an IMAGE from device 'Other'"
        status = bytearray(support.packString("a status", "Status", {}))
        status[-1] ^= 1  # Its CRC no longer matches.
        end = support.packString("the end", "Status", {})
        cases = {
            "drop, cube": (dropped + complete, worker.EVENT_RECEIVED),
            "cube, drop": (complete + dropped, worker.EVENT_NOT_RECEIVED, missing),
            "cube, drop, refusal": (complete + dropped + refused, worker.EVENT_NOT_RECEIVED,
                                    missing, device),
            "cube, refusal, drop": (complete + refused + dropped, worker.EVENT_NOT_RECEIVED,
                                    missing, device),
            "refusal, cube, drop": (refused + complete + dropped, worker.EVENT_NOT_RECEIVED,
                                    missing),
            "cube, refusal, cube, drop": (complete + refused + bands(whole, 1, 2, 3) + dropped,
                                          worker.EVENT_NOT_RECEIVED, missing),
            "cube, refusal, two drops": (complete + refused + dropped + bands(lost, 2, 3),
                                         worker.EVENT_NOT_RECEIVED, "Missing bands: 1.", device),
            "cube, refusal, drop, part of the next": (
                complete + refused + dropped + bands(lost, 1), worker.EVENT_NOT_RECEIVED,
                missing, device),
            # Its band 3 is not its last: the whole cube ended before the refusal.
            "cube, refusal, part of a longer one": (
                complete + refused + bands(numpy.ones((5, 2, 2), numpy.float32), 1, 2, 3),
                worker.EVENT_NOT_RECEIVED, device),
            "cube, refusal, no memory": (complete + refused + noMemory,
                                         worker.EVENT_NOT_RECEIVED, "MemoryError", device),
            "no memory, refusal, cube": (noMemory + refused + complete, worker.EVENT_RECEIVED),
            "last band dropped, cube": (bands(lost, 3) + complete, worker.EVENT_RECEIVED),
            "last band dropped, refusal, cube": (bands(lost, 3) + refused + complete,
                                                 worker.EVENT_RECEIVED),
            "drop, refusal, cube": (dropped + refused + complete, worker.EVENT_RECEIVED),
            "cube, drop, part of the next": (complete + dropped + bands(lost, 1),
                                             worker.EVENT_NOT_RECEIVED),
            "drop, cube, part of the next": (dropped + complete + bands(lost, 1),
                                             worker.EVENT_RECEIVED),
            "refusal, cube": (refused + complete, worker.EVENT_RECEIVED),
            "cube, refusal": (complete + refused, worker.EVENT_NOT_RECEIVED, device),
            "cube, refused status": (complete + [bytes(status)], worker.EVENT_RECEIVED),
            "two cubes": (complete + bands(whole, 1, 2, 3), worker.EVENT_RECEIVED),
        }
        for name, (messages, last, *reasons) in cases.items():
            with self.subTest(name):
                sender = support.RawSender()
                self.addCleanup(sender.close)
                events = []
                process = uc1.Uc1Process(
                    uc1.Uc1Settings(distributorPort=sender.port, buildRoot=self.buildRoot,
                                    workRoot=self.workRoot),
                    report=lambda text: None, onEvent=events.append)
                self.report = events
                # Only its reader runs, so that one poll finds everything.
                reader = process._reader
                reader._assembler._allocate = allocate
                reader.start()
                self.addCleanup(reader.stop)
                sender.send(*messages, end)
                self.waitUntil(lambda reader=reader: any(
                    message.text == "the end" for message in list(reader._messages)), "the end")
                process._follow(reader.poll())
                self.assertEqual(events[-1].kind, last, [event.kind for event in events])
                self.assertEqual(sum(event.kind == worker.EVENT_RECEIVED for event in events), 1)
                for reason in reasons:
                    self.assertIn(reason, events[-1].reason)
                if last == worker.EVENT_NOT_RECEIVED and device not in reasons:
                    self.assertNotIn(device, events[-1].reason)

    def test_closedStandardInputClosesTheApp(self) -> None:
        environment = dict(os.environ, FAKE_UC1_MODE="sleep", FAKE_UC1_SLEEP="60",
                           FAKE_UC1_LOG=str(self.log), PYTHONUNBUFFERED="1")
        process = subprocess.Popen(
            [sys.executable, str(test_uc1.FAKE_UC1), "--uc1-app", "--distributor-port",
             str(self.sender.port), "--result-port", "0", "--build-root", str(self.buildRoot),
             "--work-root", str(self.workRoot), "--stop-on-stdin-close"],
            cwd=support.PROCESSING_ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, env=environment)
        self.addCleanup(process.stdout.close)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        self.report = lines = []
        reader = threading.Thread(target=lambda: lines.extend(process.stdout), daemon=True)
        reader.start()
        self.sendCube(test_uc1.cubeValues(34))
        self.waitUntil(lambda: self.runs(), "the fake UC1 to start")
        ((pid, _folder),) = self.runs()
        process.stdin.close()
        code = process.wait(30)
        reader.join(10)
        text = "".join(lines)
        self.assertEqual(code, 0, text)
        self.assertIn("[uc1] Standard input closed: stopping.", text)
        self.assertIn("[uc1] stopped.", text)
        self.assertFalse(support.processAlive(int(pid)))
        self.assertFalse((self.buildRoot / test_uc1.LOCK).exists())
        self.assertFalse(any((self.workRoot / "received-from-app").glob("*")))


class BothAppsTest(AppMixin, test_uc1.Uc1TestCase):

    def setUp(self) -> None:
        super().setUp()
        self.other = test_uc2.Uc2TestCase()
        self.other.setUp()
        self.addCleanup(self.other.doCleanups)

    def test_oneCubeReachesBothWindowsAndSlicer(self) -> None:
        """One capture, offered to each app by its own sender, as the distributor does."""
        uc1App = self.startApp(
            uc1_app, uc1.Uc1Process,
            uc1.Uc1Settings(distributorPort=self.sender.port, resultPort=0,
                            buildRoot=self.buildRoot, workRoot=self.workRoot),
            uc1_app.Uc1Window, test_uc1.FakeUc1Process)
        uc2App = self.startApp(
            uc2_app, uc2.Uc2Process,
            uc2.Uc2Settings(distributorPort=self.other.sender.port, resultPort=0,
                            buildRoot=self.other.buildRoot, workRoot=self.other.workRoot),
            uc2_app.Uc2Window, test_uc2.FakeUc2Process)
        slicer1, slicer2 = self.connect(uc1App.process), self.other.connect(uc2App.process)
        values = test_uc1.cubeValues(35)
        captureId, _workId = self.sendCube(values)
        self.other.sendCube(values, captureId)
        self.pump(lambda: all("Finished" in visibleText(app.window) for app in (uc1App, uc2App)),
                  "both results")
        expected = dict(zip(test_uc1.OUTPUT_FILES, test_uc1.expectedImages(values), strict=True))
        for name, fileName in SELECTOR.items():
            uc1App.window.selector.setCurrentText(name)
            numpy.testing.assert_array_equal(pixelsOf(uc1App.window.view.image),
                                             expected[fileName])
        numpy.testing.assert_array_equal(pixelsOf(uc2App.window.view.image),
                                         test_uc2.expectedMap(values))
        for app in (uc1App, uc2App):
            self.assertIn(captureId, visibleText(app.window))
            self.assertIn("simulated - placeholder test fixture", visibleText(app.window))
        # Slicer receives the same, and choosing an image started nothing.
        slicer1.waitFor(lambda c: len(self.images(c)) == 5, "UC1's images in Slicer")
        slicer2.waitFor(lambda c: len(self.other.maps(c)) == 1, "UC2's map in Slicer")
        self.assertWholeResult(self.images(slicer1), values, captureId)
        self.assertEqual((len(self.runs()), len(self.other.runs())), (1, 1))


class WithoutPySide6Test(unittest.TestCase):

    def test_processesRunWithoutPySide6(self) -> None:
        for name in ("uc1", "uc2"):
            with self.subTest(name=name):
                script = (
                    "import sys, tempfile; sys.modules['PySide6'] = None\n"
                    f"from stratum_processing import {name} as module\n"
                    "sys.exit(module.main(['--distributor-port', '1', '--result-port', '0',"
                    " '--work-root', tempfile.mkdtemp(), '--duration', '0.2']))")
                done = subprocess.run([sys.executable, "-c", script], cwd=support.PROCESSING_ROOT,
                                      capture_output=True, text=True, timeout=60)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f"[{name}] stopped.", done.stdout)


SESSION_SHELL = shutil.which("pwsh") or shutil.which("powershell")


@unittest.skipUnless(os.name == "nt" and SESSION_SHELL, "needs Windows PowerShell or pwsh")
class SessionTest(test_uc1.Uc1TestCase):

    def test_sessionGoesOnAfterAnAppIsClosed(self) -> None:
        """The UC2 app ends by itself with code 0, as when its window is closed; UC1 goes on."""
        ports = [support.freeBasePort(), support.freeBasePort()]
        uc2Source = self.root / "build" / "uc2" / "source"
        uc2Source.mkdir(parents=True)
        (uc2Source / "uc2_bvmap.exe").write_bytes(b"")

        def listed(*items) -> str:
            return ",".join("'" + str(item).replace("'", "''") + "'" for item in items)

        def app(number: int, port: int, *options) -> str:
            build = self.buildRoot if number == 1 else self.root / "build" / "uc2"
            return listed(str(Path("tests") / f"fake_uc{number}.py"), f"--uc{number}-app",
                          "--distributor-port", port, "--result-port", 0, "--build-root", build,
                          "--work-root", self.root / "build" / f"uc{number}-process", *options)

        command = (f"& {listed(test_uc1.SESSION_SCRIPT)} -RealApp -AppPort {self.sender.port} "
                   f"-DistributorArguments "
                   f"{listed('--slicer-port', 0, '--uc1-port', ports[0], '--uc2-port', ports[1])} "
                   f"-Uc1Command {app(1, ports[0])} "
                   f"-Uc2Command {app(2, ports[1], '--duration', 1)}; exit $LASTEXITCODE")
        environment = dict(os.environ, FAKE_UC1_LOG=str(self.log), PYTHONUNBUFFERED="1")
        session = subprocess.Popen(
            [SESSION_SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
            cwd=support.REPOSITORY_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, env=environment)
        self.report = lines = []
        reader = threading.Thread(target=lambda: lines.extend(session.stdout), daemon=True)
        reader.start()
        try:
            self.waitUntil(lambda: any("The uc2 was closed" in line for line in list(lines)),
                           "the UC2 app to end")
            self.sender.send(*(support.packedBand(test_uc1.cubeValues(36), band + 1)
                               for band in range(test_uc1.BANDS)))
            self.waitUntil(lambda: any("UC1 finished on capture" in line for line in list(lines)),
                           "UC1's result after UC2 was closed")
            self.assertIsNone(session.poll())
            (distributor,) = {match.group(1) for match in (
                re.search(r"Started the distributor, PID (\d+)", line) for line in list(lines))
                if match}
            subprocess.run(["taskkill", "/PID", distributor, "/T", "/F"], capture_output=True)
            session.wait(60)
        finally:
            if session.poll() is None:
                subprocess.run(["taskkill", "/PID", str(session.pid), "/T", "/F"],
                               capture_output=True)
                session.wait(30)
            reader.join(10)
            session.stdout.close()
        text = "".join(lines)
        self.assertNotIn("WARNING", text)
        self.assertNotIn("reclaiming", text)
        self.assertIn("[session] The uc1 stopped by itself with exit code 0.", text)
        self.assertFalse((self.buildRoot / test_uc1.LOCK).exists(), text)


if __name__ == "__main__":
    unittest.main()
