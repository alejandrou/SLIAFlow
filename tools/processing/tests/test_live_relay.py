"""The LiveView relay and its reader (SLIA-058, ADR-0009), on 127.0.0.1.

Every frame is a placeholder test fixture standing for no imagery. The viewers read
the wire with the suite's own parser.
"""

from __future__ import annotations

import time
import unittest

import numpy

from stratum_processing import live_relay, live_view, protocol
from stratum_processing.shared import contract, igtl_transport, receivedCube

from . import support

TOKEN = "this session"
# The card's limit: a picture older than this is not called live.
LIVE_SEC = 2.0


def frameMessage(value: int, lines: int = 3, samples: int = 4, *, metadata=None,
                 deviceName: str = "LiveView") -> bytes:
    """A whole frame, each pixel its own, as the stand-in sends it."""
    pixels = (numpy.arange(lines * samples * 3) + value) % 256
    return igtl_transport.buildImageMessage(
        pixels.astype(numpy.uint8).reshape(1, lines, samples, 3), deviceName,
        contract.liveViewMetadata("a fixture") if metadata is None else metadata).pack()


def framePixels(value: int, lines: int = 3, samples: int = 4) -> numpy.ndarray:
    return ((numpy.arange(lines * samples * 3) + value) % 256).astype(numpy.uint8).reshape(
        lines, samples, 3)


