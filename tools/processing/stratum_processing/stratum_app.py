"""The combined window (SLIA-058): the live view, UC1 and UC2 beside each other, outside Slicer.

It runs the UC1 process and the UC2 process in one program, each as its own app
does, with its own ports, build lock and work folder, and reads the live view
from the relay (`live_relay.py`, ADR-0009) and from nothing else. Run it from tools/processing:

    ..\\..\\.venv\\Scripts\\python.exe -m stratum_processing.stratum_app

Closing the window stops UC1 and UC2 as Ctrl+C does. With `--reclaim-build-lock`
it runs nothing, and does for both builds what the UC1 process does for its own.

Prototype software, not clinically validated. Nothing here imports `slicer`.
"""

from __future__ import annotations

import argparse
import functools
import threading
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QHBoxLayout, QVBoxLayout, QWidget

from . import protocol, uc1, uc1_app, uc2, uc2_app, window, worker
from .child_process import PopenProcess
from .live_view import LiveClient, readFrame
from .shared import receivedCube, uc1Run

PREFIX = "[stratum]"
TITLE = "STRATUM - Live view, UC1 and UC2"
NOT_LIVE_TEXT = "NOT LIVE - no longer updated"
LIVE_POLL_MS = 200
OPENING_SIZE = QSize(1500, 800)
# Three panels fit on a small screen.
PANEL_WIDTH = 220


class LivePanel(window.Panel):
    """The app's colour camera. A picture that is not being updated is marked as not live.

    Live is only a picture of the connection there is now: after a new one the last
    picture stays marked until the next arrives. With `error`, why the relay could not
    start, nothing is read.
    """

    # From the reader's thread: there is something to take.
    _changed = Signal()

    def __init__(self, host: str, port: int, *, token: str = protocol.NO_LIVE_TOKEN,
                 error: str = "", report=print) -> None:
        super().__init__("Live view", NOT_LIVE_TEXT)
        self._address = f"{host}:{port}"
        self._error = error
        self._report = report
        self._reported: str | None = None
        self._lock = threading.Lock()
        # The newest message not shown yet, when it began to arrive and on which connection.
        self._newest: tuple | None = None
        # The number of the connection there is now, or None and why there is none.
        self._connection: int | None = None
        self._connectionCount = 0
        self._lostReason = ""
        self._frame = None
        self._frameConnection = 0
        self._frameTime = 0.0
        self._frameClock = ""
        self._problem = ""
        self._stopped = False
        self._changed.connect(self._take, Qt.ConnectionType.QueuedConnection)
        self.client = LiveClient(host, port, onImage=self._onImage, onState=self._onState,
                                 relayToken=token)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self.refresh()

    def start(self) -> None:
        if self._error:
            self._report(self._connectionText())
        else:
            self.client.start()
        self._timer.start(LIVE_POLL_MS)

    def stop(self) -> None:
        self._stopped = True
        self._timer.stop()
        self.client.requestStop()
        self.refresh()

    def _onImage(self, message, begun: float) -> None:
        with self._lock:
            waiting, self._newest = self._newest, (
                message, begun, self._connection)
        if waiting is None:
            self._changed.emit()

    def _onState(self, connected: bool, reason: str) -> None:
        with self._lock:
            # A frame of the connection before is not shown any more.
            self._newest = None
            if connected:
                self._connectionCount += 1
            self._connection = self._connectionCount if connected else None
            self._lostReason = reason
        text = self._connectionText()
        if text != self._reported:
            self._reported = text
            self._report(text)
        self._changed.emit()

    def _connectionText(self) -> str:
        if self._error:
            return f"No live view: its relay could not start. {self._error}"
        if self._connection is not None:
            return f"Reading the live view from {self._address}."
        if self._lostReason:
            return f"No live view from {self._address}: {self._lostReason}; trying again."
        return f"No live view: nothing answers at {self._address}; trying again."

    def _take(self) -> None:
        with self._lock:
            newest, self._newest = self._newest, None
        if newest is not None and not self._stopped:
            message, begun, connection = newest
            try:
                frame = readFrame(message)
            except receivedCube.RefusedMessage as refusal:
                self._problem = f"A frame was refused: {refusal}."
            else:
                self._problem = ""
                self._frame, self._frameTime = frame, begun
                self._frameConnection = connection
                self._frameClock = datetime.now().strftime("%H:%M:%S")
                self.view.setPixels(frame.pixels)
        self.refresh()

    def refresh(self) -> None:
        """Say how things are now: a picture gets old without any event."""
        frame = self._frame
        live = (frame is not None and self._frameConnection == self._connection
                and not self._stopped
                and time.monotonic() - self._frameTime < protocol.LIVE_SEC)
        self.mark.setVisible(frame is not None and not live)
        status = [self._problem] if self._problem else []
        if self._stopped:
            status.append("Stopping the live view.")
        elif self._connection is None:
            status.append(self._connectionText())
        elif live:
            status.append("Live.")
        else:
            status.append("Waiting for a picture from the app.")
        if frame is not None and not live:
            status.append(f"The last picture arrived at {self._frameClock}.")
        self._showTexts(status, [] if frame is None
                        else [window.originText(frame.origin, frame.detail)])


class StratumWindow(QWidget):
    """The notice above three panels: the live view, UC1 and UC2."""

    closeRequested = Signal()

    def __init__(self, live: LivePanel, uc1Panel, uc2Panel) -> None:
        super().__init__()
        self.live, self.uc1, self.uc2 = live, uc1Panel, uc2Panel
        self.setWindowTitle(TITLE)
        self.notice = window.textLabel(window.NOTICE, "font-weight: bold;")
        layout = QVBoxLayout(self)
        layout.addWidget(self.notice)
        row = QHBoxLayout()
        for panel in (live, uc1Panel, uc2Panel):
            panel.view.setMinimumWidth(PANEL_WIDTH)
            row.addWidget(panel, 1)
        layout.addLayout(row, 1)
        self.resize(OPENING_SIZE.boundedTo(self.screen().availableSize() * 0.9))

    def closeEvent(self, event) -> None:
        # The app closes it once both processes have stopped.
        event.ignore()
        self.closeRequested.emit()


