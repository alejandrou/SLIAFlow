"""The distributor, end to end on 127.0.0.1 (SLIA-047 acceptance criteria).

The expected values come from the processing contract
(docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md) and from the cubes the
tests write, never from what the distributor reports. Every cube is a
placeholder test fixture standing for no imagery.
"""

from __future__ import annotations

import re
import socket
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

import numpy

from stratum_processing import distributor, links, protocol

from . import support

ID = re.compile(r"^[0-9a-f]{32}$")


class DistributorTestCase(unittest.TestCase):
    """A distributor on free ports, with a report kept per test."""

    def startDistributor(self, appPort: int, **settings) -> distributor.Distributor:
        self.report: list = []
        options = dict(appPort=appPort, slicerPort=0, uc1Port=0, uc2Port=0)
        options.update(settings)
        running = distributor.Distributor(distributor.DistributorSettings(**options),
                                          report=self.report.append)
        running.start()
        self.addCleanup(running.stop)
        return running

    def connect(self, running, consumer: str, **options) -> support.Consumer:
        client = support.Consumer(running.links[consumer].port, **options)
        self.addCleanup(client.close)
        return client

    def connectAll(self, running) -> dict:
        clients = {consumer: self.connect(running, consumer)
                   for consumer in (protocol.SLICER, protocol.UC1, protocol.UC2)}
        # Each link reports its client before anything is sent to it.
        deadline = time.monotonic() + support.WAIT_SEC
        while not all(link.connected for link in running.links.values()):
            self.assertLess(time.monotonic(), deadline, "A consumer was never served")
            time.sleep(0.01)
        return clients

    def standIn(self, values: numpy.ndarray, *options: str) -> support.StandInProcess:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        header = support.writeFixtureCube(Path(folder.name) / "cube", values)
        process = support.StandInProcess(header, "--band-interval", "0", *options)
        self.addCleanup(process.stop)
        return process

    def rawSender(self) -> support.RawSender:
        sender = support.RawSender()
        self.addCleanup(sender.close)
        return sender

    def skippedStatuses(self, client) -> list:
        return [message for message in client.strings(protocol.STATUS_DEVICE_NAME)
                if message.metadata.get(protocol.STATE_KEY) == protocol.STATE_SKIPPED]

    def waitUntil(self, predicate, description: str) -> None:
        deadline = time.monotonic() + support.WAIT_SEC
        while not predicate():
            self.assertLess(time.monotonic(), deadline, f"Timed out waiting for {description}")
            time.sleep(0.01)


