"""One consumer port of the distributor: Slicer's, UC1's or UC2's (contract section 1).

Each port serves one client at a time; another waits in the listening socket's
backlog until the one served leaves, as the existing transport does
(`SLIA-018`). pyigtl's server is not used here, for three reasons the contract
gives (sections 2 and 13): it gives up a send after 10 ms when the client does
not read, it keeps only the latest message per device name, and it queues at
most 100 messages and drops the oldest without a word. A link writes each
message itself, with a send-progress timeout, and reads its client's messages
in order, each with its own metadata.

What is sent is a `Delivery`: one cube, band by band, from band 1. A link holds
at most one delivery sending and one waiting. A newer offer takes the waiting
place; the one it displaces is reported as skipped (contract sections 10 and
12). Status and replies go out between two bands, never inside one.
"""

from __future__ import annotations

import errno
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from .shared import igtl_transport, receivedCube

# How long a send may make no progress before the client counts as stalled.
# The default is set from SLIA-047's measurements (tools/processing/README.md).
DEFAULT_SEND_PROGRESS_TIMEOUT_SEC = 10.0
# Bytes handed to the socket in one call: small enough to look again at a stop.
SEND_CHUNK_BYTES = 1 << 20
ACCEPT_POLL_SEC = 0.25
READ_POLL_SEC = 0.25
# How often a send that makes no progress looks again at a release or a stop:
# on Windows, shutting the socket down does not wake a send blocked on it.
SEND_POLL_SEC = 0.25
# A client's own messages are requests: a few hundred bytes.
MAX_INCOMING_BODY_BYTES = 1 << 20
# Windows' codes for an address another socket holds (as igtl_transport measured).
_PORT_HELD_WINERRORS = (10048, 10013)


@dataclass(eq=False)
class DistributedCube:
    """A complete cube with the capture ID the distributor gave it."""

    cube: object = field(repr=False)
    captureId: str
    # Allocation order, so that the oldest cube held can be found.
    sequence: int

    @property
    def nbytes(self) -> int:
        return self.cube.values.nbytes


@dataclass(eq=False)
class Delivery:
    """One cube offered to one consumer: automatic, a replay or a Capture request."""

    distributed: DistributedCube
    # The work ID on UC1's and UC2's ports; None on Slicer's.
    workId: str | None
    kind: str

    @property
    def key(self) -> tuple:
        return (self.distributed.captureId, self.workId)


def _shutDown(connection: socket.socket) -> None:
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _Stalled(Exception):
    pass


