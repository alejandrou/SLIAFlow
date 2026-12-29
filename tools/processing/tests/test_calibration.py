"""Calibration of the app's raw cube in the distributor (SLIA-051 acceptance criteria).

The expected cube comes from `expectedCube`, written pixel by pixel in plain
Python from the recipe in docs/development/calibration.md, never from the
module under test. Every cube and reference is a placeholder test fixture
standing for no imagery.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy

from stratum_processing import calibration, distributor, protocol
from stratum_processing.shared import receivedCube

from . import support
from .test_distributor import DistributorTestCase

BANDS, LINES, SAMPLES, CROP = 14, 6, 12, 4
WAVELENGTHS = tuple(460 + 5 * band for band in range(BANDS))
DETAIL = "SLIAFlow.CalibrationDetail"
CAPTURE = "S-N-900-01"
OTHER_CAPTURE = "S-N-900-02"


def writeEnvi(folder: Path, name: str, values: numpy.ndarray) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    bands, lines, samples = values.shape
    dataType = {"uint16": 12, "float32": 4}[values.dtype.name]
    (folder / f"{name}.hdr").write_text(
        f"ENVI\nsamples = {samples}\nlines = {lines}\nbands = {bands}\ninterleave = bsq\n"
        f"data type = {dataType}\nbyte order = 0\nheader offset = 0\n"
        f"wavelength = {{{', '.join(map(str, WAVELENGTHS[:bands]))}}}\n", encoding="ascii")
    values.tofile(folder / f"{name}.raw")


def fixture(seed: int) -> dict:
    """raw_data, WR, DR and DR_WR of one placeholder capture; another seed, another capture."""
    random = numpy.random.default_rng(seed)
    shape = (BANDS, LINES, SAMPLES)
    values = {"raw_data": random.integers(100, 4096, shape), "WR": random.integers(1500, 4096, shape),
              "DR": random.integers(5, 60, (1, LINES, SAMPLES)),
              "DR_WR": random.integers(5, 60, (1, LINES, SAMPLES))}
    # In the crop: white equal to its dark under a raw equal to its own (0/0), white equal to
    # its dark (over 0), and white below its dark.
    for band, white, raw in ((0, 50, 40), (1, 50, 900), (2, 10, 900)):
        values["WR"][band, 0:4, 2:6] = white
        values["raw_data"][band, 0:4, 2:6] = raw
    values["DR"][0, 0:4, 2:6], values["DR_WR"][0, 0:4, 2:6] = 40, 50
    return {name: array.astype("<u2") for name, array in values.items()}


def loadCheck():
    """scripts/development/check-calibration.py, whose name is not a module's."""
    path = support.REPOSITORY_ROOT / "scripts" / "development" / "check-calibration.py"
    spec = importlib.util.spec_from_file_location("check_calibration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def expectedCube(capture: dict, cropSamples: int, averaging: bool) -> numpy.ndarray:
    """The recipe, one value at a time, in double precision."""
    lines, samples = capture["raw_data"].shape[1:]
    left = (samples - 2 * cropSamples) // 2
    weights = ((-1, 1), (0, 3), (1, 3), (2, 1))

    def halved(image, line, sample):
        total = 0.0
        for down, one in weights:
            for across, other in weights:
                row = min(max(2 * line + down, 0), lines - 1)
                column = min(max(2 * sample + across, 0), 2 * cropSamples - 1)
                total += one * other * float(image[row, left + column])
        return total / 64

    bands = capture["raw_data"].shape[0]
    cube = numpy.zeros((bands, lines // 2, cropSamples))
    for band, line, sample in numpy.ndindex(cube.shape):
        above = 0.95 * (halved(capture["raw_data"][band], line, sample)
                        - halved(capture["DR"][0], line, sample))
        below = (halved(capture["WR"][band], line, sample)
                 - halved(capture["DR_WR"][0], line, sample))
        if below == 0:
            value = 0.0 if above <= 0 else 1.5
        else:
            value = min(max(above / below, 0.0), 1.5)
        cube[band, line, sample] = value
    if averaging:
        cube = numpy.stack([cube[max(band - 5, 0):band + 5].mean(axis=0) for band in range(bands)])
    return cube


class CalibrationTestCase(DistributorTestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.captures = {}
        for seed, name in enumerate((CAPTURE, OTHER_CAPTURE)):
            self.captures[name] = fixture(seed)
            for file, values in self.captures[name].items():
                writeEnvi(self.root / name, file, values)

    def references(self, name: str = CAPTURE, crop: int = CROP, averaging: bool = True):
        return calibration.References(self.root / name, name, crop, averaging)

    def startWith(self, references, **settings):
        self.sender = self.rawSender()
        running = self.startDistributor(self.sender.port, references=references, **settings)
        return running, self.connect(running, protocol.SLICER)

    def sendCube(self, values, **metadata) -> None:
        """As the app sends it, or with this metadata on every band."""
        self.sender.send(*[support.packedBand(values, number, metadata=dict(metadata) or None)
                           for number in range(1, values.shape[0] + 1)])

    def cubes(self, client, count: int) -> list:
        client.waitFor(lambda c: len(c.cubes()) >= count, f"{count} cube(s)")
        return client.cubes()


class RecipeTests(CalibrationTestCase):
    def test_bothVariantsFollowTheRecipe(self) -> None:
        capture = self.captures[CAPTURE]
        for averaging in (True, False):
            with self.subTest(averaging=averaging):
                references = self.references(averaging=averaging)
                out = numpy.empty(references.outputShape, numpy.float32)
                references.calibrate(capture["raw_data"], out)
                expected = expectedCube(capture, CROP, averaging)
                self.assertEqual(out.shape, expected.shape)
                numpy.testing.assert_allclose(out, expected, rtol=0, atol=1e-6)

    def test_divisionByZeroIsStated(self) -> None:
        """0/0 is 0, over 0 is 1.5, and a white below its dark gives 0 for a bright raw."""
        references = self.references(averaging=False)
        out = numpy.empty(references.outputShape, numpy.float32)
        references.calibrate(self.captures[CAPTURE]["raw_data"], out)
        self.assertEqual([float(out[band, 0, 0]) for band in range(3)], [0.0, 1.5, 0.0])
        self.assertGreaterEqual(references.whiteNotAboveDark, 3)


class ReferenceTests(CalibrationTestCase):
    def test_unusableReferencesSayWhy(self) -> None:
        folder = self.root / CAPTURE
        capture = self.captures[CAPTURE]
        cases = (
            ("WR", capture["WR"].astype("<f4"), CROP, "WR is float32, not raw uint16"),
            ("DR", capture["WR"], CROP, "DR is .* not one band"),
            ("DR_WR", capture["DR_WR"][:, :4], CROP, "DR_WR is .* not one band"),
            ("DR", capture["DR"], SAMPLES // 2 + 1, "crop of 7 samples does not fit"),
        )
        for name, values, crop, reason in cases:
            with self.subTest(reason=reason):
                writeEnvi(folder, name, values)
                with self.assertRaisesRegex(calibration.CalibrationError, reason):
                    self.references(crop=crop)
                writeEnvi(folder, name, capture[name])
        header = folder / "WR.hdr"
        text = header.read_text(encoding="ascii")
        for grid in ("nan, 465,", "inf, 465,", "-460, 465,", "460, 460,", "465, 460,"):
            with self.subTest(grid=grid):
                header.write_text(text.replace("460, 465,", grid), encoding="ascii")
                with self.assertRaisesRegex(calibration.CalibrationError,
                                            "wavelengths of WR .* do not rise"):
                    self.references()
        header.write_text(text, encoding="ascii")
        (folder / "DR_WR.hdr").unlink()
        with self.assertRaisesRegex(calibration.CalibrationError, "DR_WR.*missing"):
            self.references()


class DistributorCalibrationTests(CalibrationTestCase):
    def test_rawCubeWithTheAppsHeaderIsCalibratedForAll(self) -> None:
        self.sender = self.rawSender()
        running = self.startDistributor(self.sender.port, references=self.references())
        clients = self.connectAll(running)
        capture = self.captures[CAPTURE]
        self.sendCube(capture["raw_data"])
        expected = expectedCube(capture, CROP, True)
        for consumer, client in clients.items():
            with self.subTest(consumer=consumer):
                metadata, bands, values = self.cubes(client, 1)[0]
                self.assertEqual(values.dtype, numpy.float32)
                numpy.testing.assert_allclose(values, expected, rtol=0, atol=1e-6)
                self.assertEqual([float(band.metadata["SLIAFlow.WavelengthNm"]) for band in bands],
                                 list(WAVELENGTHS))
                self.assertEqual(metadata["SLIAFlow.DataOrigin"], "received")
                self.assertNotIn("SLIAFlow.SimulationDetail", metadata)
                detail = metadata[DETAIL]
                for part in ("calibrated by the distributor", "not confirmed by IUMA",
                             "lctf-flat-field 1", f"crop {CROP} samples", "band averaging on",
                             f"references of {CAPTURE}", "declared by the operator, not checked"):
                    self.assertIn(part, detail)
                for name in ("WR", "DR", "DR_WR"):
                    data = (self.root / CAPTURE / f"{name}.raw").read_bytes()
                    self.assertIn(f"{name} {hashlib.sha256(data).hexdigest()}", detail)

    def test_withoutReferencesTheRawCubeIsUntouched(self) -> None:
        _running, slicer = self.startWith(None)
        raw = self.captures[CAPTURE]["raw_data"]
        self.sendCube(raw)
        metadata, _bands, values = self.cubes(slicer, 1)[0]
        self.assertEqual(values.dtype, numpy.uint16)
        numpy.testing.assert_array_equal(values, raw)
        self.assertNotIn(DETAIL, metadata)

    def test_floatCubeIsNeverCalibrated(self) -> None:
        _running, slicer = self.startWith(self.references())
        values = self.captures[CAPTURE]["raw_data"].astype(numpy.float32)
        self.sendCube(values)
        metadata, _bands, received = self.cubes(slicer, 1)[0]
        numpy.testing.assert_array_equal(received, values)
        self.assertNotIn(DETAIL, metadata)

    def test_theSendersOwnCalibrationClaimIsNotPassedOn(self) -> None:
        """Only the distributor says that it calibrated a cube, with or without references."""
        raw = self.captures[CAPTURE]["raw_data"]
        claim = {DETAIL: "calibrated by the distributor, invented"}
        for references in (None, self.references()):
            for values in (raw, raw.astype(numpy.float32)):
                with self.subTest(references=references is not None, dtype=values.dtype.name):
                    _running, slicer = self.startWith(references)
                    self.sendCube(values, **claim)
                    metadata, _bands, _received = self.cubes(slicer, 1)[0]
                    self.assertNotIn("invented", metadata.get(DETAIL, ""))
                    self.assertEqual(DETAIL in metadata,
                                     references is not None and values.dtype == numpy.uint16)

    def test_cubeThatDoesNotFitGoesOnRawWithTheReason(self) -> None:
        _running, slicer = self.startWith(self.references())
        raw = self.captures[CAPTURE]["raw_data"]
        for count, (values, reason) in enumerate((
                (raw[:-1], "references of"), (raw[:, :-2], "references of")), start=1):
            self.sendCube(values)
            metadata, _bands, received = self.cubes(slicer, count)[-1]
            numpy.testing.assert_array_equal(received, values)
            self.assertRegex(metadata[DETAIL], rf"^not calibrated by the distributor: .*{reason}")

    def test_otherWavelengthsDoNotFit(self) -> None:
        _running, slicer = self.startWith(self.references())
        self.sendCube(self.captures[CAPTURE]["raw_data"], **{"SLIAFlow.WavelengthNm": "460"})
        metadata, _bands, received = self.cubes(slicer, 1)[0]
        self.assertEqual(received.dtype, numpy.uint16)
        self.assertRegex(metadata[DETAIL], "^not calibrated .*band 2 is 460 nm")

    def test_wavelengthsOnSomeBandsOnlyAreNotCompleted(self) -> None:
        """The workers refuse such a cube; the references' grid must not hide it."""
        _running, slicer = self.startWith(self.references())
        raw = self.captures[CAPTURE]["raw_data"]
        for count, declared in enumerate(({1}, set(range(1, BANDS))), start=1):
            with self.subTest(declared=len(declared)):
                self.sender.send(*[support.packedBand(raw, number, metadata={
                    "SLIAFlow.WavelengthNm": str(WAVELENGTHS[number - 1])}
                    if number in declared else None) for number in range(1, BANDS + 1)])
                metadata, bands, received = self.cubes(slicer, count)[-1]
                numpy.testing.assert_array_equal(received, raw)
                self.assertRegex(metadata[DETAIL], f"^not calibrated .*wavelength on "
                                                   f"{len(declared)} of its {BANDS} bands")
                self.assertEqual({number for number, band in enumerate(bands, start=1)
                                  if "SLIAFlow.WavelengthNm" in band.metadata}, declared)

    def test_noRoomForTheCalibratedCubeIsSaid(self) -> None:
        raw = self.captures[CAPTURE]["raw_data"]
        _running, slicer = self.startWith(self.references(), byteBudget=raw.nbytes + 8)
        self.sendCube(raw)
        metadata, _bands, received = self.cubes(slicer, 1)[0]
        numpy.testing.assert_array_equal(received, raw)
        self.assertRegex(metadata[DETAIL], "^not calibrated .*no memory")

    def test_theRawCubeIsNotKept(self) -> None:
        running, slicer = self.startWith(self.references())
        self.sendCube(self.captures[CAPTURE]["raw_data"])
        self.cubes(slicer, 1)
        self.waitUntil(lambda: [buffer.values.dtype.name for buffer in running.heldCubes()]
                       == ["float32"], "the raw cube to be released")


class RecordedCaptureTests(CalibrationTestCase):
    """`--captures`: the app's cube is recognised by its values, with no option about it."""

    def setUp(self) -> None:
        super().setUp()
        variants = mock.patch.dict(calibration.AVERAGING_BY_SAMPLES, {CROP: True, 3: False})
        variants.start()
        self.addCleanup(variants.stop)
        for name, samples in ((CAPTURE, CROP), (OTHER_CAPTURE, 3)):
            writeEnvi(self.root / name, "LCTF_Calibrated_Cube_Single",
                      numpy.zeros((BANDS, LINES // 2, samples), dtype="<f4"))

    def startWithCaptures(self):
        return self.startWith(None, captures=calibration.RecordedCaptures(self.root))

    def test_eachCubeIsCalibratedWithItsOwnCapture(self) -> None:
        """With the app's header, in any order, and over a new connection to the app."""
        _running, slicer = self.startWithCaptures()
        order = ((CAPTURE, CROP, True), (OTHER_CAPTURE, 3, False), (CAPTURE, CROP, True))
        for count, (name, samples, averaging) in enumerate(order, start=1):
            with self.subTest(count=count, name=name):
                self.sendCube(self.captures[name]["raw_data"])
                metadata, _bands, values = self.cubes(slicer, count)[-1]
                numpy.testing.assert_allclose(
                    values, expectedCube(self.captures[name], samples, averaging),
                    rtol=0, atol=1e-6)
                self.assertIn(f"references of {name} (the cube is that capture's raw_data, value "
                              "by value)", metadata[DETAIL])
                self.assertNotIn("SLIAFlow.SimulationDetail", metadata)

    def test_aCubeOfNoRecordedCaptureGoesOnRawWithTheReason(self) -> None:
        """One value apart, in the last band, is another cube."""
        raw = self.captures[CAPTURE]["raw_data"].copy()
        raw[-1, -1, -1] ^= 1
        _running, slicer = self.startWithCaptures()
        self.sendCube(raw)
        metadata, _bands, values = self.cubes(slicer, 1)[0]
        numpy.testing.assert_array_equal(values, raw)
        self.assertRegex(metadata[DETAIL], "^not calibrated .*not the raw cube of any recorded")

    def test_aCaptureThatCannotBeUsedSaysWhy(self) -> None:
        raw = self.captures[CAPTURE]["raw_data"]
        captures = calibration.RecordedCaptures(self.root)
        writeEnvi(self.root / CAPTURE, "LCTF_Calibrated_Cube_Single",
                  numpy.zeros((BANDS, LINES // 2, 5), dtype="<f4"))
        with self.assertRaisesRegex(calibration.CalibrationError, "delivered with 5 samples"):
            captures.referencesFor(raw)
        (self.root / CAPTURE / "LCTF_Calibrated_Cube_Single.hdr").unlink()
        with self.assertRaisesRegex(calibration.CalibrationError, "LCTF_Calibrated.*missing"):
            captures.referencesFor(raw)

    def test_twoFoldersWithOneRawCubeNeedTheSendersName(self) -> None:
        """Alike in every raw value, with other references and another variant."""
        raw = self.captures[CAPTURE]["raw_data"]
        writeEnvi(self.root / OTHER_CAPTURE, "raw_data", raw)
        self.captures[OTHER_CAPTURE]["raw_data"] = raw
        _running, slicer = self.startWithCaptures()
        self.sendCube(raw)
        metadata, _bands, values = self.cubes(slicer, 1)[0]
        numpy.testing.assert_array_equal(values, raw)
        self.assertRegex(metadata[DETAIL], f"^not calibrated .*{CAPTURE}.*{OTHER_CAPTURE}.*more "
                                           "than one")
        for count, (name, samples, averaging) in enumerate(
                ((OTHER_CAPTURE, 3, False), (CAPTURE, CROP, True)), start=2):
            with self.subTest(name=name):
                self.sendCube(raw, **{"SLIAFlow.RecordedCapture": name})
                metadata, _bands, values = self.cubes(slicer, count)[-1]
                numpy.testing.assert_allclose(
                    values, expectedCube(self.captures[name], samples, averaging),
                    rtol=0, atol=1e-6)
                self.assertRegex(metadata[DETAIL], f"references of {name} .*sender named")

    def test_oneNameOnTwoEqualFoldersIsStillAmbiguous(self) -> None:
        shutil.copytree(self.root / CAPTURE, self.root / "copy" / CAPTURE)
        captures = calibration.RecordedCaptures(self.root)
        for named in (None, CAPTURE):
            with self.subTest(named=named), \
                    self.assertRaisesRegex(calibration.CalibrationError, "more than one"):
                captures.referencesFor(self.captures[CAPTURE]["raw_data"], named)

    def test_aCaptureWhoseHeadersDisagreeIsNotUsed(self) -> None:
        """The app declares no wavelengths, so only the files can show it."""
        folder = self.root / CAPTURE
        raw = self.captures[CAPTURE]["raw_data"]
        delivered = "LCTF_Calibrated_Cube_Single"
        for name in ("raw_data", "WR", delivered):
            with self.subTest(grid=name):
                header = folder / f"{name}.hdr"
                text = header.read_text(encoding="ascii")
                header.write_text(text.replace("460, 465,", "461, 465,"), encoding="ascii")
                with self.assertRaisesRegex(calibration.CalibrationError, "wavelengths"):
                    calibration.RecordedCaptures(self.root).referencesFor(raw)
                header.write_text(text, encoding="ascii")
        for shape, dtype, reason in (
                ((BANDS - 1, LINES // 2, CROP), "<f4", f"{delivered} is 4 x 3 x 13"),
                ((BANDS, LINES, CROP), "<f4", f"{delivered} is 4 x 6 x 14"),
                ((BANDS, LINES // 2, CROP), "<u2", f"{delivered} is uint16")):
            with self.subTest(reason=reason):
                writeEnvi(folder, delivered, numpy.zeros(shape, dtype))
                with self.assertRaisesRegex(calibration.CalibrationError, reason):
                    calibration.RecordedCaptures(self.root).referencesFor(raw)
        writeEnvi(folder, delivered, numpy.zeros((BANDS, LINES // 2, CROP), "<f4"))
        calibration.RecordedCaptures(self.root).referencesFor(raw)

    def test_filesReplacedInPlaceAreReadAgain(self) -> None:
        folder = self.root / CAPTURE
        raw = self.captures[CAPTURE]["raw_data"]
        captures = calibration.RecordedCaptures(self.root)

        def look():
            return captures.referencesFor(raw)[0]

        def replaceFile(name: str, values: numpy.ndarray) -> None:
            writeEnvi(folder, name, values)
            for suffix in ("hdr", "raw"):  # Later for sure, whatever the clock's step.
                os.utime(folder / f"{name}.{suffix}", (later, later))

        first = look()
        self.assertIs(look(), first)
        later = time.time() + 10
        for name in ("WR", "DR", "DR_WR"):
            with self.subTest(name=name):
                replaceFile(name, self.captures[OTHER_CAPTURE][name])
                self.assertEqual(look().sha256[name], hashlib.sha256(
                    (folder / f"{name}.raw").read_bytes()).hexdigest())
        replaceFile("LCTF_Calibrated_Cube_Single", numpy.zeros((BANDS, LINES // 2, 3), "<f4"))
        self.assertEqual((look().cropSamples, look().bandAveraging), (3, False))

    def test_filesThatChangeWhileTheyAreReadAreNotUsed(self) -> None:
        captures = calibration.RecordedCaptures(self.root)
        original = calibration.References

        def changing(folder, *arguments):
            references = original(folder, *arguments)
            os.utime(folder / "WR.raw", (1, 1))
            return references

        with mock.patch.object(calibration, "References", changing), \
                self.assertRaisesRegex(calibration.CalibrationError, "changed while"):
            captures.referencesFor(self.captures[CAPTURE]["raw_data"])

    def test_aFolderReplacedAfterThePixelsWereComparedIsNotUsed(self) -> None:
        """The pixels of one capture must not be paired with the references of another."""
        raw = self.captures[CAPTURE]["raw_data"]
        for cached in (False, True):
            with self.subTest(cached=cached):
                captures = calibration.RecordedCaptures(self.root)
                if cached:
                    captures.referencesFor(raw)
                original = captures._equal

                def equalThenReplaced(dataPath, values, original=original):
                    equal = original(dataPath, values)
                    if equal:
                        for name in ("raw_data", "WR", "DR", "DR_WR"):
                            writeEnvi(self.root / CAPTURE, name, self.captures[OTHER_CAPTURE][name])
                            os.utime(self.root / CAPTURE / f"{name}.raw", (1, 1))
                    return equal

                with mock.patch.object(captures, "_equal", equalThenReplaced), \
                        self.assertRaisesRegex(calibration.CalibrationError, "changed while"):
                    captures.referencesFor(raw)
                for name, values in self.captures[CAPTURE].items():
                    writeEnvi(self.root / CAPTURE, name, values)

    def test_aFolderChangedWhileItsReferencesAreCachedIsNotUsed(self) -> None:
        raw = self.captures[CAPTURE]["raw_data"]
        captures = calibration.RecordedCaptures(self.root)
        captures.referencesFor(raw)
        original = captures._equal

        def equalThenChanged(dataPath, values):
            equal = original(dataPath, values)
            if equal:
                os.utime(self.root / CAPTURE / "WR.raw", (1, 1))
            return equal

        with mock.patch.object(captures, "_equal", equalThenChanged), \
                self.assertRaisesRegex(calibration.CalibrationError, "changed while"):
            captures.referencesFor(raw)

    def test_aFolderThatCannotBeComparedLeavesTheMatchInDoubt(self) -> None:
        """It may hold the same cube with other references: only the sender's name decides."""
        raw = self.captures[CAPTURE]["raw_data"]
        other = self.root / OTHER_CAPTURE
        writeEnvi(other, "raw_data", raw)
        header = other / "raw_data.hdr"
        text = header.read_text(encoding="ascii")
        for damage in ("wavelength", "no header"):
            with self.subTest(damage=damage):
                if damage == "wavelength":
                    header.write_text(text.replace("460, 465,", "460, x,"), encoding="ascii")
                else:
                    header.unlink()
                captures = calibration.RecordedCaptures(self.root)
                with self.assertRaisesRegex(calibration.CalibrationError,
                                            f"{OTHER_CAPTURE}.*could not be compared"):
                    captures.referencesFor(raw)
                references, match = captures.referencesFor(raw, CAPTURE)
                self.assertEqual(references.captureName, CAPTURE)
                self.assertIn("the sender named this", match)
                with self.assertRaisesRegex(calibration.CalibrationError, OTHER_CAPTURE):
                    captures.referencesFor(raw, OTHER_CAPTURE)

    def test_aFolderThatCannotBeReadButIsTooSmallIsAnotherCube(self) -> None:
        other = self.root / OTHER_CAPTURE
        writeEnvi(other, "raw_data", self.captures[CAPTURE]["raw_data"][:-1])
        (other / "raw_data.hdr").write_text("not a header", encoding="ascii")
        references, match = calibration.RecordedCaptures(self.root).referencesFor(
            self.captures[CAPTURE]["raw_data"])
        self.assertEqual((references.captureName, match), (CAPTURE, calibration.MATCH_PIXELS))

    def test_aSenderThatNamesAnotherCaptureIsNotBelieved(self) -> None:
        _running, slicer = self.startWithCaptures()
        self.sendCube(self.captures[CAPTURE]["raw_data"],
                      **{"SLIAFlow.RecordedCapture": OTHER_CAPTURE})
        metadata, _bands, values = self.cubes(slicer, 1)[0]
        self.assertEqual(values.dtype, numpy.uint16)
        self.assertRegex(metadata[DETAIL], f"^not calibrated .*{OTHER_CAPTURE}.*{CAPTURE}")

    def test_aFloatCubeIsNotLookedFor(self) -> None:
        _running, slicer = self.startWithCaptures()
        sent = self.captures[CAPTURE]["raw_data"].astype(numpy.float32)
        self.sendCube(sent)
        metadata, _bands, values = self.cubes(slicer, 1)[0]
        numpy.testing.assert_array_equal(values, sent)
        self.assertNotIn(DETAIL, metadata)


class DeclarationTests(CalibrationTestCase):
    def test_disconnectBeforeTheFirstPollEndsTheDeclaration(self) -> None:
        running = distributor.Distributor(
            distributor.DistributorSettings(references=self.references()), report=lambda text: None)
        reader = running._reader
        # A failed connection attempt is harmless. A connection that succeeded
        # and closed before the first poll has consumed the declaration.
        reader._setState(receivedCube.STATE_WAITING)
        running._followDeclaration(reader.poll())
        self.assertIsNone(running._declarationEnded)
        reader._setState(receivedCube.STATE_CONNECTED)
        reader._setState(receivedCube.STATE_WAITING)
        reader._setState(receivedCube.STATE_CONNECTED)
        running._followDeclaration(reader.poll())
        self.assertIsNotNone(running._declarationEnded)

    def test_theSendersCaptureIsChecked(self) -> None:
        _running, slicer = self.startWith(self.references())
        self.sendCube(self.captures[CAPTURE]["raw_data"], **{"SLIAFlow.RecordedCapture": CAPTURE})
        self.assertIn("the sender named the same capture", self.cubes(slicer, 1)[0][0][DETAIL])

    def test_anotherCaptureOfTheSameSizeIsRefusedAndEndsTheDeclaration(self) -> None:
        _running, slicer = self.startWith(self.references())
        other = self.captures[OTHER_CAPTURE]["raw_data"]
        self.sendCube(other, **{"SLIAFlow.RecordedCapture": OTHER_CAPTURE})
        metadata, _bands, received = self.cubes(slicer, 1)[0]
        numpy.testing.assert_array_equal(received, other)
        self.assertRegex(metadata[DETAIL], f"^not calibrated .*{OTHER_CAPTURE}")
        # Then a cube that does not say which capture it is.
        self.sendCube(other)
        metadata, _bands, received = self.cubes(slicer, 2)[1]
        numpy.testing.assert_array_equal(received, other)
        self.assertRegex(metadata[DETAIL], "^not calibrated")

    def test_aDroppedCubeOfAnotherCaptureEndsTheDeclaration(self) -> None:
        """Both cubes arrive between two polls: only the second, without a name, is left."""
        other = self.captures[OTHER_CAPTURE]["raw_data"]
        for bands in (BANDS, 1):  # A whole cube, and one that only began.
            with self.subTest(bands=bands):
                self.sender = self.rawSender()
                running = distributor.Distributor(distributor.DistributorSettings(
                    appPort=self.sender.port, slicerPort=0, uc1Port=0, uc2Port=0,
                    references=self.references()), report=lambda text: None)
                self.addCleanup(running.stop)
                reader = running._reader
                reader.start()
                self.sender.send(*[support.packedBand(other, number, metadata={
                    "SLIAFlow.RecordedCapture": OTHER_CAPTURE}) for number in range(1, bands + 1)])
                self.sendCube(other)
                self.waitUntil(lambda messages=reader._messages, count=bands + BANDS:
                               len(messages) == count, "both cubes")
                running.start()
                metadata, _bands, received = self.cubes(
                    self.connect(running, protocol.SLICER), 1)[0]
                numpy.testing.assert_array_equal(received, other)
                self.assertRegex(metadata[DETAIL], f"^not calibrated .*{OTHER_CAPTURE}")

    def test_aRefusedBandOfAnotherCaptureEndsTheDeclaration(self) -> None:
        """The band is not used, but what it says of the next cubes is."""
        other = self.captures[OTHER_CAPTURE]["raw_data"]
        named = {"SLIAFlow.RecordedCapture": OTHER_CAPTURE, "SLIAFlow.WavelengthNm": "x"}
        refused = support.packedBand(other, 1, metadata=named)
        damaged = refused[:-1] + bytes([refused[-1] ^ 1])  # Its CRC fails: its name is not known.
        for message, reason in ((refused, OTHER_CAPTURE), (damaged, "refused.*not known")):
            with self.subTest(reason=reason):
                _running, slicer = self.startWith(self.references())
                self.sender.send(message)
                self.sendCube(other)
                metadata, _bands, received = self.cubes(slicer, 1)[0]
                numpy.testing.assert_array_equal(received, other)
                self.assertRegex(metadata[DETAIL], f"^not calibrated .*{reason}")

    def test_aRefusedBandOfTheSameCaptureOrOfNoneKeepsTheDeclaration(self) -> None:
        raw = self.captures[CAPTURE]["raw_data"]
        for named in ({"SLIAFlow.RecordedCapture": CAPTURE}, {}):
            with self.subTest(named=named):
                _running, slicer = self.startWith(self.references())
                self.sender.send(support.packedBand(
                    raw, 1, metadata={**named, "SLIAFlow.WavelengthNm": "x"}))
                self.sendCube(raw)
                self.assertEqual(self.cubes(slicer, 1)[0][2].dtype, numpy.float32)

    def test_aNewConnectionToTheAppEndsTheDeclaration(self) -> None:
        running, slicer = self.startWith(self.references())
        raw = self.captures[CAPTURE]["raw_data"]
        self.sendCube(raw)
        self.assertEqual(self.cubes(slicer, 1)[0][2].dtype, numpy.float32)
        self.sender.disconnect()
        self.sendCube(raw)
        metadata, _bands, received = self.cubes(slicer, 2)[1]
        numpy.testing.assert_array_equal(received, raw)
        self.assertRegex(metadata[DETAIL], "^not calibrated .*connection to the app was lost")


class CommandLineTests(CalibrationTestCase):
    def options(self) -> dict:
        return {"--references": str(self.root / CAPTURE), "--references-of": CAPTURE,
                "--crop-samples": str(CROP), "--band-averaging": "off"}

    def test_theFourOptionsGoTogether(self) -> None:
        for left in self.options():
            with self.subTest(missing=left):
                argv = [text for name, value in self.options().items() if name != left
                        for text in (name, value)]
                errors = io.StringIO()
                with self.assertRaises(SystemExit), contextlib.redirect_stderr(errors):
                    distributor._parseArguments(argv)
                self.assertIn(f"calibration needs {left} too", errors.getvalue())

    def test_theCapturesAreAFolderAndGoWithoutTheFour(self) -> None:
        four = [text for pair in self.options().items() for text in pair]
        for argv, reason in ((["--captures", str(self.root), *four], "leave the other four out"),
                             (["--captures", str(self.root / "none")], "is not a folder")):
            with self.subTest(reason=reason):
                errors = io.StringIO()
                with self.assertRaises(SystemExit), contextlib.redirect_stderr(errors):
                    distributor._parseArguments(argv)
                self.assertIn(reason, errors.getvalue())

    def test_unusableReferencesStopTheStart(self) -> None:
        (self.root / CAPTURE / "WR.raw").unlink()
        argv = [text for pair in self.options().items() for text in pair]
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = distributor.main(argv)
        self.assertEqual(code, 1)
        self.assertRegex(output.getvalue(), r"ERROR: The reference WR in .* cannot be used")


class ComparisonScriptTests(unittest.TestCase):
    """check-calibration.py's comparison with IUMA's cube."""

    def setUp(self) -> None:
        variants = mock.patch.dict(calibration.AVERAGING_BY_SAMPLES, {CROP: False})
        variants.start()
        self.addCleanup(variants.stop)

    def test_aSingleLineCannotStandForAnEntireCube(self) -> None:
        check = loadCheck()
        cube = numpy.ones((2, 4, 5), numpy.float32)
        with self.assertRaisesRegex(ValueError, "shape"):
            check.compareCubes(cube, cube[:, :1])

    def test_aMapMustHaveTheSameShapeOnBothRuns(self) -> None:
        check = loadCheck()
        image = numpy.zeros((4, 5, 3), numpy.uint8)
        with self.assertRaisesRegex(ValueError, "shape"):
            check.differingShare(image, image[:1])

    def test_comparisonChecksTheRawAndDeliveredGridsAgainstTheWhite(self) -> None:
        check = loadCheck()
        with tempfile.TemporaryDirectory() as temporary:
            check.INPUT_ROOT = Path(temporary)
            folder = check.INPUT_ROOT / CAPTURE / CAPTURE
            for name, values in fixture(0).items():
                writeEnvi(folder, name, values)
            writeEnvi(folder, calibration.DELIVERED_NAME, numpy.zeros((BANDS, LINES // 2, CROP), "<f4"))
            for name in ("raw_data", calibration.DELIVERED_NAME):
                header = folder / f"{name}.hdr"
                text = header.read_text(encoding="ascii")
                with self.subTest(name=name):
                    header.write_text(text.replace("460, 465,", "461, 465,"), encoding="ascii")
                    with self.assertRaisesRegex(ValueError, "wavelength|band 1"):
                        check.calibrate(CAPTURE)
                    header.write_text(text, encoding="ascii")

    def test_cubesOnlyLeavesExistingWorkerFilesAlone(self) -> None:
        check = loadCheck()
        with tempfile.TemporaryDirectory() as temporary:
            check.INPUT_ROOT = Path(temporary)
            folder = check.INPUT_ROOT / CAPTURE / CAPTURE
            capture = fixture(0)
            for name, values in capture.items():
                writeEnvi(folder, name, values)
            writeEnvi(folder, calibration.DELIVERED_NAME, expectedCube(capture, CROP, False).astype("<f4"))
            with mock.patch.object(sys, "argv", ["check", "--cubes-only", "--capture", CAPTURE]), \
                    mock.patch.object(check.uc1Run.Uc1Build, "forRepository") as build, \
                    mock.patch.object(check.workCube, "removeWorkCube") as remove, \
                    contextlib.redirect_stdout(io.StringIO()):
                build.return_value.inputDirectory = check.INPUT_ROOT / "mapped"
                build.return_value.caseOutputDirectory.return_value = check.INPUT_ROOT / "results"
                self.assertEqual(check.main(), 0)
                build.assert_not_called()
                remove.assert_not_called()

    def test_aValueThatIsNotFiniteIsNotAMatch(self) -> None:
        check = loadCheck()
        cube = numpy.ones((3, 4, 5), numpy.float32)
        self.assertEqual(check.compareCubes(cube, cube), (0.0, 0.0, []))
        for value in (numpy.nan, numpy.inf):
            for damagedIsOurs in (True, False):
                with self.subTest(value=value, damagedIsOurs=damagedIsOurs):
                    damaged = cube.copy()
                    damaged[1, 0, 0] = value
                    pair = (damaged, cube) if damagedIsOurs else (cube, damaged)
                    inner, _border, notFinite = check.compareCubes(*pair)
                    self.assertEqual((inner, notFinite), (0.0, [2]))
                    failures = check.cubeFailures("S-N-900-01", inner, notFinite)
                    self.assertEqual(len(failures), 1)
                    self.assertRegex(failures[0], "S-N-900-01.*not finite.*band.* 2")

    def test_theLargestDifferenceIsJudgedAndTheBorderIsNot(self) -> None:
        check = loadCheck()
        cube = numpy.ones((2, 3, 3), numpy.float32)
        other = cube.copy()
        other[0, -1, :], other[1, :, -1] = 2, numpy.nan
        inner, border, notFinite = check.compareCubes(cube, other)
        self.assertEqual((inner, notFinite), (0.0, []))
        self.assertAlmostEqual(border, 6 / 10)
        self.assertEqual(check.cubeFailures("S-N-900-01", inner, notFinite), [])
        other[0, 0, 0] = 1.5
        inner, _border, notFinite = check.compareCubes(cube, other)
        self.assertEqual((inner, notFinite), (0.5, []))
        self.assertEqual(len(check.cubeFailures("S-N-900-01", inner, notFinite)), 1)


@unittest.skipUnless(os.name == "nt", "needs Windows PowerShell or pwsh")
class SessionScriptTests(CalibrationTestCase):
    SCRIPT = support.REPOSITORY_ROOT / "scripts" / "development" / "run-separated-session.ps1"

    def session(self, options: str, untilLine: str | None = None) -> str:
        shell = shutil.which("pwsh") or shutil.which("powershell")
        process = subprocess.Popen(
            [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
             f"& '{self.SCRIPT}' -NoUc1 -NoUc2 {options}; exit $LASTEXITCODE"],
            cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        lines: list = []
        reader = threading.Thread(target=lambda: lines.extend(process.stdout), daemon=True)
        reader.start()
        try:
            deadline = time.monotonic() + 2 * support.WAIT_SEC
            while process.poll() is None and time.monotonic() < deadline:
                if untilLine and any(re.search(untilLine, line) for line in list(lines)):
                    break
                time.sleep(0.05)
        finally:
            if process.poll() is None:
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               capture_output=True)
            process.wait(30)
            reader.join(10)
            process.stdout.close()
        return "".join(lines)

    def test_occupiedCubePortStopsBeforeStartingTheDistributor(self) -> None:
        port = support.freeBasePort() + 2
        with socket.socket() as other:
            other.bind(("127.0.0.1", port))
            other.listen()
            text = self.session(
                f"-RawCapture '{CAPTURE}' -CropSamples {CROP} -BandAveraging on "
                f"-AppPort {port} -StandInArguments '--app-header'")
        self.assertIn(f"127.0.0.1:{port}", text)
        self.assertNotIn("Started the distributor", text)

    def test_oneParameterNamesTheCaptureForBoth(self) -> None:
        # Relative, as an operator types it.
        text = self.session(
            f"-RawCapture '{CAPTURE}' -CropSamples {CROP} -BandAveraging on "
            f"-AppPort {support.freeBasePort() + 2} -StandInArguments '--band-interval','0' "
            "-DistributorArguments '--slicer-port','0','--uc1-port','0','--uc2-port','0'",
            untilLine=r"Cube complete")
        self.assertRegex(text, rf"\[stand-in\] .*sending cube {CAPTURE}")
        self.assertRegex(text, rf"\[distributor\] The raw cube was calibrated .*references of "
                               rf"{CAPTURE} \(the sender named the same capture\)")

    def test_noPassedOnArgumentChangesTheCaptureOrItsSender(self) -> None:
        """argparse takes the last of two and any clear abbreviation of an option."""
        variant = f"-RawCapture '{CAPTURE}' -CropSamples {CROP} -BandAveraging on "
        other = self.root / OTHER_CAPTURE / "raw_data.hdr"
        for options, named in (
                (f"-StandInArguments '--app-header','--cube','{other}'", "--cube"),
                (f"-StandInArguments '--cube={other}'", "--cube"),
                ("-StandInArguments '--base-port','28944'", "--base-port"),
                ("-StandInArguments '--bas=28944'", "--base-port"),
                ("-DistributorArguments '--app-port','28946'", "--app-port"),
                ("-DistributorArguments '--app-h=127.0.0.2'", "--app-host"),
                ("-DistributorArguments '--references-o','other'", "--references-of"),
                (f"-DistributorArguments '--captures','{self.root}'", "--captures"),
                ("-AppHost 127.0.0.2", "-AppHost")):
            with self.subTest(options=options):
                text = self.session(variant + options, untilLine="Started the")
                self.assertRegex(text, f"ERROR: -RawCapture .*{named}")
                self.assertNotIn("Started the", text)

    def test_theVariantHasNoDefault(self) -> None:
        for options, reason in (("-CropSamples 4", "needs -CropSamples and -BandAveraging"),
                                ("-BandAveraging on", "needs -CropSamples and -BandAveraging"),
                                ("-CropSamples 4 -BandAveraging on -RealApp", "leave out -Cube")):
            with self.subTest(options=options):
                text = self.session(f"-RawCapture '{CAPTURE}' {options}")
                self.assertIn(reason, text)
                self.assertNotIn("Started the", text)
