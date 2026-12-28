"""The LiveView relay: the one client of the app's LiveView port, for two viewers (ADR-0009).

The app serves one client per port. The relay takes that place and passes each
frame on, byte for byte, to Slicer and to the combined window, each on a port of
its own (`links.ConsumerLink`). Each viewer has at most one frame on its way and
one waiting, and a newer frame takes the waiting place: a slow or absent viewer
misses frames, and never delays the other. Nothing is stored.

A frame is not kept for a viewer that connects later, and one older than
`protocol.LIVE_SEC`, counted from its first byte, is not passed on, so an old one
never looks live. When the app's connection is lost the viewers are disconnected too, which
is how Slicer knows that its picture is no longer updated.

The combined window is first sent the session's token, by which it knows this relay
from anything else that may answer at the port, and before each frame its age.

    ..\\..\\.venv\\Scripts\\python.exe -m stratum_processing.live_relay

Prototype software, not clinically validated. Nothing here imports `slicer`.
"""

from __future__ import annotations

import argparse
import time
from dataclasses import dataclass, field

from . import links, protocol, worker
from .live_view import LiveClient
from .shared import igtl_transport

PREFIX = "[live-relay]"
WINDOW = "The combined window"


@dataclass
class LiveRelaySettings:
    appHost: str = protocol.DEFAULT_HOST
    appPort: int = protocol.APP_LIVE_PORT
    listenHost: str = protocol.DEFAULT_HOST
    slicerPort: int = protocol.LIVE_SLICER_PORT
    windowPort: int = protocol.LIVE_WINDOW_PORT
    token: str = protocol.NO_LIVE_TOKEN


@dataclass(eq=False)
class _Frame:
    """What a link sends as one delivery: a "cube" of two bands, its age and the message itself."""

    message: bytearray = field(repr=False)
    # The `time.monotonic()` of its first byte from the app.
    begun: float
    bands: int = 2

    @property
    def age(self) -> float:
        return time.monotonic() - self.begun


def _packString(text: str, deviceName: str) -> bytes:
    return igtl_transport.buildStringMessage(text, deviceName).pack()


def _packForSlicer(delivery: links.Delivery, band: int) -> bytes:
    """Slicer is sent the frame alone, and nothing if it grew old while it waited."""
    frame = delivery.distributed.cube
    return frame.message if band == 1 and frame.age < protocol.LIVE_SEC else b""


def _packForWindow(delivery: links.Delivery, band: int) -> bytes:
    if band == 0:
        return _packString(f"{delivery.distributed.cube.age:.3f}", protocol.LIVE_AGE_DEVICE_NAME)
    return _packForSlicer(delivery, band)


class LiveRelay:
    """One LiveView in, the same frames out on two ports, on threads."""

    def __init__(self, settings: LiveRelaySettings | None = None, report=print) -> None:
        self.settings = settings or LiveRelaySettings()
        self._report = report
        self.links = [
            links.ConsumerLink(
                viewer, self.settings.listenHost, port,
                packBand=packBand,
                onConnected=onConnected, onSkipped=lambda *arguments: None,
                onDelivered=lambda *arguments: None, report=report)
            for viewer, port, packBand, onConnected in (
                (protocol.SLICER, self.settings.slicerPort, _packForSlicer, lambda link: None),
                (WINDOW, self.settings.windowPort, _packForWindow, self._sendToken))]
        self._client = LiveClient(self.settings.appHost, self.settings.appPort,
                                  onImage=self._onImage, onState=self._onState)
        self.frameCount = 0

    def start(self) -> None:
        """Listen for the viewers, then read the app. Raises PortRefusedError."""
        try:
            for link in self.links:
                link.start()
        except BaseException:
            self.stop()
            raise
        self._client.start()

    def stop(self) -> None:
        self._client.stop()
        for link in self.links:
            link.stop()

    def _sendToken(self, link: links.ConsumerLink) -> None:
        link.sendControl(_packString(self.settings.token, protocol.LIVE_RELAY_DEVICE_NAME))

    def _onImage(self, message: bytearray, begun: float) -> None:
        picture = _Frame(message, begun)
        if picture.age >= protocol.LIVE_SEC:
            self._report(f"A frame took {picture.age:.1f} s to arrive and was left out.")
            return
        self.frameCount += 1
        frame = links.DistributedCube(picture, str(self.frameCount), self.frameCount)
        for link in self.links:
            link.offer(links.Delivery(frame, None, "live"))

    def _onState(self, connected: bool, reason: str) -> None:
        address = f"{self.settings.appHost}:{self.settings.appPort}"
        if connected:
            self._report(f"Reading LiveView from {address}.")
            return
        if not reason:
            return  # Nothing answers, as before.
        self._report(f"LiveView from {address} was lost ({reason}); trying again.")
        for link in self.links:
            link.disconnect("LiveView was lost")


def _parseArguments(argv):
    defaults = LiveRelaySettings()
    parser = argparse.ArgumentParser(
        prog="python -m stratum_processing.live_relay",
        description="The LiveView relay: the one client of the app's LiveView port, which passes "
                    "each frame on to Slicer and to the combined window.")
    parser.add_argument("--app-host", default=defaults.appHost,
                        help="host of the app or its stand-in (default: %(default)s)")
    parser.add_argument("--app-port", type=int, default=defaults.appPort,
                        help="the app's LiveView port (default: %(default)s)")
    parser.add_argument("--listen-host", default=defaults.listenHost,
                        help="address the viewers' ports listen on (default: %(default)s)")
    parser.add_argument("--slicer-port", type=int, default=defaults.slicerPort,
                        help="the port Slicer reads (default: %(default)s)")
    parser.add_argument("--window-port", type=int, default=defaults.windowPort,
                        help="the port the combined window reads (default: %(default)s)")
    parser.add_argument("--token", default=defaults.token,
                        help="what tells the combined window that this is its relay")
    parser.add_argument("--duration", type=float, default=None,
                        help="stop after this many seconds (default: until Ctrl+C)")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    worker.prefixOutput(PREFIX)
    arguments = _parseArguments(argv)
    relay = LiveRelay(LiveRelaySettings(arguments.app_host, arguments.app_port,
                                        arguments.listen_host, arguments.slicer_port,
                                        arguments.window_port, arguments.token))
    print("Prototype software, not clinically validated.")
    try:
        relay.start()
    except igtl_transport.PortRefusedError as refusal:
        print(f"ERROR: {refusal}")
        return 1
    print(f"LiveView from {arguments.app_host}:{arguments.app_port} goes to Slicer on "
          f"{relay.links[0].port} and to the combined window on {relay.links[1].port}.")
    print(worker.READY_LINE)
    with igtl_transport.InterruptFlag() as interrupt:
        deadline = None if arguments.duration is None else time.monotonic() + arguments.duration
        while not interrupt.requested and (deadline is None or time.monotonic() < deadline):
            time.sleep(0.1)
    relay.stop()
    print("stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