class DeliveryTests(DistributorTestCase):
    def test_threeConsumersGetTheCubeWithOneCaptureId(self) -> None:
        """Criterion 1: every band, byte for byte as on disk, one capture ID for all three."""
        values = support.fixtureCube(5)
        sender = self.rawSender()
        running = self.startDistributor(sender.port)
        clients = self.connectAll(running)
        # The stand-in's form, sent by a test sender so that the cube follows the clients.
        sender.send(*[support.packedBand(values, number, metadata={
            "SLIAFlow.DataOrigin": "simulated", "SLIAFlow.WavelengthNm": f"{wavelength:g}"})
            for number, wavelength in zip(range(1, 6), support.FIXTURE_WAVELENGTHS, strict=True)])
        captureIds = set()
        for consumer, client in clients.items():
            with self.subTest(consumer=consumer):
                client.waitFor(lambda c: len(c.cubes()) == 1, f"one cube at {consumer}")
                _metadata, bands, received = client.cubes()[0]
                numpy.testing.assert_array_equal(received, values)
                self.assertEqual(received.dtype, numpy.float32)
                for number, band in enumerate(bands, start=1):
                    self.assertEqual(band.deviceName, "HsCube")
                    self.assertEqual(band.headerVersion, 2)
                    self.assertEqual(band.size, (4, 3, 5))
                    metadata = band.metadata
                    self.assertEqual(metadata["SLIAFlow.ContractVersion"], "1.0")
                    self.assertEqual(metadata["SLIAFlow.BandNumber"], str(number))
                    self.assertEqual(float(metadata["SLIAFlow.WavelengthNm"]),
                                     support.FIXTURE_WAVELENGTHS[number - 1])
                    self.assertRegex(metadata["SLIAFlow.CaptureId"], ID)
                    captureIds.add(metadata["SLIAFlow.CaptureId"])
                    # Automatic work carries the capture ID as its work ID (contract 2).
                    expectedWorkId = (None if consumer == protocol.SLICER
                                      else metadata["SLIAFlow.CaptureId"])
                    self.assertEqual(metadata.get("SLIAFlow.WorkId"), expectedWorkId)
        self.assertEqual(len(captureIds), 1, captureIds)

    def test_eachReceptionGetsANewCaptureId(self) -> None:
        """Criterion 2: one cube sent twice is two captures."""
        values = support.fixtureCube(5)
        standIn = self.standIn(values, "--cube-interval", "0.5", "--app-header")
        running = self.startDistributor(standIn.cubePort)
        slicer = self.connect(running, protocol.SLICER)
        slicer.waitFor(lambda c: len(c.cubes()) >= 2, "two cubes")
        (first, _bands, one), (second, _others, two) = slicer.cubes()[:2]
        numpy.testing.assert_array_equal(one, values)
        numpy.testing.assert_array_equal(two, values)
        self.assertNotEqual(first["SLIAFlow.CaptureId"], second["SLIAFlow.CaptureId"])

    def test_lateConsumerGetsTheLastCubeWithItsCaptureId(self) -> None:
        """Criterion 4: a client connecting after the cube gets it once, with its capture ID."""
        values = support.fixtureCube(5)
        sender = self.rawSender()
        running = self.startDistributor(sender.port)
        early = self.connect(running, protocol.SLICER)
        sender.send(*[support.packedBand(values, number) for number in range(1, 6)])
        early.waitFor(lambda c: len(c.cubes()) == 1, "the cube at Slicer")
        captureId = early.cubes()[0][0]["SLIAFlow.CaptureId"]
        early.close()

        for consumer in (protocol.SLICER, protocol.UC1):
            with self.subTest(consumer=consumer):
                late = self.connect(running, consumer)
                late.waitFor(lambda c: len(c.cubes()) == 1, f"the cube at a late {consumer}")
                metadata, _bands, received = late.cubes()[0]
                numpy.testing.assert_array_equal(received, values)
                self.assertEqual(metadata["SLIAFlow.CaptureId"], captureId)
                if consumer == protocol.UC1:
                    self.assertEqual(metadata["SLIAFlow.WorkId"], captureId)
                time.sleep(0.5)
                self.assertEqual(len(late.cubes()), 1, "The last cube was sent twice")

    def test_consumerLeavingMidCubeDoesNotStopTheOthers(self) -> None:
        """Criterion 5: UC1 leaves after one band; Slicer and UC2 get the whole cube."""
        # 16 MB a band, so that the cube cannot fit in the sockets' buffers.
        values = support.fixtureCube(8, lines=2048, samples=2048)
        sender = self.rawSender()
        running = self.startDistributor(sender.port)
        clients = self.connectAll(running)
        sender.send(*[support.packedBand(values, number) for number in range(1, 9)])
        clients[protocol.UC1].waitFor(lambda c: len(c.bands()) >= 1, "UC1's first band")
        clients[protocol.UC1].close()
        for consumer in (protocol.SLICER, protocol.UC2):
            with self.subTest(consumer=consumer):
                clients[consumer].waitFor(lambda c: len(c.cubes()) == 1, f"the cube at {consumer}")
                numpy.testing.assert_array_equal(clients[consumer].cubes()[0][2], values)
        slicer = clients[protocol.SLICER]
        slicer.waitFor(lambda c: any(message.metadata.get("SLIAFlow.Consumer") == "UC1"
                                     for message in self.skippedStatuses(c)),
                       "the report that UC1 did not get the cube")

    def test_aReplayNeverOvertakesANewerCube(self) -> None:
        """Contract section 10: a late Slicer's replay of cube A cannot arrive after a newer B.

        Cube B is sent while the replay of A is being offered. A distributor that
        offers in order keeps B waiting until A's replay is offered, so A can only
        be replaced by B, never B by A.
        """
        cubeA = support.fixtureCube(3, value=1.0)
        cubeB = support.fixtureCube(3, value=2.0)
        sender = self.rawSender()
        running = self.startDistributor(sender.port)
        sender.send(*[support.packedBand(cubeA, number) for number in (1, 2, 3)])
        self.waitUntil(lambda: running.completedCount == 1, "cube A")
        link = running.links[protocol.SLICER]
        realOffer = link.offer

        def offerWhileBArrives(delivery) -> None:
            link.offer = realOffer
            sender.send(*[support.packedBand(cubeB, number) for number in (1, 2, 3)])
            deadline = time.monotonic() + 1.0
            while running.completedCount < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            realOffer(delivery)

        link.offer = offerWhileBArrives
        slicer = self.connect(running, protocol.SLICER)
        self.waitUntil(lambda: running.completedCount == 2, "cube B")
        slicer.waitFor(lambda c: any(numpy.array_equal(cube[2], cubeB) for cube in c.cubes()),
                       "cube B at Slicer")
        time.sleep(0.5)
        numpy.testing.assert_array_equal(slicer.cubes()[-1][2], cubeB)

    def test_utf8TextTravelsUnchanged(self) -> None:
        """Contract section 14: free text, here not ASCII, reaches every consumer as sent."""
        values = support.fixtureCube(3)
        detail = "Calibración de prueba, 25 °C"
        sender = self.rawSender()
        running = self.startDistributor(sender.port)
        clients = self.connectAll(running)
        sender.send(*[support.packBandWithOwnMetadata(values, number, {
            "SLIAFlow.DataOrigin": "simulated", "SLIAFlow.SimulationDetail": detail})
            for number in (1, 2, 3)])
        for consumer, client in clients.items():
            with self.subTest(consumer=consumer):
                client.waitFor(lambda c: len(c.cubes()) == 1, f"the cube at {consumer}")
                for band in client.cubes()[0][1]:
                    self.assertEqual(band.metadata["SLIAFlow.SimulationDetail"], detail)

    def test_wavelengthTravelsAsDeclared(self) -> None:
        """Contract sections 2 and 3: the declared wavelength, every digit; none where none was."""
        values = support.fixtureCube(3)
        declared = ("612.345678", None, "470")
        sender = self.rawSender()
        running = self.startDistributor(sender.port)
        clients = self.connectAll(running)
        sender.send(*[support.packedBand(values, number, metadata={
            "SLIAFlow.DataOrigin": "simulated",
            **({} if text is None else {"SLIAFlow.WavelengthNm": text})})
            for number, text in zip((1, 2, 3), declared, strict=True)])
        for consumer, client in clients.items():
            with self.subTest(consumer=consumer):
                client.waitFor(lambda c: len(c.cubes()) == 1, f"the cube at {consumer}")
                self.assertEqual(tuple(band.metadata.get("SLIAFlow.WavelengthNm")
                                       for band in client.cubes()[0][1]), declared)

    def test_originTravelsUnchanged(self) -> None:
        """Criterion 6: simulated from the stand-in, received from its app form."""
        values = support.fixtureCube(5)
        for appHeader in (False, True):
            with self.subTest(appHeader=appHeader):
                options = ("--app-header",) if appHeader else ()
                standIn = self.standIn(values, "--cube-interval", "600", *options)
                running = self.startDistributor(standIn.cubePort)
                slicer = self.connect(running, protocol.SLICER)
                slicer.waitFor(lambda c: len(c.cubes()) == 1, "the stand-in's cube")
                metadata = slicer.cubes()[0][0]
                if appHeader:
                    self.assertEqual(metadata["SLIAFlow.DataOrigin"], "received")
                    self.assertNotIn("SLIAFlow.SimulationDetail", metadata)
                    self.assertNotIn("SLIAFlow.SenderCaptureId", metadata)
                    self.assertNotIn("SLIAFlow.WavelengthNm", metadata)
                else:
                    self.assertEqual(metadata["SLIAFlow.DataOrigin"], "simulated")
                    self.assertIn("stand-in", metadata["SLIAFlow.SimulationDetail"])
                    self.assertRegex(metadata["SLIAFlow.SenderCaptureId"], ID)
                running.stop()
                standIn.stop()


