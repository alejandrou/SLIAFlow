"""The combined window and the start commands' session (SLIA-058 acceptance criteria).

As test_windows.py: Qt offscreen, the fake UC1 and UC2 programs, 127.0.0.1, and
placeholder fixtures standing for no imagery.
"""

from __future__ import annotations

import argparse
import io
import os
import re
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QPoint, QRect  # noqa: E402

from stratum_processing import (  # noqa: E402
    live_relay,
    protocol,
    stratum_app,
    uc1,
    uc1_app,
    uc2,
    uc2_app,
    worker,
)

from . import support, test_live_relay, test_uc1, test_uc2, test_windows  # noqa: E402

pixelsOf, visibleText = test_windows.pixelsOf, test_windows.visibleText
received, finished, failed = test_windows.received, test_windows.finished, test_windows.failed
START_COMMANDS = {"uc1_start.cmd": "uc1", "uc2_start.cmd": "uc2", "stratum_start.cmd": "stratum"}


class LivePanelTest(unittest.TestCase):

    def setUp(self) -> None:
        self.application = test_windows.qtApplication(self)
        self.panel = stratum_app.LivePanel("127.0.0.1", 1, report=lambda text: None)
        self.panel.show()
        self.addCleanup(self.panel.hide)

    def test_onlyAPictureBeingUpdatedIsLive(self) -> None:
        panel = self.panel
        self.assertIn("No live view: nothing answers at 127.0.0.1:1", visibleText(panel))
        self.assertNotIn("NOT LIVE", visibleText(panel))  # There is no picture to mark.
        panel._onState(True, "")
        self.assertIn("Waiting for a picture", visibleText(panel))
        panel._onImage(test_live_relay.frameMessage(3), time.monotonic())
        self.assertIn("Live.", visibleText(panel))
        self.assertIn("Data: simulated - a fixture", visibleText(panel))
        self.assertNotIn("NOT LIVE", visibleText(panel))
        numpy.testing.assert_array_equal(pixelsOf(panel.view.image),
                                         test_live_relay.framePixels(3))
        # It gets old without any event but the panel's own timer.
        panel._timer.start(20)
        with mock.patch.object(protocol, "LIVE_SEC", 0.0):
            time.sleep(0.05)
            text = visibleText(panel)
        self.assertIn("NOT LIVE", text)
        self.assertIn("The last picture arrived at", text)
        self.assertNotIn("Live.", text)
        panel._onImage(test_live_relay.frameMessage(4), time.monotonic())
        self.assertNotIn("NOT LIVE", visibleText(panel))
        panel._onState(False, "it left")
        self.assertIn("NOT LIVE", visibleText(panel))
        self.assertIn("No live view", visibleText(panel))

    def test_afterReconnectingOnlyANewPictureIsLive(self) -> None:
        panel = self.panel
        panel._onState(True, "")
        panel._onImage(test_live_relay.frameMessage(3), time.monotonic())
        self.assertIn("Live.", visibleText(panel))
        # Sooner than a picture gets old, and with one that was not shown yet.
        panel._onImage(test_live_relay.frameMessage(4), time.monotonic())
        panel._onState(False, "it left")
        panel._onState(True, "")
        notLive = visibleText(panel)
        panel._onImage(support.packedBand(numpy.ones((3, 2, 2), numpy.float32), 1), time.monotonic())
        for text in (notLive, visibleText(panel)):
            self.assertIn("NOT LIVE", text)
            self.assertNotIn("Live.", text)
        numpy.testing.assert_array_equal(pixelsOf(panel.view.image),
                                         test_live_relay.framePixels(3))
        panel._onImage(test_live_relay.frameMessage(5), time.monotonic())
        self.assertIn("Live.", visibleText(panel))
        self.assertNotIn("NOT LIVE", visibleText(panel))

    def test_aPictureTakenJustBeforeReconnectingIsNotLive(self) -> None:
        # The connection changes while the picture is being read.
        panel = self.panel
        panel._onState(True, "")
        read = stratum_app.readFrame

        def reconnectMeanwhile(message):
            panel._onState(False, "it left")
            panel._onState(True, "")
            return read(message)

        panel._onImage(test_live_relay.frameMessage(3), time.monotonic())
        with mock.patch.object(stratum_app, "readFrame", reconnectMeanwhile):
            text = visibleText(panel)
        self.assertIsNotNone(panel.view.image)
        self.assertIn("NOT LIVE", text)

    def test_withoutItsRelayItSaysWhyAndReadsNothing(self) -> None:
        other = support.RawSender()
        self.addCleanup(other.close)
        lines = []
        panel = stratum_app.LivePanel("127.0.0.1", other.port, error="The port is held by PID 7.",
                                      report=lines.append)
        panel.show()
        self.addCleanup(panel.hide)
        panel.start()
        self.addCleanup(panel.stop)
        time.sleep(0.5)
        self.assertIn("relay could not start. The port is held by PID 7.", visibleText(panel))
        self.assertFalse(other.reached)
        self.assertEqual(len(lines), 1)

    def test_refusedFrameKeepsTheLastPictureAndSaysWhy(self) -> None:
        panel = self.panel
        panel._onState(True, "")
        panel._onImage(test_live_relay.frameMessage(3), time.monotonic())
        visibleText(panel)
        panel._onImage(support.packedBand(numpy.ones((3, 2, 2), numpy.float32), 1), time.monotonic())
        self.assertIn("A frame was refused", visibleText(panel))
        numpy.testing.assert_array_equal(pixelsOf(panel.view.image),
                                         test_live_relay.framePixels(3))


