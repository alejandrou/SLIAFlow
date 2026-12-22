"""Where a capture begins and ends: the contract's section 5 rule in `CubeAssembler`.

The assembler is SLIAFlow's own (`SLIAFlowReceivedCube`), shared with the
distributor. The expected outcomes come from the contract
(docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md section 5) and from
SLIA-047 acceptance criteria 9 and 10, not from what the code returns. The
cubes are placeholder test fixtures, three bands of 2 x 3 pixels, standing for
no imagery: capture A holds 1 in every pixel, capture B holds 2.
"""

from __future__ import annotations

import time
import unittest

import numpy

from stratum_processing.shared import receivedCube

from . import support

BANDS = 3
LINES, SAMPLES = 2, 3
SENDER_CAPTURE_ID_KEY = "SLIAFlow.SenderCaptureId"


def band(capture: int, number: int, senderCaptureId: str | None = None):
    """Band `number` (from 1) of capture `capture`, as the parser hands it over."""
    metadata = {} if senderCaptureId is None else {SENDER_CAPTURE_ID_KEY: senderCaptureId}
    pixels = numpy.full((LINES, SAMPLES), capture, dtype=numpy.float32)
    return receivedCube.BandMessage("HsCube", 2 if metadata else 1, metadata, pixels.dtype,
                                    SAMPLES, LINES, BANDS, number - 1, pixels)


def feed(assembler, bands):
    """Every band one second after the last; the cubes handed over, in order."""
    cubes = []
    for index, message in enumerate(bands):
        cube = assembler.accept(message, now=float(index))
        if cube is not None:
            cubes.append(cube)
    return cubes


def newAssembler():
    assembler = receivedCube.CubeAssembler(idleSec=10.0)
    assembler.connectionOpened()
    return assembler


class NoMixedCubeTests(unittest.TestCase):
    def test_noMixedCube(self) -> None:
        """A1, A3, B2 is no cube, and the missing bands of each part are named."""
        assembler = newAssembler()
        cubes = feed(assembler, [band(1, 1), band(1, 3), band(2, 2)])
        self.assertEqual(cubes, [], "Bands of captures A and B were handed over as one cube")
        assembler.connectionLost()
        details = [dropped.detail for dropped in assembler.takeDropped()]
        # A had bands 1 and 3: band 2 is missing. B had only band 2.
        self.assertEqual(details, ["Missing bands: 2.", "Missing bands: 1, 3."])

    def test_aNewBandOneStartsTheNextCapture(self) -> None:
        """A1, A3, B1, B2, B3 gives B alone."""
        assembler = newAssembler()
        cubes = feed(assembler, [band(1, 1), band(1, 3), band(2, 1), band(2, 2), band(2, 3)])
        self.assertEqual(len(cubes), 1)
        numpy.testing.assert_array_equal(
            cubes[0].values, numpy.full((BANDS, LINES, SAMPLES), 2, dtype=numpy.float32))
        self.assertEqual([dropped.detail for dropped in assembler.takeDropped()],
                         ["Missing bands: 2."])

    def test_bandsOutOfOrderAreNoCube(self) -> None:
        """Contract section 5: a band that is not the next one drops the cube."""
        assembler = newAssembler()
        self.assertEqual(feed(assembler, [band(1, 1), band(1, 3), band(1, 2)]), [])


class SenderCaptureIdTests(unittest.TestCase):
    def test_senderCaptureIdSeparatesCaptures(self) -> None:
        """A1, A2, B3 is no cube when the sender names its captures."""
        assembler = newAssembler()
        cubes = feed(assembler, [band(1, 1, "a"), band(1, 2, "a"), band(2, 3, "b")])
        self.assertEqual(cubes, [], "Two of the sender's captures were handed over as one cube")
        details = [dropped.detail for dropped in assembler.takeDropped()]
        self.assertTrue(details and details[0].startswith("Missing bands: 3."), details)

    def test_aSenderCaptureIdOnSomeBandsOnlyIsNoCube(self) -> None:
        """Contract section 5: mixed presence also invalidates the partial cube."""
        assembler = newAssembler()
        self.assertEqual(feed(assembler, [band(1, 1, "a"), band(1, 2), band(1, 3, "a")]), [])

    def test_senderCaptureIdTravelsWithTheCube(self) -> None:
        (cube,) = feed(newAssembler(), [band(1, number, "a") for number in (1, 2, 3)])
        self.assertEqual(cube.senderCaptureId, "a")

    def test_withoutSenderCaptureIdTheKnownLimitStays(self) -> None:
        """ADR-0008's known limit: A1, A2, B3 without the sender's own capture IDs.

        A capture that lost its last band followed by one that lost exactly the
        bands before it looks like one cube: the app's stream marks neither the
        start nor the end of a capture, so nothing can tell them apart. This
        test records that limit; it changes only if IUMA adds a capture ID or
        an end-of-cube mark, which is pending (owner, 2026-12-17).
        """
        cubes = feed(newAssembler(), [band(1, 1), band(1, 2), band(2, 3)])
        self.assertEqual(len(cubes), 1)
        numpy.testing.assert_array_equal(cubes[0].values[:, 0, 0], [1, 1, 2])