class IncompleteCubeTests(DistributorTestCase):
    def test_incompleteCubeReachesNobodyAndItsBandsAreNamed(self) -> None:
        """Criterion 3: the stand-in leaves out band 3; nobody gets a cube, Slicer is told why."""
        values = support.fixtureCube(5)
        standIn = self.standIn(values, "--cube-interval", "600", "--drop-bands", "3")
        running = self.startDistributor(standIn.cubePort)
        clients = self.connectAll(running)
        slicer = clients[protocol.SLICER]
        slicer.waitFor(lambda c: self.skippedStatuses(c), "the dropped cube's status")
        (status,) = self.skippedStatuses(slicer)
        self.assertIn("Missing bands: 3.", status.metadata["SLIAFlow.Reason"])
        self.assertIn("received 1-2, 4-5", status.metadata["SLIAFlow.Reason"])
        self.assertNotIn("SLIAFlow.CaptureId", status.metadata)
        time.sleep(0.5)
        for consumer, client in clients.items():
            with self.subTest(consumer=consumer):
                self.assertEqual(client.bands(), [], f"{consumer} received an incomplete cube")

    def test_aRefusedBandDropsThePartialCube(self) -> None:
        """Contract section 5: band 1, a message whose CRC fails, bands 2 and 3: no cube."""
        values = support.fixtureCube(3)
        sender = self.rawSender()
        running = self.startDistributor(sender.port)
        clients = self.connectAll(running)
        corrupt = bytearray(support.packedBand(values, 2))
        corrupt[-1] ^= 0xFF
        sender.send(support.packedBand(values, 1), bytes(corrupt),
                    support.packedBand(values, 2), support.packedBand(values, 3))
        slicer = clients[protocol.SLICER]
        slicer.waitFor(lambda c: len(self.skippedStatuses(c)) >= 2, "two dropped statuses")
        reasons = [status.metadata["SLIAFlow.Reason"] for status in self.skippedStatuses(slicer)]
        self.assertIn("Missing bands: 2-3.", reasons[0])
        self.assertIn("CRC", reasons[0])
        self.assertIn("Missing bands: 1.", reasons[1])
        time.sleep(0.5)
        for consumer, client in clients.items():
            with self.subTest(consumer=consumer):
                self.assertEqual(client.bands(), [], f"{consumer} received the partial cube")

        # Reception resumes at a valid band 1.
        sender.send(*[support.packedBand(values, number) for number in (1, 2, 3)])
        for consumer, client in clients.items():
            with self.subTest(consumer=consumer):
                client.waitFor(lambda c: len(c.cubes()) == 1, f"the next cube at {consumer}")
                numpy.testing.assert_array_equal(client.cubes()[0][2], values)

    def test_aBandOfAnotherDeviceIsNoPartOfTheCube(self) -> None:
        """Contract sections 3 and 5: HsCube 1, OtherImage 2, HsCube 3 is no cube."""
        values = support.fixtureCube(3)
        sender = self.rawSender()
        running = self.startDistributor(sender.port)
        clients = self.connectAll(running)
        sender.send(support.packedBand(values, 1),
                    support.packedBand(values, 2, deviceName="OtherImage"),
                    support.packedBand(values, 3))
        slicer = clients[protocol.SLICER]
        slicer.waitFor(lambda c: self.skippedStatuses(c), "the dropped cube's status")
        reason = self.skippedStatuses(slicer)[0].metadata["SLIAFlow.Reason"]
        self.assertIn("Missing bands: 2-3.", reason)
        self.assertIn("OtherImage", reason)
        time.sleep(0.5)
        for consumer, client in clients.items():
            with self.subTest(consumer=consumer):
                self.assertEqual(client.bands(), [], f"{consumer} received a mixed cube")

    def test_mixedCaptureReachesNobody(self) -> None:
        """Criterion 9 through the distributor: A1, A3, B2 then A1, A3, B1, B2, B3."""
        captureA = support.fixtureCube(3, value=1.0)
        captureB = support.fixtureCube(3, value=2.0)
        sender = self.rawSender()
        running = self.startDistributor(sender.port)
        clients = self.connectAll(running)
        sender.send(support.packedBand(captureA, 1), support.packedBand(captureA, 3),
                    support.packedBand(captureB, 2))
        slicer = clients[protocol.SLICER]
        slicer.waitFor(lambda c: len(self.skippedStatuses(c)) >= 1, "A's dropped status")
        sender.disconnect()
        slicer.waitFor(lambda c: len(self.skippedStatuses(c)) >= 2, "B's dropped status")
        reasons = [status.metadata["SLIAFlow.Reason"] for status in self.skippedStatuses(slicer)]
        self.assertIn("Missing bands: 2.", reasons[0])
        self.assertIn("Missing bands: 1, 3.", reasons[1])
        for consumer, client in clients.items():
            with self.subTest(consumer=consumer):
                self.assertEqual(client.bands(), [], f"{consumer} received a mixed cube")

        sender.send(*[support.packedBand(captureA, number) for number in (1, 3)],
                    *[support.packedBand(captureB, number) for number in (1, 2, 3)])
        for consumer, client in clients.items():
            with self.subTest(consumer=consumer):
                client.waitFor(lambda c: len(c.cubes()) == 1, f"capture B at {consumer}")
                numpy.testing.assert_array_equal(client.cubes()[0][2], captureB)
                self.assertEqual(len(client.bands()), 3, "Bands of A were sent too")


