"""The window of the UC1 and UC2 apps (SLIA-057): the only module that needs PySide6.

`runApp` takes the place of `worker.runCommandLine`: the same process, options
and closing lines, with a window meanwhile. The process works on its own
threads and tells the window what happens as `WorkerEvent`s, through a queued
signal, so only Qt's thread touches the window. Its stop, which can wait up to
`worker.STOP_WAIT_SEC`, runs on a thread of its own.

An image is current only while its work ID is that of the newest cube, and a cube
that was refused or dropped on the way counts too. Otherwise it is marked as
previous, above the image: nothing is drawn over it.

`uc1_app.py` and `uc2_app.py` give each app's own window.

Prototype software, not clinically validated. Nothing here imports `slicer`.
"""

from __future__ import annotations

import re
import threading

import numpy
from PySide6.QtCore import QObject, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import protocol, worker

NOTICE = "Prototype only - not clinically validated"
PREVIOUS_TEXT = "PREVIOUS RESULT - not from the newest cube"
PREVIOUS_RUN_TEXT = "PREVIOUS RUN of this capture"
ORIGIN_TEXTS = {"simulated": "simulated", protocol.RECEIVED_ORIGIN: "received from the app"}
STOP_POLL_MS = 100
OPENING_SIZE = QSize(760, 900)
BACKGROUND = QColor(32, 32, 32)
# The most of one text that is always on screen; a longer one is whole in the details.
BRIEF_LENGTH = 120
# The most the details take from the image; beyond it they scroll.
DETAILS_HEIGHT = 96
# Longer than a contract ID, which stays whole.
LONG_WORD = re.compile(r"\S{33,}")
ZERO_WIDTH_SPACE = "\u200b"


def brief(text: str) -> str:
    """The text on one line, cut if it is long."""
    line = " ".join(text.split())
    return line if len(line) <= BRIEF_LENGTH else line[:BRIEF_LENGTH - 3] + "..."


class TextLabel(QLabel):
    """Plain text that also wraps inside a long word, such as a path, which a QLabel does not.

    `text` gives the text as it was set, without the places to wrap.
    """

    def __init__(self, text: str) -> None:
        super().__init__()
        # The sender's detail and the reasons are text, never markup.
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setText(text)

    def setText(self, text: str) -> None:
        self._text = text
        super().setText(LONG_WORD.sub(lambda word: ZERO_WIDTH_SPACE.join(word.group()), text))

    def text(self) -> str:
        return self._text


class ImageView(QWidget):
    """One image as large as fits, in its proportions, top row at the top.

    Scaled to the nearest pixel: every colour on screen is one the algorithm wrote.
    """

    def __init__(self) -> None:
        super().__init__()
        self.image: QImage | None = None
        self.setMinimumSize(320, 160)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def setPixels(self, pixels) -> None:
        """Show (lines, samples, 3) uint8 RGB, top row first."""
        values = numpy.ascontiguousarray(pixels, dtype=numpy.uint8)
        lines, samples = values.shape[:2]
        # Copied: a QImage does not keep the memory it is given alive.
        self.image = QImage(values.data, samples, lines, 3 * samples,
                            QImage.Format.Format_RGB888).copy()
        self.update()

    def imageRect(self) -> QRect:
        """Where the image is drawn."""
        size = self.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        return QRect((self.width() - size.width()) // 2, (self.height() - size.height()) // 2,
                     size.width(), size.height())

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), BACKGROUND)
        if self.image is not None:
            painter.drawImage(self.imageRect(), self.image)
        painter.end()


class DetailsArea(QScrollArea):
    """The texts too long for the lines above it, whole. Hidden when there are none."""

    def __init__(self, label: TextLabel) -> None:
        super().__init__()
        self._label = label
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(label)
        self.setWidget(content)

    def setTexts(self, texts: list[str]) -> None:
        text = "\n".join(texts)
        if text != self._label.text():
            self._label.setText(text)
            self.verticalScrollBar().setValue(0)
        self.setVisible(bool(texts))
        # The area does not see that its label's text changed.
        self.updateGeometry()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return min(self.widget().layout().totalHeightForWidth(width), DETAILS_HEIGHT)