class RefusedBandTests(unittest.TestCase):
    def test_aRefusedBandDropsThePartialCube(self) -> None:
        """Section 5: an invalid band ends the capture; reception resumes at a valid band 1."""
        assembler = newAssembler()
        self.assertEqual(feed(assembler, [band(1, 1)]), [])
        assembler.refuseBand("a message whose CRC does not match its content")
        (dropped,) = assembler.takeDropped()
        self.assertEqual(dropped.received, (1,))
        self.assertEqual(dropped.missing, (2, 3))
        self.assertIn("CRC", dropped.detail)
        self.assertEqual(feed(assembler, [band(1, 2), band(1, 3)]), [])
        cubes = feed(assembler, [band(2, number) for number in (1, 2, 3)])
        self.assertEqual(len(cubes), 1)
        numpy.testing.assert_array_equal(cubes[0].values, 2)


def parsed(packed: bytes):
    """The band the reader's parser makes of one packed message; raises RefusedMessage."""
    size = receivedCube.HEADER_SIZE
    return receivedCube.parseBandMessage(receivedCube.parseHeader(packed[:size]), packed[size:])


class BandCheckTests(unittest.TestCase):
    """Contract sections 2, 3 and 5: a message that is not a band of the cube is refused.

    A refused message ends the capture being received (RefusedBandTests), so
    what is refused here never becomes part of a cube.
    """

    WAVELENGTH_KEY = "SLIAFlow.WavelengthNm"

    def setUp(self) -> None:
        self.values = support.fixtureCube(BANDS, lines=LINES, samples=SAMPLES)

    def assertRefused(self, packed: bytes, fragment: str) -> None:
        with self.assertRaises(receivedCube.RefusedMessage) as raised:
            parsed(packed)
        self.assertIn(fragment, str(raised.exception))

    def test_theAppsBandIsAccepted(self) -> None:
        """The app's form (acquisition_app_and_hardware.md 4.1): HsCube, LPS, identity."""
        accepted = parsed(support.packedBand(self.values, 2))
        self.assertEqual((accepted.deviceName, accepted.bandNumber), ("HsCube", 2))
        self.assertEqual(accepted.geometry[:10], (2, 1, 0, 0, 0, 1, 0, 0, 0, 1))

    def test_aBandOfAnotherDeviceIsRefused(self) -> None:
        """Section 3: the device name is HsCube."""
        self.assertRefused(support.packedBand(self.values, 2, deviceName="OtherImage"),
                           "OtherImage")

    def test_anUnknownCoordinateSystemIsRefused(self) -> None:
        geometry = (0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0)
        self.assertRefused(support.packedBand(self.values, 1, geometry=geometry),
                           "coordinate system code 0")

    def test_aMatrixThatSpansNoVolumeIsRefused(self) -> None:
        nan = float("nan")
        for name, matrix, fragment in (
                ("zero", (0.0,) * 12, "does not span"),
                ("two equal columns", (1, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0), "does not span"),
                ("not finite", (1, 0, 0, 0, 1, 0, 0, 0, 1, nan, 0, 0), "not finite")):
            with self.subTest(matrix=name):
                self.assertRefused(support.packedBand(self.values, 1, geometry=(2, *matrix)),
                                   fragment)

    def test_aMalformedWavelengthIsRefusedNotTakenForNone(self) -> None:
        """Section 3: a band without a wavelength may take the workers' fallback; a bad one may not."""
        for text in ("abc", "nan", "inf", ""):
            with self.subTest(wavelength=text):
                self.assertRefused(support.packedBand(
                    self.values, 1, metadata={self.WAVELENGTH_KEY: text}), "wavelength")

    def test_aDeclaredWavelengthKeepsItsText(self) -> None:
        """The wavelength travels as the sender wrote it, every digit."""
        cube = feed(newAssembler(), [parsed(support.packedBand(
            self.values, number, metadata={self.WAVELENGTH_KEY: text}))
            for number, text in ((1, "612.345678"), (2, "470"), (3, "7.1e2"))])[0]
        self.assertEqual(cube.wavelengths, ("612.345678", "470", "7.1e2"))