class SlowConsumerTests(DistributorTestCase):
    def test_stalledConsumerIsCutAndTheOthersGetEveryCube(self) -> None:
        """Criterion 11, small: UC2 reads nothing while four cubes go out."""
        cubes = [support.fixtureCube(6, lines=1024, samples=1024, value=float(index))
                 for index in range(4)]
        sender = self.rawSender()
        running = self.startDistributor(sender.port, sendProgressTimeoutSec=0.5)
        clients = self.connectAll(running)
        clients[protocol.UC2].pause()
        for values in cubes:
            sender.send(*[support.packedBand(values, number) for number in range(1, 7)])
        for consumer in (protocol.SLICER, protocol.UC1):
            with self.subTest(consumer=consumer):
                client = clients[consumer]
                client.waitFor(lambda c: len(c.cubes()) == len(cubes), f"every cube at {consumer}")
                for (_metadata, _bands, received), values in zip(client.cubes(), cubes,
                                                                  strict=True):
                    numpy.testing.assert_array_equal(received, values)
        slicer = clients[protocol.SLICER]
        slicer.waitFor(lambda c: any(message.metadata.get("SLIAFlow.Consumer") == "UC2"
                                     for message in self.skippedStatuses(c)),
                       "the report that UC2 was cut off")
        report = next(message for message in self.skippedStatuses(slicer)
                      if message.metadata.get("SLIAFlow.Consumer") == "UC2")
        self.assertRegex(report.metadata["SLIAFlow.CaptureId"], ID)
        self.assertEqual(report.metadata["SLIAFlow.WorkId"], report.metadata["SLIAFlow.CaptureId"])
        self.assertLessEqual(running.peakHeldCubes, distributor.MAX_CUBES)
        # Every capture completed while UC2 was connected reached it whole or was
        # reported. One completed after it was cut off is not owed to it: an
        # absent consumer gets the newest cube when it connects (contract 10).
        # The distributor's own log orders the two events; the IDs come from UC1.
        time.sleep(1.0)
        reported = {message.metadata["SLIAFlow.CaptureId"] for message in self.skippedStatuses(slicer)
                    if message.metadata.get("SLIAFlow.Consumer") == "UC2"}
        received = {metadata["SLIAFlow.CaptureId"]
                    for metadata, _bands, _values in clients[protocol.UC2].cubes()}
        cutOff = next(index for index, line in enumerate(self.report)
                      if line.startswith("UC2 disconnected"))
        owed = {metadata["SLIAFlow.CaptureId"]
                for metadata, _bands, _values in clients[protocol.UC1].cubes()
                if any(index < cutOff and metadata["SLIAFlow.CaptureId"] in line
                       and line.startswith("Cube complete") for index, line in enumerate(self.report))}
        self.assertTrue(owed, "No capture completed while UC2 was connected")
        self.assertEqual(owed - received - reported, set(),
                         "A capture UC2 missed while connected was not reported")

    def test_onlyOneCubeOlderThanTheNewestIsStillSent(self) -> None:
        """Contract 13: UC2 sending A and UC1 sending B when C completes; A is released, B kept."""
        cubes = [support.fixtureCube(6, lines=1024, samples=1024, value=float(index))
                 for index in range(3)]
        sender = self.rawSender()
        # Long enough that no stall is detected: only the release may cut a consumer.
        running = self.startDistributor(sender.port, sendProgressTimeoutSec=60.0)
        clients = self.connectAll(running)
        slicer, uc1, uc2 = (clients[consumer] for consumer in
                            (protocol.SLICER, protocol.UC1, protocol.UC2))
        served = running.links

        def send(values) -> None:
            sender.send(*[support.packedBand(values, number) for number in range(1, 7)])

        uc2.pause()
        send(cubes[0])
        self.waitUntil(lambda: served[protocol.UC2].sendingSequence() == 1, "UC2 sending A")
        uc1.waitFor(lambda c: len(c.cubes()) == 1, "A at UC1")
        uc1.pause()
        send(cubes[1])
        self.waitUntil(lambda: served[protocol.UC1].sendingSequence() == 2, "UC1 sending B")
        slicer.waitFor(lambda c: len(c.cubes()) == 2, "B at Slicer")
        captureA = slicer.cubes()[0][0]["SLIAFlow.CaptureId"]
        send(cubes[2])
        self.waitUntil(lambda: any(line.startswith("UC2 disconnected") for line in self.report),
                       "UC2's connection, sending A, to be closed")
        line = next(line for line in self.report if line.startswith("UC2 disconnected"))
        self.assertIn(distributor.OLDER_RELEASED_REASON, line)
        self.assertTrue(served[protocol.UC1].connected, "UC1, sending B, was cut")
        self.assertEqual(served[protocol.UC1].sendingSequence(), 2)
        slicer.waitFor(lambda c: any(
            message.metadata.get("SLIAFlow.Consumer") == "UC2"
            and message.metadata.get("SLIAFlow.CaptureId") == captureA
            for message in self.skippedStatuses(c)), "the report that UC2 did not get A")
        self.waitUntil(lambda: 1 not in [buffer.sequence for buffer in running.heldCubes()],
                       "A's memory to be given back")
        uc1.resume()
        uc1.waitFor(lambda c: len(c.cubes()) == 3, "B and C at UC1")
        for (_metadata, _bands, received), values in zip(uc1.cubes(), cubes, strict=True):
            numpy.testing.assert_array_equal(received, values)
        slicer.waitFor(lambda c: len(c.cubes()) == 3, "C at Slicer")

    def test_memoryBudgetSkipsACubeThatDoesNotFit(self) -> None:
        """Contract 13: a cube over the byte budget is skipped, reported, and sent to nobody."""
        values = support.fixtureCube(5, lines=64, samples=64)
        sender = self.rawSender()
        running = self.startDistributor(sender.port, byteBudget=values.nbytes - 1)
        clients = self.connectAll(running)
        sender.send(*[support.packedBand(values, number) for number in range(1, 6)])
        slicer = clients[protocol.SLICER]
        slicer.waitFor(lambda c: self.skippedStatuses(c), "the skipped cube's status")
        self.assertIn("budget", self.skippedStatuses(slicer)[0].metadata["SLIAFlow.Reason"])
        time.sleep(0.3)
        for consumer, client in clients.items():
            with self.subTest(consumer=consumer):
                self.assertEqual(client.bands(), [])
        self.assertEqual(running.heldCubes(), [])


    def test_aCubeThatCannotBeAllocatedIsReportedAndTheNextArrives(self) -> None:
        """An allocation that fails once is a dropped cube, not the end of reading the app."""
        values = support.fixtureCube(3)
        sender = self.rawSender()
        running = self.startDistributor(sender.port)
        # The reader's assembler calls the distributor's allocation; it fails once.
        assembler = running._reader._assembler
        allocate = assembler._allocate
        failed = []

        def failOnce(*shape):
            if not failed:
                failed.append(shape)
                raise MemoryError()
            return allocate(*shape)

        assembler._allocate = failOnce
        clients = self.connectAll(running)
        sender.send(*[support.packedBand(values, number) for number in (1, 2, 3)])
        slicer = clients[protocol.SLICER]
        slicer.waitFor(lambda c: self.skippedStatuses(c), "the dropped cube's status")
        self.assertIn("could not be allocated (MemoryError)",
                      self.skippedStatuses(slicer)[0].metadata["SLIAFlow.Reason"])
        self.assertTrue(running._reader.running, "The distributor stopped reading the app")
        sender.send(*[support.packedBand(values, number) for number in (1, 2, 3)])
        for consumer, client in clients.items():
            with self.subTest(consumer=consumer):
                client.waitFor(lambda c: len(c.cubes()) == 1, f"the next cube at {consumer}")
                numpy.testing.assert_array_equal(client.cubes()[0][2], values)


