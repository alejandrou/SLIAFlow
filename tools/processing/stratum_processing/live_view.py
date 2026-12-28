"""Reads LiveView, one colour frame after another, for the relay and the combined window (SLIA-058).

`LiveClient` is a client of one LiveView port, on a thread of its own: the app's,
for the relay (`live_relay.py`), or the relay's, for the window. It hands over each
IMAGE whole, as its bytes, and connects again by itself. Given the relay's token, it
takes nothing from a sender that did not give that token first: whatever else
answers at the port is not this session's live view. `readFrame` gives a frame's
pixels and what its sender declares.

A frame's time is when its first byte came, not its last: one that was held up on
its way is old when it is whole. The relay says how old each frame already is when
it passes it on, so the window counts from the app's first byte too.

The CRC of a frame is not checked: at full size it would take most of the time
between two frames, and a frame is only looked at, never computed on.

Prototype software, not clinically validated. Nothing here imports `slicer` or Qt.
"""

from __future__ import annotations

import socket
import struct
import threading
import time
from dataclasses import dataclass, field

import numpy

from . import protocol
from .shared import receivedCube

READ_POLL_SEC = 0.25
# Bytes asked for in one call.
RECEIVE_CHUNK_BYTES = 1 << 20
# The relay's token and a frame's age are far shorter.
MAX_TEXT_BODY_BYTES = 4096


class _Lost(Exception):
    """The connection cannot be read any further, and why."""


@dataclass(frozen=True, eq=False)
class LiveFrame:
    """One frame: (lines, samples, 3) uint8 RGB, first row first."""

    pixels: numpy.ndarray = field(repr=False)
    origin: str = protocol.RECEIVED_ORIGIN
    detail: str | None = None


def readFrame(message) -> LiveFrame:
    """The frame in a whole IMAGE message, or RefusedMessage saying why it is none."""
    refused = receivedCube.RefusedMessage
    view = memoryview(message)
    header = receivedCube.parseHeader(view[:receivedCube.HEADER_SIZE])
    body = view[receivedCube.HEADER_SIZE:]
    try:
        content, metadata = (receivedCube._splitVersion2(body) if header.headerVersion >= 2
                             else (body, {}))
        fields = receivedCube._IMAGE_HEADER.unpack_from(content)
    except (struct.error, ValueError) as error:
        raise refused(f"a frame whose header could not be read ({error})") from error
    components, scalar = fields[1:3]
    size, offset, part = fields[5:8], fields[20:23], fields[23:26]
    if components != 3 or scalar != 3:
        raise refused(f"a frame of {components} components of scalar type {scalar}, not RGB uint8")
    if 0 in size or size[2] != 1 or offset != (0, 0, 0) or part != size:
        raise refused(f"a frame of {size} with a part of {part} at {offset}, not one whole picture")
    samples, lines, _one = size
    pixels = content[receivedCube._IMAGE_HEADER.size:]
    if len(pixels) != samples * lines * 3:
        raise refused(f"a frame with {len(pixels)} bytes of pixels, not {samples * lines * 3}")
    return LiveFrame(numpy.frombuffer(pixels, dtype=numpy.uint8).reshape(lines, samples, 3),
                     metadata.get(protocol.DATA_ORIGIN_KEY) or protocol.RECEIVED_ORIGIN,
                     metadata.get(protocol.SIMULATION_DETAIL_KEY))