class AllocationFailureTests(unittest.TestCase):
    def test_aCubeThatCannotBeAllocatedIsDroppedAndTheNextArrives(self) -> None:
        """An allocation that fails refuses that cube only; the next band 1 tries again."""
        calls = []

        def allocate(*shape):
            calls.append(shape)
            if len(calls) == 1:
                raise MemoryError()
            return receivedCube.allocateNumpyCube(*shape)

        assembler = receivedCube.CubeAssembler(allocate, idleSec=10.0)
        assembler.connectionOpened()
        self.assertEqual(feed(assembler, [band(1, number) for number in (1, 2, 3)]), [])
        (dropped,) = assembler.takeDropped()
        self.assertEqual((dropped.received, dropped.missing), ((1, 2, 3), ()))
        self.assertIn("could not be allocated (MemoryError)", dropped.detail)
        (cube,) = feed(assembler, [band(2, number) for number in (1, 2, 3)])
        numpy.testing.assert_array_equal(cube.values, 2)


class StalledMessageTests(unittest.TestCase):
    def test_aMessageCutOffMidwayClosesTheConnection(self) -> None:
        """Silence between messages is allowed; inside one, the cube's idle time ends the connection."""
        sender = support.RawSender()
        self.addCleanup(sender.close)
        reader = receivedCube.HsCubeReader("127.0.0.1", sender.port, idleSec=0.5)
        reader.start()
        self.addCleanup(reader.stop)
        values = support.fixtureCube(BANDS, lines=LINES, samples=SAMPLES)
        updates = []

        def pollFor(seconds: float, until=None) -> None:
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                updates.append(reader.poll())
                if until is not None and until():
                    return
                time.sleep(0.05)
            if until is not None:
                self.fail(f"Timed out; messages: {[m for u in updates for m in u.messages]}")

        def refusals() -> list:
            return [message.refusal for update in updates for message in update.messages
                    if message.refusal is not None]

        sender.send(*[support.packedBand(values, number) for number in (1, 2, 3)])
        pollFor(support.WAIT_SEC, lambda: any(u.completed is not None for u in updates))
        # Three idle times with no message: the connection stays.
        pollFor(1.5)
        self.assertEqual(refusals(), [])
        self.assertEqual(updates[-1].state, receivedCube.STATE_CONNECTED)

        second = support.packedBand(values, 2)
        sender.send(support.packedBand(values, 1), second[:len(second) // 2])
        # The sender keeps its end open: only the reader can end this connection.
        pollFor(support.WAIT_SEC, lambda: refusals())
        self.assertIn("stopped after", refusals()[0])
        dropped = [cube for update in updates for cube in update.dropped]
        self.assertEqual([cube.received for cube in dropped], [(1,)])

        # The reader connects again, and a whole cube then arrives.
        sender.disconnect()
        sender.send(*[support.packedBand(values, number) for number in (1, 2, 3)])
        before = len(updates)
        pollFor(support.WAIT_SEC, lambda: any(u.completed is not None for u in updates[before:]))


class ReaderHandoffTests(unittest.TestCase):
    def test_aCubeReplacedBeforeItWasTakenIsReported(self) -> None:
        """Two one-band cubes between two polls: the newer is handed over, the older reported."""
        sender = support.RawSender()
        self.addCleanup(sender.close)
        reader = receivedCube.HsCubeReader("127.0.0.1", sender.port)
        reader.start()
        self.addCleanup(reader.stop)
        cubeA = support.fixtureCube(1, value=1.0)
        cubeB = support.fixtureCube(1, value=2.0)
        sender.send(support.packedBand(cubeA, 1), support.packedBand(cubeB, 1))
        deadline = time.monotonic() + support.WAIT_SEC
        updates = []
        # Both bands are read before the first poll that hands a cube over.
        time.sleep(1.0)
        while True:
            updates.append(reader.poll())
            if any(update.completed is not None for update in updates):
                break
            self.assertLess(time.monotonic(), deadline, "No cube was handed over")
            time.sleep(0.05)
        completed = [update.completed for update in updates if update.completed is not None]
        dropped = [cube for update in updates for cube in update.dropped]
        self.assertEqual(len(completed), 1)
        numpy.testing.assert_array_equal(completed[0].values, cubeB)
        self.assertEqual(len(dropped), 1, dropped)
        self.assertEqual((dropped[0].received, dropped[0].missing), ((1,), ()))
        self.assertIn("newer cube", dropped[0].detail)


if __name__ == "__main__":
    unittest.main()