class StratumWindowTest(unittest.TestCase):

    def test_everyPanelKeepsItsStateOnScreen(self) -> None:
        application = test_windows.qtApplication(self)
        address = "127.0.0.1:1"
        live = stratum_app.LivePanel("127.0.0.1", 1, report=lambda text: None)
        panels = (uc1_app.Uc1Window("UC1", address, embedded=True),
                  uc2_app.Uc2Window("UC2", address, embedded=True))
        shown = stratum_app.StratumWindow(live, *panels)
        # What a laptop of 1366 x 768 at 125% has.
        shown.resize(1092, 614)
        shown.show()
        self.addCleanup(shown.hide)
        text = visibleText(shown)
        self.assertEqual(text.count(test_windows.NOTICE), 1)
        for heading in ("Live view", "UC1 - Tumour Delineation", "UC2 - Enhanced Vascularization"):
            self.assertIn(heading, text)
        long = "example data " * 100
        live._onState(True, "")
        live._onImage(test_live_relay.frameMessage(3, metadata={
            protocol.DATA_ORIGIN_KEY: "simulated", protocol.SIMULATION_DETAIL_KEY: long}),
            time.monotonic())
        outputs = test_windows.outputsOf(1)
        for panel, images in zip(panels, (outputs, {"map.png": outputs["pca.bmp"]}), strict=True):
            panel.showStarted()
            panel.apply(received("a"))
            panel.apply(finished("a", images, detail=long))
            panel.apply(received("b"))
            panel.apply(failed("b", long))
        for _round in range(4):
            application.processEvents()
        self.assertEqual(shown.width(), 1092)
        # Taller than there: the font here is wider than Windows' own.
        self.assertLessEqual(shown.height(), 700)
        for panel in (live, *panels):
            for label in (panel.heading, panel.origin, panel.status):
                self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
                place = QRect(label.mapTo(shown, QPoint(0, 0)), label.size())
                self.assertTrue(shown.rect().contains(place), label.text())
            self.assertIn("Data: simulated", panel.origin.text())
        for panel in panels:
            self.assertTrue(panel.mark.isVisible())
            self.assertIn("Failed on capture b", panel.status.text())
        self.assertFalse(live.mark.isVisible())


