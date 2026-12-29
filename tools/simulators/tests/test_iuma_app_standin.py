"""Tests for the stand-in for IUMA's acquisition app (SLIA-035, SLIA-036).

Every cube here is a test fixture: a few float32 or uint16 values in a
temporary folder that stand for no imagery. The messages are read off a raw
socket rather than through `pyigtl.OpenIGTLinkClient`, which keeps only the
latest message per device name and would hide exactly the dropped or doubled
bands these tests look for. HsCube messages are described by the recorder's
parser: pyigtl refuses to unpack a sub-volume, which is how the app sends a band.
"""

from __future__ import annotations

import contextlib
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

import numpy
import pyigtl

from stratum_sim import contract, igtl_recorder, igtl_transport, iuma_app_standin
from tests import support

# The app's device names and port offsets, from
# docs/hardware/acquisition_app_and_hardware.md section 4 (independent of the
# stand-in's own constants, so the two cannot drift together).
APP_DEVICE_NAMES = {0: "LiveView", 1: "Steroscopic", 2: "HsCube"}

FIXTURE_SAMPLES = 4
FIXTURE_LINES = 3
FIXTURE_WAVELENGTHS = (460.0, 465.0, 470.0, 475.0, 480.0)


# ENVI data types: 4 is float32 (IUMA's calibrated cube), 12 is uint16 (its raw
# cube), 2 is int16 (neither).
_ENVI_DTYPES = {4: "<f4", 12: "<u2", 2: "<i2"}


def writeFixtureCube(folder: Path, *, dataType: int = 4, name: str = "cube") -> tuple[Path, numpy.ndarray]:
    """Write a small ENVI BSQ cube and return its header and its (bands, lines, samples) values."""
    bands = len(FIXTURE_WAVELENGTHS)
    counts = numpy.arange(bands * FIXTURE_LINES * FIXTURE_SAMPLES).reshape(
        bands, FIXTURE_LINES, FIXTURE_SAMPLES)
    dtype = numpy.dtype(_ENVI_DTYPES[dataType])
    values = (counts / 100.0).astype(dtype) if dtype.kind == "f" else (counts * 7).astype(dtype)
    header = folder / f"{name}.hdr"
    header.write_text(
        "ENVI\n"
        f"samples = {FIXTURE_SAMPLES}\nlines = {FIXTURE_LINES}\nbands = {bands}\n"
        f"header offset = 0\nfile type = ENVI Standard\ndata type = {dataType}\n"
        "interleave = bsq\nbyte order = 0\n"
        "wavelength = {" + ", ".join(f"{value:g}" for value in FIXTURE_WAVELENGTHS) + "}\n",
        encoding="ascii",
    )
    values.tofile(folder / f"{name}.dat")
    return header, values


def receiveMessages(port: int, count: int, timeoutSec: float = 10.0) -> list:
    """Read `count` whole messages off the port, in arrival order."""
    deadline = time.monotonic() + timeoutSec
    messages = []
    with socket.create_connection(("127.0.0.1", port), timeout=timeoutSec) as stream:
        stream.settimeout(0.5)

        def receiveExactly(size: int) -> bytes:
            data = b""
            while len(data) < size:
                if time.monotonic() > deadline:
                    raise AssertionError(
                        f"Timed out on port {port} after {len(messages)} of {count} messages.")
                try:
                    chunk = stream.recv(size - len(data))
                except socket.timeout:
                    continue
                if not chunk:
                    raise AssertionError(f"Port {port} closed after {len(messages)} messages.")
                data += chunk
            return data

        while len(messages) < count:
            headerFields = pyigtl.MessageBase.parse_header(
                receiveExactly(pyigtl.MessageBase.IGTL_HEADER_SIZE))
            body = receiveExactly(headerFields["body_size"])
            message = pyigtl.MessageBase.create_message(headerFields["message_type"])
            message.unpack(headerFields, body)
            messages.append(message)
    return messages