class RelayTest(unittest.TestCase):

    def setUp(self) -> None:
        self.app = support.RawSender()
        self.addCleanup(self.app.close)
        self.report: list = []
        self.relay = live_relay.LiveRelay(
            live_relay.LiveRelaySettings(appPort=self.app.port, slicerPort=0, windowPort=0,
                                         token=TOKEN),
            report=self.report.append)
        self.relay._client._retrySec = 0.05
        self.relay.start()
        self.addCleanup(self.relay.stop)

    def viewer(self, index: int, **options) -> support.Consumer:
        link = self.relay.links[index]
        self.waitUntil(lambda: not link.connected, "the viewer before to leave")
        consumer = support.Consumer(link.port, **options)
        self.addCleanup(consumer.close)
        self.waitUntil(lambda: link.connected, "the viewer to be served")
        return consumer

    def waitUntil(self, predicate, description: str) -> None:
        deadline = time.monotonic() + support.WAIT_SEC
        while not predicate():
            self.assertLess(time.monotonic(), deadline, f"{description}; {self.report}")
            time.sleep(0.01)

    def test_bothViewersGetTheAppsFramesUnchanged(self) -> None:
        viewers = [self.viewer(0), self.viewer(1)]
        for value in (1, 2, 3):
            self.app.send(support.packString("a status", "Other", {}), frameMessage(value))
            for viewer in viewers:
                viewer.waitFor(lambda c, count=value: len(c.bands()) == count, "the frame")
        # Only the window is told first which relay this is, and each frame's age before it.
        kinds = [[(message.messageType, message.deviceName) for message in viewer.snapshot()]
                 for viewer in viewers]
        frame = ("IMAGE", "LiveView")
        self.assertEqual(kinds, [[frame] * 3, [("STRING", protocol.LIVE_RELAY_DEVICE_NAME),
                                               *[("STRING", protocol.LIVE_AGE_DEVICE_NAME),
                                                 frame] * 3]])
        texts = [message.text for message in viewers[1].snapshot()
                 if message.messageType == "STRING"]
        self.assertEqual(texts[0], TOKEN)
        for age in texts[1:]:
            self.assertTrue(0 <= float(age) < 1, age)
        for viewer in viewers:
            for value, message in zip((1, 2, 3), viewer.bands(), strict=True):
                numpy.testing.assert_array_equal(message.pixels, framePixels(value))
                self.assertEqual((message.deviceName, message.headerVersion), ("LiveView", 2))
                self.assertEqual(message.metadata["SLIAFlow.DataOrigin"], "simulated")

    def test_stalledViewerMissesFramesAndDelaysNobody(self) -> None:
        reading, stalled = self.viewer(0), self.viewer(1, reading=False)
        lines = samples = 1200  # Far more than the sockets hold.
        count = 8
        for value in range(1, count + 1):
            self.app.send(frameMessage(value, lines, samples))
            reading.waitFor(lambda c, value=value: len(c.bands()) == value,
                            f"frame {value} beside a stalled viewer", timeoutSec=5.0)
        stalled.resume()
        stalled.waitFor(lambda c: c.bands() and c.bands()[-1].pixels[0, 0, 0] == count,
                        "the newest frame")
        # The one on its way, and the newest: the others were not kept for it.
        self.assertLessEqual(len(stalled.bands()), 2)

    def test_viewerThatConnectsLaterGetsNoOldFrame(self) -> None:
        first = self.viewer(0)
        self.app.send(frameMessage(1))
        first.waitFor(lambda c: c.bands(), "the first frame")
        late = self.viewer(1)
        self.app.send(frameMessage(2))
        late.waitFor(lambda c: c.bands(), "the next frame")
        self.assertEqual([int(m.pixels[0, 0, 0]) for m in late.bands()], [2])

    def test_viewersAreDisconnectedWithTheAppAndCanComeBack(self) -> None:
        viewers = [self.viewer(0), self.viewer(1)]
        self.app.send(frameMessage(1))
        for viewer in viewers:
            viewer.waitFor(lambda c: c.bands(), "the first frame")
        self.app.disconnect()
        for viewer in viewers:
            self.assertTrue(viewer.closed.wait(support.WAIT_SEC))
        self.assertTrue(any("LiveView" in line and "was lost" in line for line in self.report))
        again = [self.viewer(0), self.viewer(1)]
        self.app.send(frameMessage(5))
        for viewer in again:
            viewer.waitFor(lambda c: c.bands(), "a frame after the app came back")
            self.assertEqual(int(viewer.bands()[0].pixels[0, 0, 0]), 5)

    def test_aPictureHeldUpOnItsWayIsNotPassedOn(self) -> None:
        viewers = [self.viewer(0), self.viewer(1)]
        late = frameMessage(1)
        self.app.send(late[:-1])
        time.sleep(LIVE_SEC + 0.1)
        self.app.send(late[-1:], frameMessage(2))
        for viewer in viewers:
            viewer.waitFor(lambda c: c.bands(), "the next frame")
            self.assertEqual([int(m.pixels[0, 0, 0]) for m in viewer.bands()], [2])
            self.assertFalse(viewer.closed.is_set())
        self.assertEqual(sum("left out" in line for line in self.report), 1, self.report)

    def test_aPictureThatWaitedTooLongForItsViewerIsNotSent(self) -> None:
        stalled = self.viewer(0, reading=False)
        lines = samples = 1200  # Far more than the sockets hold.
        self.app.send(frameMessage(1, lines, samples))
        link = self.relay.links[0]
        self.waitUntil(lambda: link.sendingSequence() == 1, "the first frame to be on its way")
        self.app.send(frameMessage(2, lines, samples))
        self.waitUntil(lambda: link.holds(2), "the second frame to wait")
        time.sleep(LIVE_SEC + 0.1)
        stalled.resume()
        self.waitUntil(lambda: not link.holds(2), "the second frame's turn")
        self.app.send(frameMessage(3))
        stalled.waitFor(lambda c: c.bands() and c.bands()[-1].pixels[0, 0, 0] == 3,
                        "the newest frame")
        self.assertEqual([int(m.pixels[0, 0, 0]) for m in stalled.bands()], [1, 3])

    def test_aViewerThatLeavesDoesNotDisturbTheOther(self) -> None:
        stays, leaves = self.viewer(0), self.viewer(1)
        leaves.close()
        for value in (1, 2):
            self.app.send(frameMessage(value))
            stays.waitFor(lambda c, value=value: len(c.bands()) == value, "the frame")

    def test_heldPortIsRefusedAndNothingStaysOpen(self) -> None:
        first = support.freeBasePort()
        settings = live_relay.LiveRelaySettings(
            appPort=self.app.port, slicerPort=first, windowPort=self.relay.links[1].port)
        with self.assertRaises(igtl_transport.PortRefusedError):
            live_relay.LiveRelay(settings, report=self.report.append).start()
        settings.windowPort = 0
        other = live_relay.LiveRelay(settings, report=self.report.append)
        other.start()  # The first port was given back.
        other.stop()