class StratumAppTest(test_windows.AppMixin, test_uc1.Uc1TestCase):

    def setUp(self) -> None:
        super().setUp()
        self.report = []
        self.other = test_uc2.Uc2TestCase()
        self.other.setUp()
        self.addCleanup(self.other.doCleanups)
        self.camera = support.RawSender()
        self.addCleanup(self.camera.close)
        self.relay = live_relay.LiveRelay(
            live_relay.LiveRelaySettings(appPort=self.camera.port, slicerPort=0, windowPort=0),
            report=lambda text: None)
        self.relay.start()
        self.addCleanup(self.relay.stop)

    def startStratum(self, **uc2Settings) -> stratum_app.StratumApp:
        self.application = test_windows.qtApplication(self)
        options = dict(distributorPort=self.other.sender.port, resultPort=0,
                       buildRoot=self.other.buildRoot, workRoot=self.other.workRoot)
        options.update(uc2Settings)
        app = stratum_app.StratumApp(
            argparse.Namespace(stop_on_stdin_close=False, duration=None, live_host="127.0.0.1",
                               live_port=self.relay.links[1].port,
                               live_token=protocol.NO_LIVE_TOKEN, live_error=""),
            uc1.Uc1Settings(distributorPort=self.sender.port, resultPort=0,
                            buildRoot=self.buildRoot, workRoot=self.workRoot),
            uc2.Uc2Settings(**options), (test_uc1.FakeUc1Process, test_uc2.FakeUc2Process))
        app.exitCodes = []
        app.done.connect(app.exitCodes.append)
        test_windows.qtApplication(self, app, *app.runs)
        self.addCleanup(app.live.client.stop)
        self.addCleanup(app.window.hide)
        for run in app.runs:
            self.addCleanup(run.process.stop)
        app.window.show()
        app.start()
        self.pump(lambda: self.relay.links[1].connected, "the live view to connect")
        return app

    def close(self, app, exitCode: int) -> None:
        app.window.close()
        self.assertTrue(app.window.isVisible())
        self.assertLess(self.pump(lambda: app.exitCodes, "the stop"), 0.5)
        self.assertEqual(app.exitCodes, [exitCode])

    def test_theThreePanelsWorkTogetherAndSlicerStillGetsAll(self) -> None:
        slicerLive = support.Consumer(self.relay.links[0].port)
        self.addCleanup(slicerLive.close)
        self.waitUntil(lambda: self.relay.links[0].connected, "Slicer's live view")
        app = self.startStratum()
        slicer1 = self.connect(app.runs[0].process)
        slicer2 = self.other.connect(app.runs[1].process)
        values = test_uc1.cubeValues(51)
        captureId, _workId = self.sendCube(values)
        self.other.sendCube(values, captureId)
        self.camera.send(test_live_relay.frameMessage(9))
        self.pump(lambda: app.live.view.image is not None, "the live picture")
        numpy.testing.assert_array_equal(pixelsOf(app.live.view.image),
                                         test_live_relay.framePixels(9))
        slicerLive.waitFor(lambda c: c.bands(), "the same picture in Slicer")
        numpy.testing.assert_array_equal(slicerLive.bands()[0].pixels,
                                         test_live_relay.framePixels(9))
        for panel in (app.window.uc1, app.window.uc2):
            self.pump(lambda panel=panel: "Finished" in panel.status.text(), "a result")
            self.assertIn(captureId, panel.origin.text())
        numpy.testing.assert_array_equal(pixelsOf(app.window.uc2.view.image),
                                         test_uc2.expectedMap(values))
        slicer1.waitFor(lambda c: len(self.images(c)) == 5, "UC1's images in Slicer")
        slicer2.waitFor(lambda c: len(self.other.maps(c)) == 1, "UC2's map in Slicer")
        # One that takes longer to stop is waited for.
        stopped, stop = [], app.runs[0].process.stop

        def slowStop() -> bool:
            time.sleep(1.0)
            stopped.append(stop())
            return stopped[0]

        app.runs[0].process.stop = slowStop
        self.close(app, 0)
        self.assertEqual(stopped, [True])
        self.assertFalse((self.buildRoot / test_uc1.LOCK).exists())

    def test_aPictureHeldUpOnItsWayIsNotLive(self) -> None:
        app = self.startStratum()
        self.camera.send(test_live_relay.frameMessage(3))
        self.pump(lambda: "Live." in app.live.status.text(), "the live view")
        # All but its last byte, which comes once the picture is old; nothing disconnects.
        late = test_live_relay.frameMessage(4)
        self.camera.send(late[:-1])
        self.pump(lambda: app.live.mark.isVisible(), "the mark on the last picture")
        end = time.monotonic() + 0.4
        self.pump(lambda: time.monotonic() > end, "the late picture to be older still")
        self.camera.send(late[-1:])
        end = time.monotonic() + 1.0

        def stillNotLive() -> bool:
            self.assertNotIn("Live.", app.live.status.text())
            self.assertTrue(app.live.mark.isVisible())
            return time.monotonic() > end

        self.pump(stillNotLive, "a second after its last byte")
        self.assertIsNotNone(app.live._connection)
        self.camera.send(test_live_relay.frameMessage(5))
        self.pump(lambda: "Live." in app.live.status.text(), "the next picture")
        self.close(app, 0)

    def test_onePanelFailingDoesNotStopTheOthers(self) -> None:
        # UC2 cannot start, and UC1 refuses its second cube.
        app = self.startStratum(buildRoot=self.root / "none")
        self.assertIn("UC2 could not start", app.window.uc2.status.text())
        self.sendCube(test_uc1.cubeValues(52))
        self.pump(lambda: "Finished" in app.window.uc1.status.text(), "UC1's result")
        self.sendCube(test_uc1.cubeValues(53, dtype=numpy.uint16))
        self.pump(lambda: "Failed" in app.window.uc1.status.text(), "UC1's refusal")
        self.assertTrue(app.window.uc1.mark.isVisible())
        self.camera.send(test_live_relay.frameMessage(6))
        self.pump(lambda: "Live." in app.live.status.text(), "the live view")
        # Without the app the live view says so, and UC1 still computes.
        self.camera.disconnect()
        self.pump(lambda: app.live.mark.isVisible(), "the mark on the last picture")
        self.sendCube(test_uc1.cubeValues(54))
        self.pump(lambda: "Finished" in app.window.uc1.status.text(), "UC1's next result")
        self.close(app, 1)

    def test_reclaimLooksAtBothBuilds(self) -> None:
        roots = [str(self.root / name) for name in ("none1", "none2")]
        lines = []
        with mock.patch("builtins.print", lines.append), \
                mock.patch.object(worker, "prefixOutput"):
            code = stratum_app.main(["--reclaim-build-lock", "--uc1-build-root", roots[0],
                                     "--uc2-build-root", roots[1]])
        self.assertEqual(code, 0)
        self.assertEqual([line[:5] for line in lines], ["[uc1]", "[uc2]"])