class StratumApp(window.WindowApp):
    """The combined window, its two processes and its live view."""

    def __init__(self, arguments, uc1Settings: uc1.Uc1Settings, uc2Settings: uc2.Uc2Settings,
                 processTypes=(PopenProcess, PopenProcess)) -> None:
        runs = []
        for processClass, settings, panelType, processType in (
                (uc1.Uc1Process, uc1Settings, uc1_app.Uc1Window, processTypes[0]),
                (uc2.Uc2Process, uc2Settings, uc2_app.Uc2Window, processTypes[1])):
            name = processClass.NAME
            panel = panelType(name, f"{settings.distributorHost}:{settings.distributorPort}",
                              embedded=True)
            runs.append(window.WorkerRun(
                processClass, settings, processType, f"{name} build {settings.buildRoot}", panel,
                functools.partial(print, f"[{name.lower()}]")))
        self.live = LivePanel(arguments.live_host, arguments.live_port,
                              token=arguments.live_token, error=arguments.live_error)
        super().__init__(arguments, "STRATUM",
                         StratumWindow(self.live, *(run.panel for run in runs)), runs)

    def start(self) -> None:
        self.live.start()
        super().start()

    def requestStop(self) -> None:
        self.live.stop()
        super().requestStop()

    def run(self, application: QApplication) -> int:
        exitCode = super().run(application)
        # Its thread signals the panel, so it ends before the panel does.
        self.live.client.stop()
        return exitCode


def _parseArguments(argv):
    defaults = {"uc1": uc1.Uc1Settings(), "uc2": uc2.Uc2Settings()}
    parser = argparse.ArgumentParser(
        prog="python -m stratum_processing.stratum_app",
        description="One window with the live view, UC1 and UC2. It runs the UC1 and the UC2 "
                    "process, which also serve their results to Slicer.")
    parser.add_argument("--live-host", default=protocol.DEFAULT_HOST,
                        help="host of the LiveView relay (default: %(default)s)")
    parser.add_argument("--live-port", type=int, default=protocol.LIVE_WINDOW_PORT,
                        help="the relay's port for this window (default: %(default)s)")
    parser.add_argument("--live-token", default=protocol.NO_LIVE_TOKEN,
                        help="the token of the relay to read, as its --token: no other sender is "
                             "shown")
    parser.add_argument("--live-error", default="",
                        help="why the relay could not start: shown in place of a live view")
    parser.add_argument("--distributor-host", default=protocol.DEFAULT_HOST,
                        help="host of the distributor (default: %(default)s)")
    parser.add_argument("--listen-host", default=protocol.DEFAULT_HOST,
                        help="address the result ports listen on (default: %(default)s)")
    for label, settings in defaults.items():
        name = label.upper()
        parser.add_argument(f"--{label}-distributor-port", type=int,
                            default=settings.distributorPort,
                            help=f"the distributor's {name} port (default: %(default)s)")
        parser.add_argument(f"--{label}-result-port", type=int, default=settings.resultPort,
                            help=f"the port Slicer reads {name}'s results on "
                                 "(default: %(default)s)")
        parser.add_argument(f"--{label}-build-root", type=Path, default=settings.buildRoot,
                            help=f"the staged {name} build")
        parser.add_argument(f"--{label}-work-root", type=Path, default=settings.workRoot,
                            help=f"where each cube is written for {name}")
    parser.add_argument("--duration", type=float, default=None,
                        help="stop after this many seconds (default: until it is closed)")
    parser.add_argument("--stop-on-stdin-close", action="store_true",
                        help="also stop when standard input closes: how the session stops it")
    parser.add_argument("--reclaim-build-lock", action="store_true",
                        help="run nothing: delete the build locks killed runs left, if neither "
                             "their owners nor any program of the builds still run")
    parser.add_argument("--lock-owner", type=int, action="append", default=None, metavar="PID",
                        help="with --reclaim-build-lock: reclaim only locks held by one of these "
                             "process IDs (repeat it)")
    return parser.parse_args(argv)


def main(argv=None, processTypes=(PopenProcess, PopenProcess)) -> int:
    worker.prefixOutput(PREFIX, uc1.PREFIX, uc2.PREFIX)
    arguments = _parseArguments(argv)

    def settingsOf(settingsType, label: str):
        def option(name: str):
            return getattr(arguments, f"{label}_{name}")
        return settingsType(
            distributorHost=arguments.distributor_host, distributorPort=option("distributor_port"),
            listenHost=arguments.listen_host, resultPort=option("result_port"),
            buildRoot=option("build_root"), workRoot=option("work_root"))

    if arguments.reclaim_build_lock:
        codes = []
        for processClass, root in ((uc1.Uc1Process, arguments.uc1_build_root),
                                   (uc2.Uc2Process, arguments.uc2_build_root)):
            done, why = uc1Run.reclaimLock(processClass.BUILD_TYPE(root), arguments.lock_owner)
            print(f"[{processClass.NAME.lower()}] {why}")
            codes.append(0 if done else 1)
        return max(codes)
    application = QApplication(["STRATUM"])
    return StratumApp(arguments, settingsOf(uc1.Uc1Settings, "uc1"),
                      settingsOf(uc2.Uc2Settings, "uc2"), processTypes).run(application)


if __name__ == "__main__":
    raise SystemExit(main())