class RelayTokenTest(unittest.TestCase):
    """The window takes pictures only from its session's relay."""

    def read(self, *messages: bytes):
        """What a client that expects TOKEN makes of a sender of these messages."""
        sender = support.RawSender()
        self.addCleanup(sender.close)
        images, states = [], []
        client = live_view.LiveClient(
            "127.0.0.1", sender.port, relayToken=TOKEN,
            onImage=lambda message, begun: images.append((message, time.monotonic() - begun)),
            onState=lambda connected, reason: states.append((connected, reason)))
        client.start()
        self.addCleanup(client.stop)
        sender.send(*messages)
        deadline = time.monotonic() + support.WAIT_SEC
        while not (images or states and not states[-1][0]):
            self.assertLess(time.monotonic(), deadline, states)
            time.sleep(0.01)
        return images, states

    def test_aPictureIsAsOldAsItsRelaySays(self) -> None:
        # So a delay before the relay and one after it count together.
        def text(text: str, deviceName: str) -> bytes:
            return support.packString(text, deviceName, {})

        hello = text(TOKEN, protocol.LIVE_RELAY_DEVICE_NAME)
        images, _states = self.read(hello, text("1.500", protocol.LIVE_AGE_DEVICE_NAME),
                                    frameMessage(1))
        self.assertGreaterEqual(images[0][1], 1.5)
        self.assertLess(images[0][1], 2.5)
        for age in ("young", "nan", "-1"):
            with self.subTest(age):
                images, states = self.read(hello, text(age, protocol.LIVE_AGE_DEVICE_NAME),
                                           frameMessage(1))
                self.assertEqual(images, [])
                self.assertIn("age", states[-1][1])

    def test_onlyTheRelayOfTheTokenIsRead(self) -> None:
        def hello(text: str, deviceName: str = protocol.LIVE_RELAY_DEVICE_NAME) -> bytes:
            return support.packString(text, deviceName, {})

        images, states = self.read(hello(TOKEN), frameMessage(1))
        self.assertEqual((len(images), states), (1, [(True, "")]))
        for name, first in {"no token": [], "another session": [hello("another")],
                            "another device": [hello(TOKEN, "OtherSource")],
                            "damaged": [hello(TOKEN)[:-1] + b"?"]}.items():
            with self.subTest(name):
                images, states = self.read(*first, frameMessage(1, deviceName="OtherSource"))
                self.assertEqual(images, [])
                self.assertEqual([connected for connected, _reason in states], [False])
                self.assertIn("not this session's LiveView relay", states[0][1])


class ReadFrameTest(unittest.TestCase):

    def test_pixelsAndOriginAreTheSenders(self) -> None:
        frame = live_view.readFrame(frameMessage(7))
        numpy.testing.assert_array_equal(frame.pixels, framePixels(7))
        self.assertEqual((frame.origin, frame.detail), ("simulated", "a fixture"))
        # The app declares nothing.
        frame = live_view.readFrame(frameMessage(7, metadata={}))
        self.assertEqual((frame.origin, frame.detail), ("received", None))

    def test_whatIsNoPictureIsRefused(self) -> None:
        good = frameMessage(1)
        cases = {
            "one band of a cube": support.packedBand(numpy.ones((3, 2, 2), numpy.float32), 1),
            "cut": good[:100],
            "grey": igtl_transport.buildImageMessage(
                numpy.zeros((1, 3, 4), numpy.uint8), "LiveView", {}).pack(),
            "two slices": igtl_transport.buildImageMessage(
                numpy.zeros((2, 3, 4, 3), numpy.uint8), "LiveView", {}).pack(),
        }
        for name, message in cases.items():
            with self.subTest(name), self.assertRaises(receivedCube.RefusedMessage):
                live_view.readFrame(message)


if __name__ == "__main__":
    unittest.main()