class LinkReleaseTests(unittest.TestCase):
    def test_aReleaseNeverClosesAConnectionThatMovedOn(self) -> None:
        """A release decided while cube A is sent ends that send; the link never begins C."""
        gate = threading.Event()
        packed: list = []
        delivered: list = []
        skipped: list = []
        cubeA = links.DistributedCube(SimpleNamespace(bands=2), uuid.uuid4().hex, 1)
        cubeC = links.DistributedCube(SimpleNamespace(bands=2), uuid.uuid4().hex, 3)

        def packBand(delivery, bandIndex: int) -> bytes:
            packed.append((delivery.distributed.sequence, bandIndex))
            if delivery.distributed.sequence == 1 and bandIndex == 1:
                gate.wait(support.WAIT_SEC)
            return b"\0" * 64

        def onSkipped(link, delivery, reason: str) -> None:
            skipped.append((delivery.distributed.sequence, delivery.workId, reason))
            if delivery.workId == "rerun":
                # Between the release's decision and the end of the connection,
                # A's last band goes out and C is offered.
                link.offer(links.Delivery(cubeC, None, "live"))
                gate.set()
                deadline = time.monotonic() + 1.0
                while link.sendingSequence() != 3 and time.monotonic() < deadline:
                    time.sleep(0.01)

        link = links.ConsumerLink(
            protocol.UC1, "127.0.0.1", 0, packBand=packBand, onConnected=lambda link: None,
            onSkipped=onSkipped,
            onDelivered=lambda link, delivery, seconds: delivered.append(
                delivery.distributed.sequence),
            report=lambda text: None)
        link.start()
        self.addCleanup(link.stop)
        client = socket.create_connection(("127.0.0.1", link.port), timeout=support.WAIT_SEC)
        self.addCleanup(client.close)
        closed = threading.Event()

        def drain() -> None:
            try:
                while client.recv(1 << 16):
                    pass
            except OSError:
                pass
            closed.set()

        threading.Thread(target=drain, daemon=True).start()
        deadline = time.monotonic() + support.WAIT_SEC
        while not link.connected:
            self.assertLess(time.monotonic(), deadline, "The client was never served")
            time.sleep(0.01)
        link.offer(links.Delivery(cubeA, None, "live"))
        while (1, 1) not in packed:
            self.assertLess(time.monotonic(), deadline, "A's last band was never packed")
            time.sleep(0.01)
        link.offer(links.Delivery(cubeA, "rerun", "request"))
        link.release(1, "released")
        self.assertTrue(closed.wait(support.WAIT_SEC), "The connection was not closed")
        self.assertNotIn(3, [sequence for sequence, _band in packed], "C was begun, then cut")
        self.assertEqual(delivered, [])
        self.assertEqual(sorted((sequence, reason) for sequence, _work, reason in skipped),
                         [(1, "released"), (1, "released"), (3, "released")])