class PrefixedLinesTest(unittest.TestCase):

    def test_linesOfThreadsAreNeverMixed(self) -> None:
        class SlowStream(io.StringIO):
            def write(self, text: str) -> int:
                time.sleep(0.0002)  # Another thread gets its turn between two writes.
                return super().write(text)

        stream = SlowStream()
        lines = worker.PrefixedLines(stream, "[stratum]", "[uc1]", "[uc2]")
        labels, count = (("[uc1]",), ("[uc2]",), ()), 50
        together = threading.Barrier(len(labels))

        def work(label) -> None:
            together.wait()
            for number in range(count):
                print(*label, "Waiting for a cube.", number, file=lines)

        threads = [threading.Thread(target=work, args=(label,)) for label in labels]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        expected = [f"{label} Waiting for a cube. {number}"
                    for label in ("[uc1]", "[uc2]", "[stratum]") for number in range(count)]
        self.assertCountEqual(stream.getvalue().splitlines(), expected)

    def test_aBegunLineIsWrittenByFlush(self) -> None:
        stream = io.StringIO()
        lines = worker.PrefixedLines(stream, "[uc1]")
        lines.write("one\n\ntwo")
        self.assertEqual(stream.getvalue(), "[uc1] one\n\n")
        lines.flush()
        lines.flush()
        self.assertEqual(stream.getvalue(), "[uc1] one\n\n[uc1] two\n")