def receiveRecords(port: int, count: int, timeoutSec: float = 10.0) -> list:
    """Read `count` whole messages off the port and describe each with the recorder.

    Returns (record, pixels) pairs in arrival order.
    """
    deadline = time.monotonic() + timeoutSec
    records = []
    with socket.create_connection(("127.0.0.1", port), timeout=timeoutSec) as stream:
        stream.settimeout(0.5)

        def receiveExactly(size: int) -> bytes:
            data = bytearray()
            while len(data) < size:
                if time.monotonic() > deadline:
                    raise AssertionError(
                        f"Timed out on port {port} after {len(records)} of {count} messages.")
                try:
                    chunk = stream.recv(size - len(data))
                except socket.timeout:
                    continue
                if not chunk:
                    raise AssertionError(f"Port {port} closed after {len(records)} messages.")
                data += chunk
            return bytes(data)

        while len(records) < count:
            header = igtl_recorder.parseHeader(receiveExactly(igtl_recorder.HEADER_SIZE))
            records.append(igtl_recorder.describeMessage(header, receiveExactly(header["bodySize"])))
    return records


def startedStandIn(cube, **options) -> iuma_app_standin.StandIn:
    """A start for `support.startOnFreePorts`: a stand-in serving from the base port."""
    standIn = iuma_app_standin.StandIn(cube, **options)
    standIn.start()
    return standIn


def startedServer(port: int) -> igtl_transport.ImageStreamServer:
    """A start for `support.startOnFreePorts`: an image stream server on the port."""
    server = igtl_transport.ImageStreamServer(port=port)
    server.start()
    return server


@contextlib.contextmanager
def heldPort(offset: int = 0):
    """A base port P with a socket listening on 127.0.0.1:P + offset until the block ends.

    The holder binds port 0, so no other socket can take its port between the
    choice and the bind. The ports from P up to P + offset - 1 were free while
    the holder listened; they are not held, since the start under test opens them.
    """
    for _attempt in range(50):
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            held = holder.getsockname()[1]
            base = held - offset
            if base < 1024 or base + 2 > 65535 or not _portsAreFree(range(base, held)):
                continue
            holder.listen(1)
            yield base
            return
    raise AssertionError(f"No port with {offset} free ports below it was found.")


def _portsAreFree(ports) -> bool:
    """Whether each port can be bound on 127.0.0.1 at this moment."""
    probes = []
    try:
        for port in ports:
            probe = socket.socket()
            probes.append(probe)
            probe.bind(("127.0.0.1", port))
    except OSError:
        return False
    finally:
        for probe in probes:
            probe.close()
    return True


class CubeReaderTest(unittest.TestCase):

    def test_readsAFloat32BsqCubeAsStored(self):
        with tempfile.TemporaryDirectory() as folder:
            header, values = writeFixtureCube(Path(folder))
            cube = iuma_app_standin.readCube(header)
            self.assertEqual(cube.bands.shape, values.shape)
            numpy.testing.assert_array_equal(numpy.asarray(cube.bands), values)
            self.assertEqual(cube.wavelengths, FIXTURE_WAVELENGTHS)
            self.assertEqual(cube.name, Path(folder).name)

    def test_readsAUint16BsqCubeAsStored(self):
        """The app's raw cube is uint16 (acquisition_app_and_hardware.md 4.1)."""
        with tempfile.TemporaryDirectory() as folder:
            header, values = writeFixtureCube(Path(folder), dataType=12)
            cube = iuma_app_standin.readCube(header)
            self.assertEqual(cube.bands.dtype, numpy.dtype("<u2"))
            numpy.testing.assert_array_equal(numpy.asarray(cube.bands), values)

    def test_refusesACubeThatIsNeitherFloat32NorUint16(self):
        with tempfile.TemporaryDirectory() as folder:
            header, _values = writeFixtureCube(Path(folder), dataType=2)
            with self.assertRaises(iuma_app_standin.CubeError) as raised:
                iuma_app_standin.readCube(header)
            self.assertIn("data type", str(raised.exception))

    def test_refusesADataFileOfTheWrongSize(self):
        with tempfile.TemporaryDirectory() as folder:
            header, _values = writeFixtureCube(Path(folder))
            with open(header.with_suffix(".dat"), "ab") as stream:
                stream.write(b"\0\0\0\0")
            with self.assertRaises(iuma_app_standin.CubeError):
                iuma_app_standin.readCube(header)