class WorkerWindow(QWidget):
    """What both apps show: the notice, the image with its marks, its origin and the status.

    Only the details scroll. The rest is always on screen, so its texts are cut
    to `BRIEF_LENGTH` and the window is never lower than they need.
    """

    TITLE = ""
    closeRequested = Signal()

    def __init__(self, name: str, address: str) -> None:
        super().__init__()
        self._name = name
        self._address = address
        self._connected = False
        # The run in progress, and the cube waiting for its run: their events.
        self._computing: worker.WorkerEvent | None = None
        self._waiting: worker.WorkerEvent | None = None
        # The newest cube's work and capture ID, or None and why it was not received.
        self._newestWork: str | None = None
        self._newestCapture: str | None = None
        self._notReceived = ""
        # Why no cube can come any more, once that is so.
        self._readerProblem = ""
        # The work ID of the last run that ended, and how it ended.
        self._ended: tuple | None = None
        # The run on screen: its `finished` event.
        self._shown: worker.WorkerEvent | None = None
        self._fixedStatus: str | None = None

        self.setWindowTitle(f"{name} - {self.TITLE}")
        self.notice = self._label(NOTICE, "font-weight: bold;")
        self.previousMark = self._label(
            PREVIOUS_TEXT, "font-weight: bold; color: black; background: #ffb000; padding: 4px;")
        # Its place is kept, so the image does not move when it appears.
        policy = self.previousMark.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.previousMark.setSizePolicy(policy)
        self.previousMark.hide()
        self.view = ImageView()
        self.origin = self._label("")
        self.status = self._label("")
        layout = QVBoxLayout(self)
        layout.addWidget(self.notice)
        self._addControls(layout)
        layout.addWidget(self.previousMark)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.origin)
        layout.addWidget(self.status)
        self.details = self._label("")
        self.detailsArea = DetailsArea(self.details)
        layout.addWidget(self.detailsArea)
        self.setStatus("Starting.")
        # Qt's own choice leaves the image little room.
        self.resize(OPENING_SIZE.boundedTo(self.screen().availableSize() * 0.9))

    @staticmethod
    def _label(text: str, style: str = "") -> QLabel:
        label = TextLabel(text)
        label.setStyleSheet(style)
        return label

    def _addControls(self, layout) -> None:
        """An app's own controls, above the image. None by default."""

    def _pixels(self, outputs: dict):
        """The image to show of one run's."""
        (pixels,) = outputs.values()
        return pixels

    def setStatus(self, text: str) -> None:
        """Show this status from now on, whatever the process tells."""
        self._fixedStatus = text
        self._refresh()

    def showStarted(self) -> None:
        self._fixedStatus = None
        self._refresh()

    def apply(self, event: worker.WorkerEvent) -> None:
        """Follow one event of the process. Events come in the order they happened."""
        if event.kind == worker.EVENT_DISTRIBUTOR:
            self._connected = event.connected
        elif event.kind == worker.EVENT_RECEIVED:
            self._setNewest(event)
            self._waiting = event
        elif event.kind in (worker.EVENT_OFFERED_AGAIN, worker.EVENT_NOT_RECEIVED):
            self._setNewest(event)
        elif event.kind == worker.EVENT_READER_ENDED:
            self._readerProblem = event.reason
        elif event.kind == protocol.STATE_RUNNING:
            self._computing = event
            self._stopWaiting(event)
        else:
            self._applyOutcome(event)
        self._refresh()

    def _setNewest(self, event: worker.WorkerEvent) -> None:
        # A cube that was not received has a reason and no IDs.
        self._newestWork, self._newestCapture = event.workId, event.captureId
        self._notReceived = event.reason

    def _stopWaiting(self, event: worker.WorkerEvent) -> None:
        # By work ID: a rerun has the capture ID of the run before it.
        if self._waiting is not None and self._waiting.workId == event.workId:
            self._waiting = None

    def _applyOutcome(self, event: worker.WorkerEvent) -> None:
        self._computing = None
        self._stopWaiting(event)
        if event.kind == protocol.STATE_FINISHED:
            self._shown = event
            self.showImage()
            outcome = f"Finished in {event.seconds:.1f} s: capture {event.captureId}."
        else:
            outcome = f"Failed on capture {event.captureId}: {event.reason}"
        self._ended = (event.workId, outcome)

    def _statusLines(self) -> list[str]:
        if self._fixedStatus is not None:
            return [self._fixedStatus]
        lines = []
        if self._computing is not None:
            captureId, newer = self._computing.captureId, ""
            if self._waiting is not None:
                newer = (" It is waiting to run again." if self._waiting.captureId == captureId
                         else " A newer cube is waiting.")
            lines.append(f"Computing {self._name} on capture {captureId}.{newer}")
        elif self._waiting is not None:
            lines.append(f"Cube received: capture {self._waiting.captureId}.")
        elif self._ended is not None and self._ended[0] == self._newestWork:
            lines.append(self._ended[1])
        if self._notReceived:
            lines.extend(self._notReceived.split("\n"))
        if self._readerProblem:
            lines.append(self._readerProblem)
        elif not self._connected:
            lines.append(f"No distributor: nothing answers at {self._address}; trying again.")
        elif self._computing is None and self._waiting is None:
            lines.append(f"Waiting for a cube from the distributor at {self._address}.")
        return lines

    def _refresh(self) -> None:
        lines = self._statusLines()
        self.status.setText("\n".join(map(brief, lines)))
        shown = self._shown
        self.previousMark.setVisible(shown is not None and shown.workId != self._newestWork)
        if shown is not None:
            self.previousMark.setText(PREVIOUS_RUN_TEXT if shown.captureId == self._newestCapture
                                      else PREVIOUS_TEXT)
            detail = f" - {shown.detail}" if shown.detail else ""
            origin = f"Data: {ORIGIN_TEXTS.get(shown.origin, shown.origin)}{detail}"
            self.origin.setText(f"{brief(origin)}\nCapture {shown.captureId}")
            lines.append(origin)
        self.detailsArea.setTexts([line for line in lines if brief(line) != line])
        self._keepTextsOnScreen()

    def _keepTextsOnScreen(self) -> None:
        # Qt's own minimum does not count the lines a text wraps into.
        self.setMinimumHeight(self.layout().minimumHeightForWidth(self.width()))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._keepTextsOnScreen()

    def showImage(self) -> None:
        if self._shown is not None:
            self.view.setPixels(self._pixels(self._shown.outputs))

    def closeEvent(self, event) -> None:
        # The app closes it once the process has stopped.
        event.ignore()
        self.closeRequested.emit()