class _Ended(Exception):
    """The connection was ended on purpose; `reason` says why."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ConsumerLink:
    """The server of one consumer's port, on threads of its own.

    `packBand(delivery, bandIndex)` returns one band as bytes to write.
    `onConnected(link)` is called once a client is accepted, to offer it what
    it should replay; `onSkipped(link, delivery, reason)` and
    `onDelivered(link, delivery, seconds)` report each delivery's end;
    `onMessage(link, message)` gets each STRING the client sends, as the
    reader's `StringMessage`.
    """

    def __init__(self, consumer: str, host: str, port: int, *, packBand, onConnected,
                 onSkipped, onDelivered, onMessage=None, report=print,
                 sendProgressTimeoutSec: float = DEFAULT_SEND_PROGRESS_TIMEOUT_SEC) -> None:
        self.consumer = consumer
        self.host = host
        self.port = int(port)
        self.sendProgressTimeoutSec = sendProgressTimeoutSec
        self._packBand = packBand
        self._onConnected = onConnected
        self._onSkipped = onSkipped
        self._onDelivered = onDelivered
        self._onMessage = onMessage
        self._report = report
        self._condition = threading.Condition()
        self._stopRequested = threading.Event()
        self._listener: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._connection: socket.socket | None = None
        self._controls: deque = deque()
        self._pending: Delivery | None = None
        self._current: Delivery | None = None
        # Why the connection is being ended, set before it is closed.
        self._endReason: str | None = None

    # --- Lifecycle -------------------------------------------------------

    def start(self) -> None:
        """Listen on the port, or raise PortRefusedError naming who holds it."""
        if self.port in igtl_transport.contract.RESERVED_PORTS:
            raise igtl_transport.PortRefusedError(igtl_transport.reservedPortMessage(self.port))
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.bind((self.host, self.port))
        except OSError as error:
            listener.close()
            if (getattr(error, "winerror", None) in _PORT_HELD_WINERRORS
                    or error.errno in (errno.EADDRINUSE, errno.EACCES)):
                raise igtl_transport.PortRefusedError(igtl_transport.portInUseMessage(
                    self.port, igtl_transport.listeningProcessIds(self.port))) from error
            raise
        listener.listen(1)
        listener.settimeout(ACCEPT_POLL_SEC)
        self.port = listener.getsockname()[1]
        self._listener = listener
        self._thread = threading.Thread(target=self._serve, name=f"{self.consumer} link",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopRequested.set()
        self._end("this side stopped")
        with self._condition:
            self._condition.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=10.0)
            self._thread = None
        if self._listener is not None:
            self._listener.close()
            self._listener = None

    @property
    def connected(self) -> bool:
        return self._connection is not None

    # --- What the distributor asks ---------------------------------------

    def offer(self, delivery: Delivery) -> None:
        """Send this cube next. The same cube and work ID already here is not sent twice."""
        displaced = None
        with self._condition:
            if self._connection is None:
                return
            current, pending = self._current, self._pending
            if (current is not None and current.key == delivery.key) or (
                    pending is not None and pending.key == delivery.key):
                return
            displaced, self._pending = pending, delivery
            self._condition.notify_all()
        if displaced is not None:
            self._onSkipped(self, displaced, "a newer offer replaced it before it was sent")

    def disconnect(self, reason: str) -> None:
        """Close the client's connection, if any; the port goes on accepting."""
        self._end(reason)

    def sendControl(self, data: bytes) -> None:
        """Send a status or a reply before the next band; dropped if no client is connected."""
        with self._condition:
            if self._connection is None:
                return
            self._controls.append(data)
            self._condition.notify_all()

    def holds(self, sequence: int) -> bool:
        """Whether this link is sending, or about to send, the cube of `sequence`."""
        with self._condition:
            return any(delivery is not None and delivery.distributed.sequence == sequence
                       for delivery in (self._current, self._pending))

    def sendingSequence(self) -> int | None:
        """The sequence of the cube being sent now, or None."""
        with self._condition:
            return None if self._current is None else self._current.distributed.sequence

    def release(self, sequence: int, reason: str) -> None:
        """Give up sending the cube of `sequence`: ends the connection if it is being sent.

        Whether that cube is being sent and the end of that connection are
        decided in one step under the link's lock, so a connection that has
        moved on to another cube is never closed for this one (SLIA-047 review).
        """
        displaced = connection = None
        with self._condition:
            pending = self._pending
            if pending is not None and pending.distributed.sequence == sequence:
                displaced, self._pending = pending, None
            if self._current is not None and self._current.distributed.sequence == sequence:
                connection = self._markEnding(reason)
        if displaced is not None:
            self._onSkipped(self, displaced, reason)
        if connection is not None:
            _shutDown(connection)

    # --- The connection --------------------------------------------------

    def _markEnding(self, reason: str) -> socket.socket | None:
        """Under the link's lock: mark the connection as ending; the connection, or None."""
        connection = self._connection
        if connection is None:
            return None
        if self._endReason is None:
            self._endReason = reason
        self._condition.notify_all()
        return connection

    def _end(self, reason: str) -> None:
        """Close the connection, mid-frame if need be, so the client cannot misread what follows."""
        with self._condition:
            connection = self._markEnding(reason)
        if connection is not None:
            _shutDown(connection)

    def _serve(self) -> None:
        while not self._stopRequested.is_set():
            try:
                connection, address = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self._handle(connection, address)

    def _handle(self, connection: socket.socket, address) -> None:
        connection.settimeout(min(SEND_POLL_SEC, self.sendProgressTimeoutSec))
        with self._condition:
            self._connection = connection
            self._endReason = None
            self._controls.clear()
        self._report(f"{self.consumer} connected from {address[0]}:{address[1]} "
                     f"on {self.host}:{self.port}.")
        reader = threading.Thread(target=self._readIncoming, args=(connection,),
                                  name=f"{self.consumer} link reader", daemon=True)
        reader.start()
        try:
            self._onConnected(self)
            self._sendUntilClosed(connection)
        finally:
            with self._condition:
                self._connection = None
                reason = self._endReason or "it left"
                current, self._current = self._current, None
                pending, self._pending = self._pending, None
                self._controls.clear()
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            connection.close()
            reader.join(timeout=5.0)
            for delivery in (current, pending):
                if delivery is not None:
                    self._onSkipped(self, delivery, reason)
            del current, pending
            self._report(f"{self.consumer} disconnected: {reason}.")

    def _nextWork(self):
        """Wait for a control message or a delivery; None once the connection is ending."""
        with self._condition:
            while True:
                if self._endReason is not None or self._stopRequested.is_set():
                    return None
                if self._controls:
                    return self._controls.popleft()
                if self._pending is not None:
                    self._current, self._pending = self._pending, None
                    return self._current
                self._condition.wait(READ_POLL_SEC)

    def _sendUntilClosed(self, connection: socket.socket) -> None:
        while True:
            work = self._nextWork()
            if work is None:
                return
            try:
                if isinstance(work, Delivery):
                    self._sendDelivery(connection, work)
                else:
                    self._sendBytes(connection, work)
            except _Stalled:
                self._end(f"it read nothing for {self.sendProgressTimeoutSec:g} s, so the "
                          "connection was closed in the middle of a message")
                return
            except (_Ended, OSError):
                self._end("the connection was lost")
                return
            except Exception as error:  # One connection ends; the link goes on.
                self._report(f"{self.consumer}: sending failed ({error!r}).")
                self._end(f"sending failed ({error})")
                return
            finally:
                del work

    def _sendDelivery(self, connection: socket.socket, delivery: Delivery) -> None:
        started = time.monotonic()
        for bandIndex in range(delivery.distributed.cube.bands):
            # Status and replies go out between bands.
            while True:
                with self._condition:
                    control = self._controls.popleft() if self._controls else None
                if control is None:
                    break
                self._sendBytes(connection, control)
            self._sendBytes(connection, self._packBand(delivery, bandIndex))
        with self._condition:
            self._current = None
        self._onDelivered(self, delivery, time.monotonic() - started)

    def _sendBytes(self, connection: socket.socket, data: bytes) -> None:
        view = memoryview(data)
        position = 0
        lastProgress = time.monotonic()
        while position < len(view):
            if self._endReason is not None or self._stopRequested.is_set():
                raise _Ended(self._endReason or "stopped")
            try:
                position += connection.send(view[position:position + SEND_CHUNK_BYTES])
            except socket.timeout:
                if time.monotonic() - lastProgress >= self.sendProgressTimeoutSec:
                    raise _Stalled() from None
                continue
            lastProgress = time.monotonic()

    def _readIncoming(self, connection: socket.socket) -> None:
        """Read the client's messages in order until it leaves; a STRING goes to `onMessage`."""
        try:
            while True:
                header = receivedCube.parseHeader(self._receive(connection,
                                                                receivedCube.HEADER_SIZE))
                if header.bodySize > MAX_INCOMING_BODY_BYTES:
                    self._report(f"{self.consumer} sent a {header.messageType} of "
                                 f"{header.bodySize} bytes; the connection is closed.")
                    break
                body = self._receive(connection, header.bodySize)
                if header.messageType != "STRING":
                    self._report(f"{self.consumer} sent a {header.messageType} "
                                 f"'{header.deviceName}'; ignored.")
                    continue
                try:
                    message = receivedCube.parseStringMessage(header, body)
                except receivedCube.RefusedMessage as refusal:
                    self._report(f"{self.consumer} sent {refusal}; ignored.")
                    continue
                if self._onMessage is not None:
                    self._onMessage(self, message)
        except (OSError, _Ended):
            pass
        self._end("it left")

    def _receive(self, connection: socket.socket, size: int) -> bytes:
        data = bytearray()
        while len(data) < size:
            if self._stopRequested.is_set() or self._endReason is not None:
                raise _Ended("ending")
            try:
                chunk = connection.recv(size - len(data))
            except socket.timeout:
                continue
            if not chunk:
                raise _Ended("it left")
            data += chunk
        return bytes(data)