class BandListTest(unittest.TestCase):

    def test_bandNumbersAndRangesAreParsed(self):
        self.assertEqual(iuma_app_standin.parseBandList("5,17,80-84"),
                         {5, 17, 80, 81, 82, 83, 84})
        self.assertEqual(iuma_app_standin.parseBandList(""), set())

    def test_malformedBandListsAreRefused(self):
        for text in ("0", "5-3", "a", "3,,4", "-2"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                iuma_app_standin.parseBandList(text)


class StandInWireTest(unittest.TestCase):
    """What a client of each port receives from a running stand-in."""

    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.header, self.values = writeFixtureCube(Path(self._folder.name))
        cube = iuma_app_standin.readCube(self.header)
        self.standIn = support.startOnFreePorts(lambda basePort: startedStandIn(
            cube, basePort=basePort, frameRate=20.0, bandInterval=0.02, cubeInterval=60.0,
            dropBands={3}))
        self.basePort = self.standIn.basePort

    def tearDown(self):
        self.standIn.stop()
        self._folder.cleanup()

    def test_hsCubeSendsWholeCubeSubVolumes(self):
        """Each band as the app sends it: the whole cube declared, the band at its offset.

        The app's form is measured (acquisition_app_and_hardware.md 4.1). By
        default the stand-in also sends header version 2 with its metadata, so
        that its data stays marked simulated.
        """
        records = receiveRecords(self.basePort + 2, count=4)
        bands = len(FIXTURE_WAVELENGTHS)
        offsets = [record["image"]["subvolumeOffset"][2] for record, _pixels in records]
        self.assertEqual(offsets, [0, 1, 3, 4], "Band 3 was to be left out")
        for (record, pixels), offset in zip(records, offsets, strict=True):
            with self.subTest(band=offset + 1):
                self.assertEqual(record["deviceName"], APP_DEVICE_NAMES[2])
                self.assertTrue(record["crcMatches"])
                self.assertEqual(record["headerVersion"], 2)
                image = record["image"]
                self.assertEqual(image["size"], [FIXTURE_SAMPLES, FIXTURE_LINES, bands])
                self.assertEqual(image["subvolumeOffset"], [0, 0, offset])
                self.assertEqual(image["subvolumeSize"], [FIXTURE_SAMPLES, FIXTURE_LINES, 1])
                self.assertEqual(image["scalarType"], "float32")
                self.assertEqual(image["components"], 1)
                numpy.testing.assert_array_equal(pixels, self.values[offset])
                metadata = record["metadata"]
                self.assertEqual(metadata[contract.METADATA_BAND_NUMBER_KEY], str(offset + 1))
                self.assertEqual(float(metadata[contract.METADATA_WAVELENGTH_KEY]),
                                 FIXTURE_WAVELENGTHS[offset])
                self.assertEqual(metadata[contract.METADATA_DATA_ORIGIN_KEY], "simulated")
                self.assertIn("stand-in", metadata[contract.METADATA_SIMULATION_DETAIL_KEY])
                # The capture is its folder's name (SLIA-051).
                self.assertEqual(metadata["SLIAFlow.RecordedCapture"], self.header.parent.name)

    def test_liveViewAndStereoAreRgbFrames(self):
        for offset, width in ((0, FIXTURE_SAMPLES), (1, 2 * FIXTURE_SAMPLES)):
            with self.subTest(port=self.basePort + offset):
                message = receiveMessages(self.basePort + offset, count=1)[0]
                self.assertEqual(message.device_name, APP_DEVICE_NAMES[offset])
                self.assertIsInstance(message, pyigtl.ImageMessage)
                self.assertEqual(message.image.dtype, numpy.uint8)
                self.assertEqual(message.image.shape, (1, FIXTURE_LINES, width, 3))
                self.assertEqual(message.metadata[contract.METADATA_DATA_ORIGIN_KEY], "simulated")
                self.assertIn("stand-in", message.metadata[contract.METADATA_SIMULATION_DETAIL_KEY])


class StandInAppFormTest(unittest.TestCase):
    """The stand-in sending exactly what the app sends, and the app's raw pixel type."""

    def _sendOneCube(self, *, dataType=4, appHeader=False):
        with tempfile.TemporaryDirectory() as folder:
            header, values = writeFixtureCube(Path(folder), dataType=dataType)
            cube = iuma_app_standin.readCube(header)
            standIn = support.startOnFreePorts(lambda basePort: startedStandIn(
                cube, basePort=basePort, bandInterval=0.0, cubeInterval=60.0,
                appHeader=appHeader))
            try:
                records = receiveRecords(standIn.basePort + 2, count=len(FIXTURE_WAVELENGTHS))
            finally:
                standIn.stop()
        return records, values

    def test_eachCubeCarriesASenderCaptureIdOfItsOwn(self):
        """SLIA-047, contract section 5: the sender's own ID on every band, new for each cube."""
        with tempfile.TemporaryDirectory() as folder:
            header, _values = writeFixtureCube(Path(folder))
            cube = iuma_app_standin.readCube(header)
            standIn = support.startOnFreePorts(lambda basePort: startedStandIn(
                cube, basePort=basePort, bandInterval=0.0, cubeInterval=0.0))
            try:
                records = receiveRecords(standIn.basePort + 2,
                                         count=2 * len(FIXTURE_WAVELENGTHS))
            finally:
                standIn.stop()
        ids = [record["metadata"].get(contract.METADATA_SENDER_CAPTURE_ID_KEY)
               for record, _pixels in records]
        first, second = ids[:len(FIXTURE_WAVELENGTHS)], ids[len(FIXTURE_WAVELENGTHS):]
        self.assertEqual(len(set(first)), 1, ids)
        self.assertEqual(len(set(second)), 1, ids)
        self.assertNotEqual(first[0], second[0], "Two cubes were sent under one capture ID")
        self.assertRegex(first[0], r"^[0-9a-f]{32}$")

    def test_cubeCountSendsThatManyCubesThenNone(self):
        """SLIA-047 review: `--cube-count` sends each cube once, so a benchmark sees every cut."""
        with tempfile.TemporaryDirectory() as folder:
            header, values = writeFixtureCube(Path(folder))
            cube = iuma_app_standin.readCube(header)
            standIn = support.startOnFreePorts(lambda basePort: startedStandIn(
                cube, basePort=basePort, bandInterval=0.0, cubeInterval=0.0, cubeCount=1))
            try:
                records = receiveRecords(standIn.basePort + 2, count=len(FIXTURE_WAVELENGTHS))
                # A client that connects next gets nothing: the cube is not sent again.
                with self.assertRaisesRegex(AssertionError, "Timed out"):
                    receiveRecords(standIn.basePort + 2, count=1, timeoutSec=1.5)
            finally:
                standIn.stop()
        self.assertEqual([record["image"]["subvolumeOffset"][2] for record, _pixels in records],
                         list(range(len(FIXTURE_WAVELENGTHS))))
        for offset, (_record, pixels) in enumerate(records):
            numpy.testing.assert_array_equal(pixels, values[offset])
        self.assertEqual(iuma_app_standin._parseArguments(["--cube-count", "2"]).cube_count, 2)
        self.assertIsNone(iuma_app_standin._parseArguments([]).cube_count)
        with self.assertRaises(ValueError):
            iuma_app_standin.StandIn(cube, cubeCount=0)

    def test_appHeaderSendsVersion1WithoutMetadata(self):
        records, values = self._sendOneCube(appHeader=True)
        for offset, (record, pixels) in enumerate(records):
            with self.subTest(band=offset + 1):
                self.assertEqual(record["headerVersion"], 1)
                self.assertEqual(record["metadata"], {})
                self.assertEqual(record["timestamp"], 0)
                self.assertTrue(record["crcMatches"])
                self.assertEqual(record["image"]["subvolumeOffset"], [0, 0, offset])
                numpy.testing.assert_array_equal(pixels, values[offset])

    def test_uint16CubeIsSentAsUint16(self):
        records, values = self._sendOneCube(dataType=12, appHeader=True)
        for offset, (record, pixels) in enumerate(records):
            with self.subTest(band=offset + 1):
                self.assertEqual(record["image"]["scalarType"], "uint16")
                self.assertEqual(record["image"]["endianness"], "little")
                numpy.testing.assert_array_equal(pixels, values[offset])

    def test_appHeaderIsOfferedOnTheCommandLine(self):
        arguments = iuma_app_standin._parseArguments(["--app-header"])
        self.assertTrue(arguments.app_header)
        self.assertFalse(iuma_app_standin._parseArguments([]).app_header)


class _FailingSocket:
    def sendall(self, data):
        raise ConnectionResetError("The client left during the write.")


class _AcceptingSocket:
    def __init__(self):
        self.data = b""

    def sendall(self, data):
        self.data += data


class _ClientLeavesDuringTheWrite:
    """A HsCube server whose client leaves while the first band is written.

    pyigtl takes a message off its queue before writing it, so nothing is
    pending afterwards, although nothing was written.
    """

    pendingMessageCount = 0
    writtenMessageCount = 0

    def __init__(self):
        self.isConnected = True

    def sendImageSlab(self, band, **_message):
        self.isConnected = False
        return True


class BandDeliveryTest(unittest.TestCase):
    """A band counts as sent only once it was written to the connection in full."""

    def test_aBandWhoseWriteFailedIsNotReportedAsSent(self):
        with tempfile.TemporaryDirectory() as folder:
            header, _values = writeFixtureCube(Path(folder))
            lines = []
            standIn = iuma_app_standin.StandIn(iuma_app_standin.readCube(header),
                                               bandInterval=0.0, cubeInterval=0.0)

            def report(line):
                lines.append(line)
                if line.startswith("HsCube: sent"):
                    standIn.stop()

            standIn._report = report
            standIn._sendCubes(_ClientLeavesDuringTheWrite())
        self.assertIn(f"HsCube: sent 0 of {len(FIXTURE_WAVELENGTHS)} bands.", lines)


class ImageStreamServerDeliveryTest(unittest.TestCase):
    """What the transport tells a producer about the messages it queued."""

    def setUp(self):
        self.server = support.startOnFreePorts(startedServer)
        self.addCleanup(self.server.stop)
        self.pyigtlServer = self.server._server

    def _queue(self):
        message = igtl_transport.buildImageMessage(
            numpy.zeros((1, FIXTURE_LINES, FIXTURE_SAMPLES), dtype=numpy.float32), "HsCube", {})
        self.pyigtlServer.send_message(message, wait=False)

    def test_onlyAWriteThatCompletedCountsAsWritten(self):
        self._queue()
        with self.assertRaises(ConnectionResetError):
            self.pyigtlServer._send_queued_message_from_socket(_FailingSocket())
        # The queue is empty all the same: pyigtl took the message off first.
        self.assertEqual(self.server.pendingMessageCount, 0)
        self.assertEqual(self.server.writtenMessageCount, 0)

        self._queue()
        accepting = _AcceptingSocket()
        self.assertTrue(self.pyigtlServer._send_queued_message_from_socket(accepting))
        self.assertTrue(accepting.data)
        self.assertEqual(self.server.writtenMessageCount, 1)

    def test_cubeWriteKeepsSendingAfterPartialProgress(self):
        self.pyigtlServer.sendProgressTimeoutSec = 5.0
        self._queue()
        expected = self.pyigtlServer.outgoing_messages[0].pack()
        sent = bytearray()

        def sendPartial(view):
            self.assertEqual(len(view), len(expected) - len(sent))
            sent.extend(view[:7])
            return min(7, len(view))

        stream = Mock(spec=socket.socket)
        stream.gettimeout.return_value = 0.01
        stream.send.side_effect = sendPartial
        self.assertTrue(self.pyigtlServer._send_queued_message_from_socket(stream))
        self.assertEqual(sent, expected)
        self.assertEqual(self.server.writtenMessageCount, 1)
        self.assertEqual([call.args for call in stream.settimeout.call_args_list],
                         [(5.0,), (0.01,)])
        stream.sendall.assert_not_called()

    def test_cubeWriteStallDoesNotCountAsWritten(self):
        self.pyigtlServer.sendProgressTimeoutSec = 5.0
        self._queue()
        stream = Mock(spec=socket.socket)
        stream.gettimeout.return_value = 0.01
        stream.send.side_effect = [7, socket.timeout("no write progress")]
        with self.assertRaises(socket.timeout):
            self.pyigtlServer._send_queued_message_from_socket(stream)
        self.assertEqual(stream.send.call_count, 2)
        self.assertEqual(self.server.writtenMessageCount, 0)
        stream.settimeout.assert_called_with(0.01)

    def test_messagesQueuedForAClientThatLeftAreNotKeptForTheNext(self):
        self._queue()
        self._queue()
        self.assertEqual(self.server.pendingMessageCount, 2)
        # What pyigtl calls when a read or a write to its client fails.
        self.pyigtlServer._communication_error_occurred()
        self.assertEqual(self.server.pendingMessageCount, 0)


class StandInOutputTest(unittest.TestCase):

    def test_everyLineItPrintsSaysItIsAStandIn(self):
        with tempfile.TemporaryDirectory() as folder:
            header, _values = writeFixtureCube(Path(folder))
            basePort, completed = support.startOnFreePorts(support.startedStandInProcess(header))
        self.assertEqual(completed.returncode, 0, support.describeRun(completed))
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        self.assertTrue(lines, "The stand-in printed nothing")
        for line in lines + [line for line in completed.stderr.splitlines() if line.strip()]:
            with self.subTest(line=line):
                self.assertTrue(line.startswith("[stand-in]"), line)
        banner = " ".join(lines[:3])
        self.assertIn("stand-in for IUMA's acquisition app", banner)
        self.assertIn("not IUMA's app", banner)
        for offset, deviceName in APP_DEVICE_NAMES.items():
            self.assertIn(f"{deviceName} on 127.0.0.1:{basePort + offset}", completed.stdout)


class PortRetryTest(unittest.TestCase):
    """Starts on ports chosen by `freeBasePort()` move off a port that was taken (SLIA-056).

    Another process can take one of the ports between the choice and the start.
    Here a socket listening on 127.0.0.1 takes it, and the port chooser is told
    to return that port.
    """

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.header, _values = writeFixtureCube(Path(folder.name))
        self.cube = iuma_app_standin.readCube(self.header)

    def startedStandIn(self, basePort):
        return startedStandIn(self.cube, basePort=basePort, bandInterval=0.0, cubeInterval=60.0)

    def starts(self):
        """Each kind of start: (start, the base port it opened, how to stop it).

        The base port of a stand-in process also checks that the run that moved
        ports went well, since a process that ends returns rather than raises.
        """
        def processBasePort(started):
            basePort, completed = started
            self.assertEqual(completed.returncode, 0, support.describeRun(completed))
            return basePort

        return {
            "stand-in process": (support.startedStandInProcess(self.header),
                                 processBasePort, lambda started: None),
            "StandIn": (self.startedStandIn, lambda standIn: standIn.basePort,
                        lambda standIn: standIn.stop()),
            "ImageStreamServer": (startedServer, lambda server: server.port,
                                  lambda server: server.stop()),
        }

    def test_eachStartMovesOffATakenPort(self):
        for name, (start, portOf, stop) in self.starts().items():
            with self.subTest(start=name), heldPort() as held:
                choices = []

                def choosePort(choices=choices, held=held):
                    choices.append(held if not choices else support.freeBasePort())
                    return choices[-1]

                retries = []
                started = support.startOnFreePorts(start, choosePort=choosePort,
                                                   report=retries.append)
                try:
                    shown = "\n".join(retries) or "(no retry)"
                    self.assertNotEqual(portOf(started), held, shown)
                    # A fresh port can be taken too, so at least one retry, and the
                    # first is this test's own.
                    self.assertGreaterEqual(len(retries), 1, shown)
                    self.assertIn(f"127.0.0.1:{held} is already being served", retries[0], shown)
                    self.assertIn("(2 of 3)", retries[0], shown)
                finally:
                    stop(started)

    def test_aStandInTakenAtItsThirdPortLetsTheFirstTwoGo(self):
        with heldPort(offset=2) as base:
            choices = []
            released = {}

            def choosePort():
                if len(choices) == 1:
                    # After the refused start and before the retry, whose fresh
                    # ports could overlap these two and would then hold them.
                    released.update((port, _portsAreFree([port])) for port in (base, base + 1))
                choices.append(base if not choices else support.freeBasePort())
                return choices[-1]

            retries = []
            standIn = support.startOnFreePorts(self.startedStandIn, choosePort=choosePort,
                                               report=retries.append)
            try:
                shown = "\n".join(retries) or "(no retry)"
                self.assertNotEqual(standIn.basePort, base, shown)
                self.assertGreaterEqual(len(retries), 1, shown)
                self.assertIn(f"127.0.0.1:{base + 2} is already being served", retries[0], shown)
                # The refused start closed the listeners it had opened on the first two.
                self.assertEqual(released, {base: True, base + 1: True}, shown)
            finally:
                standIn.stop()

    def test_eachStartGivesUpAfterThreeTakenStarts(self):
        for name, (start, _portOf, _stop) in self.starts().items():
            with self.subTest(start=name), heldPort() as held:
                choices = []

                def choosePort(choices=choices, held=held):
                    choices.append(held)
                    return held

                retries = []
                with self.assertRaises(AssertionError) as failed:
                    support.startOnFreePorts(start, choosePort=choosePort, report=retries.append)
                message = str(failed.exception)
                # Three starts, as SLIA-054 set, whatever START_ATTEMPTS says.
                self.assertEqual(len(choices), 3, message)
                self.assertEqual(message.count(f"127.0.0.1:{held} is already being served"),
                                 3, message)
                self.assertEqual(len(retries), 2, "\n".join(retries))
                self.assertIn("(2 of 3)", retries[0])
                self.assertIn("(3 of 3)", retries[1])

    def test_aFailureThatIsNotATakenPortIsNotRetried(self):
        reservedPort = min(contract.RESERVED_PORTS)
        failures = {
            "not a port error": (ValueError, lambda _port: int("not a port")),
            "reserved port": (igtl_transport.PortRefusedError,
                              lambda _port: startedServer(reservedPort)),
        }
        for name, (expected, start) in failures.items():
            with self.subTest(failure=name):
                calls = []
                retries = []

                def counted(port, start=start, calls=calls):
                    calls.append(port)
                    return start(port)

                with self.assertRaises(expected):
                    support.startOnFreePorts(counted, report=retries.append)
                self.assertEqual(len(calls), 1, "\n".join(retries))
                self.assertEqual(retries, [])

    def test_aFailedStandInRunShowsItsExitCodeAndOutput(self):
        with heldPort() as held:
            # The port is taken on purpose, so it is run directly, never retried.
            completed = support.runStandInProcess(self.header, held)
        message = support.describeRun(completed)
        self.assertIn("exit code 1", message)
        self.assertIn(f"127.0.0.1:{held} is already being served", message)
        self.assertIn("stderr:", message)

        message = support.describeRun(subprocess.CompletedProcess(
            ["helper"], 3, stdout="a line on stdout\n", stderr="a line on stderr\n"))
        for expected in ("exit code 3", "a line on stdout", "a line on stderr"):
            self.assertIn(expected, message)


if __name__ == "__main__":
    unittest.main()
