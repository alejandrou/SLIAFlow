"""Calibrate the app's raw cube with one capture's references (SLIA-051, ADR-0010).

The recipe was worked out from IUMA's 16 delivered captures, whose calibrated
cubes it gives to within 2.4e-7 outside the last line and the last sample
(docs/development/calibration.md). IUMA has not confirmed it: everything made
with it says that it is provisional. Per band:

1. the central crop, all lines by twice the delivered samples, of the raw cube,
   WR, DR and DR_WR;
2. half the size, with the kernel [1 3 3 1]/8 in both directions, the border
   pixel repeated;
3. 0.95 * (raw - DR) / (WR - DR_WR), with one dark band for all bands, clipped
   to 0-1.5. The division is the plain one: 0/0 gives 0, a positive value over 0
   gives 1.5, and a white below its dark keeps its sign. A saturated pixel is
   calibrated as any other;
4. with band averaging, the mean of bands b-5 to b+4, fewer at the ends.

The crop width and the band averaging are not in the raw cube, and a wrong one
gives a plausible image, so neither has a default. A cube that is a recorded
capture's `raw_data`, value by value, needs none of them named: `RecordedCaptures`
finds the capture, its references and its variant.

Prototype software, not clinically validated. Nothing here imports `slicer`,
and the references are only read.
"""

from __future__ import annotations

import hashlib
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy

from .shared import standIn

RECIPE_NAME = "lctf-flat-field"
RECIPE_VERSION = "1"
WHITE_FACTOR = 0.95
MAX_REFLECTANCE = 1.5
# Bands b-5 to b+4, as MATLAB's movmean(x, 10).
AVERAGE_BANDS_BEFORE = 5
AVERAGE_BANDS_AFTER = 4
WHITE_NAME = "WR"
DARK_NAME = "DR"
WHITE_DARK_NAME = "DR_WR"
RAW_DTYPE = numpy.dtype("uint16")
RAW_NAME = "raw_data"
DELIVERED_NAME = "LCTF_Calibrated_Cube_Single"
DELIVERED_DTYPE = numpy.dtype("float32")
CAPTURE_FILES = (RAW_NAME, WHITE_NAME, DARK_NAME, WHITE_DARK_NAME, DELIVERED_NAME)
# Whether IUMA averaged the bands, by the samples of the cube it delivered: so in all
# 16 captures. Another width is not guessed.
AVERAGING_BY_SAMPLES = {1080: False, 1301: True}
# numpy releases the interpreter while it computes; four leave room for the links.
THREADS = 4
# Lines averaged at once: the working memory stays small.
AVERAGE_LINES = 60


MATCH_NAMED = "the sender named the same capture"
MATCH_DECLARED = "match declared by the operator, not checked"
MATCH_PIXELS = "the cube is that capture's raw_data, value by value"
MATCH_PIXELS_NAMED = f"{MATCH_PIXELS}, and of the folders it may be from the sender named this"


class CalibrationError(ValueError):
    """These references cannot be used, or not for this cube; the text says why."""


def sizeText(shape) -> str:
    bands, lines, samples = shape
    return f"{samples} x {lines} x {bands}"


def halve(image: numpy.ndarray) -> numpy.ndarray:
    """Half the size in both directions with the kernel [1 3 3 1]/8, the border pixel repeated."""
    values = image.astype(numpy.float32)
    padded = numpy.concatenate([values[:1], values, values[-1:]])
    values = (padded[0:-3:2] + padded[3::2] + 3 * (padded[1:-2:2] + padded[2:-1:2])) / 8
    padded = numpy.concatenate([values[:, :1], values, values[:, -1:]], axis=1)
    return (padded[:, 0:-3:2] + padded[:, 3::2]
            + 3 * (padded[:, 1:-2:2] + padded[:, 2:-1:2])) / 8


def averageBands(values: numpy.ndarray, pool) -> None:
    """Replace each band by the mean of bands b-5 to b+4, in place."""
    bands = values.shape[0]
    first = numpy.maximum(numpy.arange(bands) - AVERAGE_BANDS_BEFORE, 0)
    last = numpy.minimum(numpy.arange(bands) + AVERAGE_BANDS_AFTER + 1, bands)
    counts = (last - first)[:, numpy.newaxis, numpy.newaxis]

    def average(start: int) -> None:
        part = values[:, start:start + AVERAGE_LINES]
        sums = numpy.zeros((bands + 1, *part.shape[1:]), dtype=numpy.float64)
        numpy.cumsum(part, axis=0, out=sums[1:])
        part[...] = (sums[last] - sums[first]) / counts

    list(pool.map(average, range(0, values.shape[1], AVERAGE_LINES)))