class CaptureRequestTests(DistributorTestCase):
    def _distributedCube(self):
        values = support.fixtureCube(5)
        sender = self.rawSender()
        running = self.startDistributor(sender.port)
        clients = self.connectAll(running)
        sender.send(*[support.packedBand(values, number) for number in range(1, 6)])
        for client in clients.values():
            client.waitFor(lambda c: len(c.cubes()) == 1, "the first cube")
        return running, clients, clients[protocol.SLICER].cubes()[0][0]["SLIAFlow.CaptureId"]

    @staticmethod
    def _request(captureId: str, requestId: str) -> bytes:
        return support.packString("Capture", "CaptureRequest", {
            "SLIAFlow.ContractVersion": "1.0", "SLIAFlow.CaptureId": captureId,
            "SLIAFlow.RequestId": requestId})

    def test_captureRequestReachesTheWorkersOnly(self) -> None:
        """Criterion 12: the held cube again to UC1 and UC2, as work of the request."""
        _running, clients, captureId = self._distributedCube()
        requestId = uuid.uuid4().hex
        slicer = clients[protocol.SLICER]
        slicer.send(self._request(captureId, requestId))
        slicer.waitFor(lambda c: c.strings("CaptureReply"), "the reply")
        (reply,) = slicer.strings("CaptureReply")
        self.assertEqual(reply.metadata["SLIAFlow.State"], "accepted")
        self.assertEqual(reply.metadata["SLIAFlow.CaptureId"], captureId)
        self.assertEqual(reply.metadata["SLIAFlow.RequestId"], requestId)
        for consumer in protocol.WORKERS:
            with self.subTest(consumer=consumer):
                client = clients[consumer]
                client.waitFor(lambda c: len(c.cubes()) == 2, f"the cube again at {consumer}")
                metadata = client.cubes()[1][0]
                self.assertEqual(metadata["SLIAFlow.CaptureId"], captureId)
                self.assertEqual(metadata["SLIAFlow.WorkId"], requestId)
        time.sleep(0.5)
        self.assertEqual(len(slicer.cubes()), 1, "The request sent the cube to Slicer again")

    def test_captureRequestForAnotherCubeIsRefused(self) -> None:
        """Criterion 12: another capture ID sends nothing, and the reply says why."""
        _running, clients, captureId = self._distributedCube()
        requestId = uuid.uuid4().hex
        otherId = uuid.uuid4().hex
        slicer = clients[protocol.SLICER]
        slicer.send(self._request(otherId, requestId))
        slicer.waitFor(lambda c: c.strings("CaptureReply"), "the reply")
        (reply,) = slicer.strings("CaptureReply")
        self.assertEqual(reply.metadata["SLIAFlow.State"], "skipped")
        self.assertEqual(reply.metadata["SLIAFlow.CaptureId"], otherId)
        self.assertEqual(reply.metadata["SLIAFlow.RequestId"], requestId)
        self.assertIn(captureId, reply.metadata["SLIAFlow.Reason"])
        time.sleep(0.5)
        for consumer in protocol.WORKERS:
            with self.subTest(consumer=consumer):
                self.assertEqual(len(clients[consumer].cubes()), 1)


class PortTests(DistributorTestCase):
    def test_aPortAnotherProcessListensOnIsRefused(self) -> None:
        import socket

        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen(1)
            taken = holder.getsockname()[1]
            refused = distributor.Distributor(distributor.DistributorSettings(
                appPort=1, slicerPort=0, uc1Port=taken, uc2Port=0), report=lambda line: None)
            with self.assertRaises(distributor.igtl_transport.PortRefusedError) as raised:
                refused.start()
            self.assertIn(support.PORT_TAKEN_TEXT, str(raised.exception))
            # The ports it had opened are free again.
            self.assertFalse(any(link._listener for link in refused.links.values()))


if __name__ == "__main__":
    unittest.main()