class WorkerApp(QObject):
    """One worker process and its window, from the start to the stop."""

    # From the process's threads, and from the thread that stops it.
    _event = Signal(object)
    _stopEnded = Signal(bool)
    # The exit code, once everything has stopped.
    done = Signal(int)

    def __init__(self, arguments, processClass, settings: worker.WorkerSettings, processType,
                 readyText: str, windowType) -> None:
        super().__init__()
        self._arguments = arguments
        self._settings = settings
        self._readyText = readyText
        self._processClass = processClass
        self._started = False
        self._stopping = False
        self._stopRequests: worker.StopRequests | None = None
        queued = Qt.ConnectionType.QueuedConnection
        self._event.connect(self._onEvent, queued)
        self._stopEnded.connect(self._onStopEnded, queued)
        self.process = processClass(settings, report=print, processType=processType,
                                    onEvent=self._event.emit)
        self.window = windowType(processClass.NAME,
                                 f"{settings.distributorHost}:{settings.distributorPort}")
        self.window.closeRequested.connect(self.requestStop)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._pollStopRequests)

    def start(self) -> None:
        """Start the process, or show why it cannot; the window then stays until closed."""
        worker.printPrototypeNotice(self._processClass)
        refusal = self.process.buildRefusal()
        if refusal is None:
            try:
                self.process.start()
                self._started = True
            except worker.START_REFUSALS as error:
                refusal = str(error)
        self._stopRequests = worker.StopRequests(self._arguments, self._processClass.NAME)
        self._timer.start(STOP_POLL_MS)
        if refusal is None:
            self.window.showStarted()
            worker.printReady(self._settings, self._readyText)
        else:
            print(f"ERROR: {refusal}")
            self.window.setStatus(f"{self._processClass.NAME} could not start: {refusal}")

    def _onEvent(self, event: worker.WorkerEvent) -> None:
        self.window.apply(event)

    def _pollStopRequests(self) -> None:
        # Also what lets Python handle Ctrl+C while Qt waits.
        if self._stopRequests.requested:
            if self._stopRequests.stdinClosed:
                print(worker.STDIN_STOP_LINE)
            self.requestStop()

    def requestStop(self) -> None:
        """Stop the process as Ctrl+C does, without holding the window. Once."""
        if self._stopping:
            return
        self._stopping = True
        self._timer.stop()
        if not self._started:
            self._finish(1)
            return
        self.window.setStatus(f"Stopping {self._processClass.NAME}.")
        threading.Thread(target=self._stop, name="stop").start()

    def _stop(self) -> None:
        ended = False
        try:
            ended = self.process.stop()
        finally:
            self._stopEnded.emit(ended)

    def _onStopEnded(self, ended: bool) -> None:
        self._finish(worker.printStopped(self._processClass, ended))

    def _finish(self, exitCode: int) -> None:
        if self._stopRequests is not None:
            self._stopRequests.restore()
        self.done.emit(exitCode)


def runApp(arguments, processClass, settings: worker.WorkerSettings, reclaim, processType,
           readyText: str, *, windowType) -> int:
    """As `worker.runCommandLine`, with a window of `windowType` until it is asked to stop."""
    if arguments.reclaim_build_lock:
        return worker.reclaimBuildLock(arguments, processClass, reclaim)
    application = QApplication([processClass.NAME])
    app = WorkerApp(arguments, processClass, settings, processType, readyText, windowType)
    # Not `quit`, which asks the window first, and the window refuses.
    app.done.connect(application.exit, Qt.ConnectionType.QueuedConnection)
    app.window.show()
    app.start()
    return application.exec()