class References:
    """One capture's WR, DR and DR_WR, checked and reduced once, with the variant to apply."""

    def __init__(self, folder, captureName: str, cropSamples: int, bandAveraging: bool) -> None:
        self.folder = Path(folder)
        self.captureName = captureName
        # The samples delivered; the crop of the raw cube is twice as wide.
        self.cropSamples = int(cropSamples)
        self.bandAveraging = bool(bandAveraging)
        self.sha256: dict[str, str] = {}
        white, dark, whiteDark = (self._header(name)
                                  for name in (WHITE_NAME, DARK_NAME, WHITE_DARK_NAME))
        self.bands, self.lines, self.samples = white.shape
        self.wavelengths = white.wavelengths
        # The calibrated cube declares this grid, and the workers trust it.
        if not (all(math.isfinite(value) and value > 0 for value in self.wavelengths)
                and all(numpy.diff(self.wavelengths) > 0)):
            raise CalibrationError(f"The wavelengths of {WHITE_NAME} in {self.folder} do not rise "
                                   "from band to band as positive numbers.")
        for name, header in ((DARK_NAME, dark), (WHITE_DARK_NAME, whiteDark)):
            if header.shape != (1, self.lines, self.samples):
                raise CalibrationError(
                    f"{name} is {sizeText(header.shape)}, not one band of WR's "
                    f"{self.samples} x {self.lines}.")
        margin = self.samples - 2 * self.cropSamples
        if self.cropSamples < 1 or margin < 0 or margin % 2 or self.lines % 2:
            raise CalibrationError(
                f"A crop of {self.cropSamples} samples does not fit references of "
                f"{self.samples} x {self.lines}: twice that width has to fit in the middle.")
        self._crop = slice(margin // 2, margin // 2 + 2 * self.cropSamples)
        with ThreadPoolExecutor(THREADS) as pool:
            (self._dark,) = self._reduced(DARK_NAME, dark, pool)
            (whiteDarkBand,) = self._reduced(WHITE_DARK_NAME, whiteDark, pool)
            # What the recipe divides by, per band.
            self._white = self._reduced(WHITE_NAME, white, pool)
            self._white -= whiteDarkBand
        self.whiteNotAboveDark = int(numpy.count_nonzero(self._white <= 0))

    def _header(self, name: str):
        try:
            header = standIn.readHeader(self.folder / f"{name}.hdr")
        except (standIn.CubeError, OSError) as error:
            raise CalibrationError(f"The reference {name} in {self.folder} cannot be used: "
                                   f"{error}") from error
        if header.dtype != RAW_DTYPE:
            raise CalibrationError(f"{name} is {header.dtype.name}, not raw uint16 counts.")
        return header

    def _reduced(self, name: str, header, pool) -> numpy.ndarray:
        """Each band cropped and halved, float32, read once; keeps the file's SHA-256."""
        bands, lines, samples = header.shape
        reduced = numpy.empty((bands, lines // 2, self.cropSamples), dtype=numpy.float32)
        digest = hashlib.sha256()

        def reduce(index: int, band: numpy.ndarray) -> None:
            reduced[index] = halve(band[:, self._crop])

        pending: list = []
        with open(header.dataPath, "rb") as file:
            for index in range(bands):
                data = file.read(lines * samples * RAW_DTYPE.itemsize)
                if len(data) != lines * samples * RAW_DTYPE.itemsize:
                    raise CalibrationError(f"{header.dataPath.name} ended before band {index + 1}.")
                digest.update(data)
                pending.append(pool.submit(
                    reduce, index, numpy.frombuffer(data, dtype="<u2").reshape(lines, samples)))
                if len(pending) > 2 * THREADS:  # Bands read ahead stay few.
                    pending.pop(0).result()
        for task in pending:
            task.result()
        self.sha256[name] = digest.hexdigest()
        return reduced

    @property
    def outputShape(self) -> tuple:
        """(bands, lines, samples) of a calibrated cube."""
        return self._white.shape

    @property
    def nbytes(self) -> int:
        return self._white.nbytes + self._dark.nbytes

    def refusal(self, shape, wavelengths=()) -> str | None:
        """Why a raw cube of `shape` (bands, lines, samples) does not fit, or None.

        `wavelengths` holds each band's as the sender wrote it, or None. On some
        bands only, they are not known (contract section 3): the references' are
        not put in their place.
        """
        if tuple(shape) != (self.bands, self.lines, self.samples):
            return (f"the cube is {sizeText(shape)} and the references of {self.captureName} "
                    f"{sizeText((self.bands, self.lines, self.samples))}")
        present = [value for value in wavelengths if value is not None]
        if not present:
            return None
        if len(present) != self.bands:
            return (f"the cube declares a wavelength on {len(present)} of its {self.bands} bands, "
                    "so its wavelengths are not known")
        for number, (declared, expected) in enumerate(
                zip(present, self.wavelengths, strict=True), start=1):
            if float(declared) != expected:
                return (f"the cube's band {number} is {declared} nm and that of the references "
                        f"of {self.captureName} {expected:g} nm")
        return None

    def calibrate(self, raw: numpy.ndarray, out: numpy.ndarray) -> None:
        """Write the calibrated cube of `raw` in `out`, float32 of `outputShape`."""
        def calibrateBand(index: int) -> None:
            with numpy.errstate(divide="ignore", invalid="ignore"):
                values = (WHITE_FACTOR * (halve(raw[index][:, self._crop]) - self._dark)
                          / self._white[index])
            numpy.nan_to_num(values, copy=False, nan=0.0, posinf=MAX_REFLECTANCE, neginf=0.0)
            numpy.clip(values, 0.0, MAX_REFLECTANCE, out=out[index])

        with ThreadPoolExecutor(THREADS) as pool:
            list(pool.map(calibrateBand, range(self.bands)))
            if self.bandAveraging:
                averageBands(out, pool)

    def detail(self, match: str) -> str:
        """The calibration's provenance, for the cube and every result made from it.

        `match` is how the cube is known to belong to these references: a `MATCH_` text.
        """
        hashes = ", ".join(f"{name} {self.sha256[name]}"
                           for name in (WHITE_NAME, DARK_NAME, WHITE_DARK_NAME))
        return (f"calibrated by the distributor, provisional, not confirmed by IUMA: recipe "
                f"{RECIPE_NAME} {RECIPE_VERSION}, crop {self.cropSamples} samples, band averaging "
                f"{'on' if self.bandAveraging else 'off'}, references of {self.captureName} "
                f"({match}), SHA-256 {hashes}")


def captureVariant(folder) -> tuple:
    """(crop samples, band averaging) of a recorded capture, from the cube IUMA delivered.

    Raises CalibrationError unless `raw_data`, `WR` and that cube are of one capture
    by their types, sizes and wavelengths: the app declares no wavelengths, so only
    the files can show it. `References` checks DR and DR_WR.
    """
    folder = Path(folder)
    headers = {}
    for name, dtype in ((RAW_NAME, RAW_DTYPE), (WHITE_NAME, RAW_DTYPE),
                        (DELIVERED_NAME, DELIVERED_DTYPE)):
        try:
            header = headers[name] = standIn.readHeader(folder / f"{name}.hdr")
        except (standIn.CubeError, OSError) as error:
            raise CalibrationError(f"{name}: {error}") from error
        if header.dtype != dtype:
            raise CalibrationError(f"{name} is {header.dtype.name}, not {dtype.name}")
    raw, white, delivered = headers.values()
    if white.shape != raw.shape:
        raise CalibrationError(f"{WHITE_NAME} is {sizeText(white.shape)} and {RAW_NAME} "
                               f"{sizeText(raw.shape)}")
    bands, lines, _samples = raw.shape
    samples = delivered.shape[2]
    if delivered.shape != (bands, lines // 2, samples):
        raise CalibrationError(f"{DELIVERED_NAME} is {sizeText(delivered.shape)}, not "
                               f"{lines // 2} lines and {bands} bands")
    for name in (RAW_NAME, DELIVERED_NAME):
        if headers[name].wavelengths != white.wavelengths:
            raise CalibrationError(f"the wavelengths of {name} are not those of {WHITE_NAME}")
    if samples not in AVERAGING_BY_SAMPLES:
        raise CalibrationError(f"it was delivered with {samples} samples: whether its bands are "
                               "averaged is not known")
    return samples, AVERAGING_BY_SAMPLES[samples]


def captureReferences(folder) -> References:
    """A recorded capture's own references, with its variant, once its files agree."""
    folder = Path(folder)
    return References(folder, folder.name, *captureVariant(folder))


class RecordedCaptures:
    """The captures under a folder, to find the one a raw cube is and calibrate it with its own.

    IUMA's app sends a loaded cube as the file holds it, so the values name the
    capture although the message does not. The folder is only read.
    """

    def __init__(self, folder) -> None:
        self.folder = Path(folder)
        # The last capture's, kept while its files stay as they were: the same cube
        # is usually sent again.
        self._references: References | None = None
        self._files: tuple = ()

    def find(self, raw: numpy.ndarray) -> tuple:
        """(the captures whose raw_data equals `raw` in every value, those not known to differ).

        Two dicts by folder. The first holds the state of the capture's files from
        before the comparison, so that a later change can be told; the second, why
        the folder could not be compared.
        """
        found, unresolved = {}, {}
        for folder in sorted({path.parent for path in self.folder.rglob(f"{RAW_NAME}.*")}):
            try:
                files = self._filesOf(folder)
                header = standIn.readHeader(folder / f"{RAW_NAME}.hdr")
                if (header.dtype == RAW_DTYPE and header.shape == raw.shape
                        and self._equal(header.dataPath, raw)):
                    found[folder] = files
            except (standIn.CubeError, OSError) as error:
                if self._mayHold(folder, raw.nbytes):
                    unresolved[folder] = str(error)
        return found, unresolved

    @staticmethod
    def _mayHold(folder: Path, size: int) -> bool:
        """Whether a raw_data that could not be compared is large enough to be a cube of `size`."""
        try:
            return any(path.stat().st_size >= size for path in folder.glob(f"{RAW_NAME}.*")
                       if path.suffix.lower() != ".hdr")
        except OSError:
            return True

    @staticmethod
    def _equal(dataPath: Path, raw: numpy.ndarray) -> bool:
        band = numpy.empty(raw.shape[1:], dtype="<u2")
        with open(dataPath, "rb") as file:
            # Another capture differs in its first band, so only the right file is read whole.
            return all(file.readinto(band) == band.nbytes and numpy.array_equal(band, expected)
                       for expected in raw)

    def _choose(self, raw: numpy.ndarray, named: str | None) -> tuple:
        """(the one capture `raw` can be, its files' state from before the comparison, how that
        is known); `named` is the sender's word."""
        found, unresolved = self.find(raw)
        inDoubt = "; ".join(f"raw_data in {folder.relative_to(self.folder)} could not be compared "
                            f"with it ({reason})" for folder, reason in unresolved.items()
                            if named in (None, folder.name))
        if not found:
            raise CalibrationError(f"it is not the raw cube of any recorded capture in "
                                   f"{self.folder}, so its white and dark references are not known"
                                   + (f"; {inDoubt}" if inDoubt else ""))
        chosen = [folder for folder in found if named in (None, folder.name)]
        if not chosen:
            raise CalibrationError(f"the sender says it is capture {named}, and its values are "
                                   f"those of {', '.join(folder.name for folder in found)}")
        if len(chosen) > 1:
            places = ", ".join(str(folder.relative_to(self.folder)) for folder in chosen)
            raise CalibrationError(f"its values are those of raw_data in {places}: more than one "
                                   "folder, so whose references apply is not known")
        if inDoubt:
            raise CalibrationError(f"its values are those of {chosen[0].name}, but {inDoubt}, so "
                                   "whose references apply is not known")
        match = MATCH_PIXELS if len(found) == 1 and not unresolved else MATCH_PIXELS_NAMED
        return chosen[0], found[chosen[0]], match

    @staticmethod
    def _filesOf(folder: Path) -> tuple:
        """What tells whether a capture's files were changed or replaced."""
        states = []
        for path in sorted(folder.iterdir()):
            if path.stem in CAPTURE_FILES:
                state = path.stat()
                states.append((path, state.st_size, state.st_mtime_ns, state.st_ino))
        return tuple(states)

    def referencesFor(self, raw: numpy.ndarray, named: str | None = None) -> tuple:
        """(the references of the capture `raw` is, how they match it).

        `named` is the capture the sender says it is, or None. Raises
        CalibrationError saying why there are none.
        """
        folder, files, match = self._choose(raw, named)
        references = self._references if self._files == files else None
        if references is None:
            self._references = None  # Its memory first.
            try:
                references = captureReferences(folder)
            except CalibrationError as error:
                raise CalibrationError(f"it is capture {folder.name}, whose files cannot be "
                                       f"used: {error}") from error
        # Also for references kept from before: the pixels compared and the references
        # have to be of the same files.
        if self._filesOf(folder) != files:
            raise CalibrationError(f"it is capture {folder.name}, whose files changed while "
                                   "they were read")
        self._references, self._files = references, files
        return references, match