class LiveClient:
    """Reads one LiveView port until stopped.

    On its thread it calls `onState(connected, reason)` when it connects, when the
    connection is lost, and, with no reason, each time nothing answers; and
    `onImage(message, begun)` with the bytes of each whole IMAGE and the
    `time.monotonic()` of its first byte. Any other message is left out. With
    `relayToken`, it is connected only once the sender has said that it is the relay
    of that token, and `begun` is when the first byte reached that relay.
    """

    def __init__(self, host: str, port: int, *, onImage, onState,
                 relayToken: str | None = None,
                 stallSec: float = receivedCube.CUBE_IDLE_SEC,
                 retrySec: float = receivedCube.RETRY_SEC) -> None:
        self.host = host
        self.port = int(port)
        self._onImage = onImage
        self._onState = onState
        self._relayToken = relayToken
        self._stallSec = stallSec
        self._retrySec = retrySec
        self._stopRequested = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name=f"LiveView {self.port}",
                                        daemon=True)
        self._thread.start()

    def requestStop(self) -> None:
        self._stopRequested.set()

    def stop(self) -> None:
        self.requestStop()
        if self._thread is not None:
            # A connection attempt under way ends by itself.
            self._thread.join(receivedCube.CONNECT_TIMEOUT_SEC + 1.0)

    def _run(self) -> None:
        while not self._stopRequested.is_set():
            try:
                connection = socket.create_connection(
                    (self.host, self.port), timeout=receivedCube.CONNECT_TIMEOUT_SEC)
            except OSError:
                self._onState(False, "")
                self._stopRequested.wait(self._retrySec)
                continue
            with connection:
                connection.settimeout(READ_POLL_SEC)
                try:
                    if self._relayToken is not None:
                        self._checkRelay(connection)
                    self._onState(True, "")
                    self._read(connection)
                except (_Lost, OSError) as error:
                    if not self._stopRequested.is_set():
                        self._onState(False, str(error))
            self._stopRequested.wait(self._retrySec)

    def _checkRelay(self, connection: socket.socket) -> None:
        """Read the sender's first message: the relay's token, or _Lost."""
        stranger = _Lost("what answers is not this session's LiveView relay")
        head = bytearray(receivedCube.HEADER_SIZE)
        try:
            self._receiveInto(connection, memoryview(head), begun=True)
            header = receivedCube.parseHeader(head)
            if header.messageType != "STRING" or header.bodySize > MAX_TEXT_BODY_BYTES:
                raise stranger
            body = bytearray(header.bodySize)
            self._receiveInto(connection, memoryview(body), begun=True)
            message = receivedCube.parseStringMessage(header, body)
        except receivedCube.RefusedMessage as refusal:
            raise stranger from refusal
        except _Lost as lost:
            # Also one that says nothing, or leaves.
            raise stranger from lost
        if (message.deviceName, message.text) != (protocol.LIVE_RELAY_DEVICE_NAME,
                                                  self._relayToken):
            raise stranger

    def _read(self, connection: socket.socket) -> None:
        head = bytearray(receivedCube.HEADER_SIZE)
        relayBegun = None
        while True:
            # Between two frames the app may be silent for as long as a capture takes.
            begun = self._receiveInto(connection, memoryview(head), begun=False)
            header = receivedCube.parseHeader(head)
            if header.bodySize > receivedCube.MAX_BODY_BYTES:
                raise _Lost(f"a message declares {header.bodySize} bytes")
            message = bytearray(len(head) + header.bodySize)
            message[:len(head)] = head
            self._receiveInto(connection, memoryview(message)[len(head):], begun=True)
            if header.messageType == "IMAGE":
                self._onImage(message, begun if relayBegun is None else relayBegun)
                relayBegun = None
            elif (self._relayToken is not None
                    and header.deviceName == protocol.LIVE_AGE_DEVICE_NAME):
                relayBegun = begun - self._ageIn(header, message[len(head):])

    @staticmethod
    def _ageIn(header, body) -> float:
        """The age the relay gives the next frame, or _Lost: without it none can be called live."""
        try:
            age = float(receivedCube.parseStringMessage(header, body).text)
        except (receivedCube.RefusedMessage, ValueError) as error:
            raise _Lost("the relay sent a frame's age that cannot be read") from error
        if not age >= 0:
            raise _Lost(f"the relay sent {age} as a frame's age")
        return age

    def _receiveInto(self, connection: socket.socket, view: memoryview, *, begun: bool) -> float:
        """Fill `view`; returns when its first byte came."""
        received, first, progress = 0, 0.0, time.monotonic()
        while received < len(view):
            if self._stopRequested.is_set():
                raise _Lost("stopped")
            try:
                count = connection.recv_into(view[received:received + RECEIVE_CHUNK_BYTES])
            except socket.timeout:
                if (begun or received) and time.monotonic() - progress >= self._stallSec:
                    raise _Lost("a message stopped midway") from None
                continue
            if count == 0:
                raise _Lost("the sender closed the connection")
            progress = time.monotonic()
            if not received:
                first = progress
            received += count
        return first