class StartCommandTest(unittest.TestCase):

    def test_eachCommandStartsItsWindow(self) -> None:
        for name, window in START_COMMANDS.items():
            text = (support.REPOSITORY_ROOT / name).read_text(encoding="ascii")
            self.assertIn(rf'run-separated-session.ps1" -Start {window} %*', text)


@unittest.skipUnless(os.name == "nt" and test_windows.SESSION_SHELL,
                     "needs Windows PowerShell or pwsh")
class StartSessionTest(test_uc1.Uc1TestCase):
    """`run-separated-session.ps1 -Start`, as the three commands call it."""

    def setUp(self) -> None:
        super().setUp()
        self.ports = [support.freeBasePort(), support.freeBasePort()]
        self.closing = {name: self.root / f"close-{name}" for name in ("uc1", "uc2", "stratum")}
        self.other = test_uc2.Uc2TestCase()
        self.other.setUp()
        self.addCleanup(self.other.doCleanups)
        # The app's LiveView, on a port that is no other test's.
        self.camera = support.RawSender()
        self.addCleanup(self.camera.close)
        self.livePort = support.freeBasePort()

    def start(self, window: str):
        def listed(*items) -> str:
            return ",".join("'" + str(item).replace("'", "''") + "'" for item in items)

        def own(number: int, prefix: str = "") -> list:
            build = self.buildRoot if number == 1 else self.other.buildRoot
            return [f"--{prefix}distributor-port", self.ports[number - 1],
                    f"--{prefix}result-port", 0, f"--{prefix}build-root", build,
                    f"--{prefix}work-root", self.root / "build" / f"uc{number}-process"]

        tests = Path("tests")
        command = (
            f"& {listed(test_uc1.SESSION_SCRIPT)} -Start {window} "
            f"-AppPort {self.sender.port} -SessionFolder {listed(self.root / 'session')} "
            f"-RelayArguments "
            f"{listed('--app-port', self.camera.port, '--slicer-port', 0, '--window-port', self.livePort)} "
            f"-DistributorArguments "
            f"{listed('--slicer-port', 0, '--uc1-port', self.ports[0], '--uc2-port', self.ports[1])} "
            f"-Uc1Command {listed(tests / 'fake_uc1.py', '--uc1-app', *own(1))} "
            f"-Uc2Command {listed(tests / 'fake_uc2.py', '--uc2-app', *own(2))} "
            f"-StratumCommand "
            f"{listed(tests / 'fake_stratum.py', '--live-port', self.livePort, *own(1, 'uc1-'), *own(2, 'uc2-'))}"
            "; exit $LASTEXITCODE")
        environment = dict(os.environ, FAKE_UC1_LOG=str(self.log), PYTHONUNBUFFERED="1",
                           **{f"FAKE_{name.upper()}_CLOSE_FILE": str(path)
                              for name, path in self.closing.items()})
        process = subprocess.Popen(
            [test_windows.SESSION_SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
             command], cwd=support.REPOSITORY_ROOT, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, env=environment)
        process.lines = self.report = []
        process.reader = threading.Thread(
            target=lambda: process.lines.extend(process.stdout), daemon=True)
        process.reader.start()
        self.addCleanup(self.end, process)
        return process

    def end(self, process) -> None:
        if process.poll() is None:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
            process.wait(30)
        process.reader.join(10)
        process.stdout.close()

    def waitForLine(self, process, pattern: str) -> None:
        self.report = process.lines
        self.waitUntil(lambda: any(re.search(pattern, line) for line in list(process.lines)),
                       pattern, timeoutSec=60)

    def finish(self, process, exitCode: int = 0) -> str:
        code = process.wait(60)
        process.reader.join(10)
        text = "".join(process.lines)
        self.assertEqual(code, exitCode, text)
        return text

    def sendTestCube(self, seed: int) -> None:
        self.sender.send(*(support.packedBand(test_uc1.cubeValues(seed), band + 1)
                           for band in range(test_uc1.BANDS)))

    def assertNothingLeft(self, text: str) -> None:
        started = re.findall(r"Started the [\w-]+, PID (\d+)", text)
        self.assertTrue(started, text)
        self.assertEqual([pid for pid in started if support.processAlive(int(pid))], [], text)
        self.assertFalse((self.buildRoot / test_uc1.LOCK).exists(), text)

    def test_aSecondCommandJoinsAndTheLastWindowEndsTheSession(self) -> None:
        session = self.start("uc1")
        self.waitForLine(session, r"^\[uc1\] ready")
        # What is open already is not opened again.
        again, combined = self.start("uc1"), self.start("stratum")
        self.assertIn("The uc1 window is open already.", self.finish(again, 1))
        self.assertIn("close the uc1 window first", self.finish(combined, 1))
        self.assertIn("Added the uc2 window", self.finish(self.start("uc2")))
        self.waitForLine(session, r"^\[uc2\] Waiting for a cube")
        # The first window is closed: the second one goes on.
        self.closing["uc1"].touch()
        self.waitForLine(session, "The uc1 was closed")
        self.sendTestCube(61)
        self.waitForLine(session, "UC2 finished on capture")
        self.assertIsNone(session.poll())
        # And the first can be opened again.
        self.closing["uc1"].unlink()
        self.assertIn("Added the uc1 window", self.finish(self.start("uc1")))
        self.waitForLine(session, "UC1 finished on capture")
        self.closing["uc2"].touch()
        self.waitForLine(session, "The uc2 was closed")
        self.assertIsNone(session.poll())
        self.closing["uc1"].touch()
        text = self.finish(session)
        self.assertIn("The last window was closed", text)
        self.assertEqual(text.count("Started the distributor"), 1)
        # The recorded captures are given without being asked for (SLIA-051), where there are any.
        self.assertEqual("[distributor] A raw cube that is a recorded capture in" in text,
                         (support.REPOSITORY_ROOT / "input").is_dir(), text)
        # Nothing is sent but what the app sends.
        self.assertNotIn("Started the stand-in", text)
        self.assertNotIn("WARNING", text)
        self.assertNothingLeft(text)

    def test_theCombinedWindowIsASession(self) -> None:
        session = self.start("stratum")
        self.waitForLine(session, r"^\[uc1\] Waiting for a cube")
        self.waitForLine(session, r"^\[uc2\] Waiting for a cube")
        refused = self.finish(self.start("uc2"), 1)
        self.assertIn("The uc2 is in the combined window already.", refused)
        self.sendTestCube(62)
        self.waitForLine(session, r"^\[uc1\] UC1 finished on capture")
        self.waitForLine(session, r"^\[uc2\] UC2 finished on capture")
        self.waitForLine(session, r"^\[stratum\] Reading the live view from")
        # The session goes on without its relay.
        (relay,) = {match.group(1) for match in (
            re.search(r"Started the live-relay, PID (\d+)", line) for line in session.lines)
            if match}
        subprocess.run(["taskkill", "/PID", relay, "/T", "/F"], capture_output=True)
        self.waitForLine(session, "the live-relay ended .* goes on without it")
        # Nor is what takes the relay's port then shown as the live view.
        other = support.RawSender(self.livePort)
        self.addCleanup(other.close)
        other.send(test_live_relay.frameMessage(1, deviceName="OtherSource"))
        self.waitForLine(session, r"^\[stratum\] No live view .* not this session's LiveView relay")
        self.assertIsNone(session.poll())
        self.closing["stratum"].touch()
        text = self.finish(session)
        self.assertNotIn("reclaiming", text)
        self.assertNothingLeft(text)

    def test_aHeldRelayPortIsSaidAndNotRead(self) -> None:
        other = support.RawSender(self.livePort)
        self.addCleanup(other.close)
        session = self.start("stratum")
        self.waitForLine(session, r"^\[stratum\] No live view: its relay could not start\. "
                                  rf"127\.0\.0\.1:{self.livePort} is already being served")
        self.sendTestCube(63)
        self.waitForLine(session, r"^\[uc1\] UC1 finished on capture")
        self.waitForLine(session, r"^\[uc2\] UC2 finished on capture")
        self.assertFalse(other.reached)
        self.closing["stratum"].touch()
        self.assertNothingLeft(self.finish(session))


if __name__ == "__main__":
    unittest.main()
