"""Turn a received cube into the ENVI cube UC1 and UC2 read, or say why it cannot be.

SLIA-036 decided how a cube received from the app is written for the runs
(owner decision 3): ENVI float32, band sequential, under the names UC2 reads,
in a folder the next cube overwrites. SLIAFlow did this in its logic; since
SLIA-048 the UC2 process does it too, so the rule lives here, where nothing
imports Slicer (ADR-0008: the checks are moved, not rewritten).

- A raw uint16 cube is refused: SLIAFlow does no calibration of its own.
- Wavelengths (contract section 3): a cube that declares one on every band uses
  them; one that declares none and has 109 bands is taken to be on IUMA's LCTF
  grid, and says so; any other is refused, including one that declares
  wavelengths on some bands only.

The values are written as received, never rescaled.
"""

import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .SLIAFlowCalibratedCube import (
    ENVI_DATA_TYPE_FLOAT32,
    CalibratedCube,
    CalibratedCubeError,
    loadCalibratedCube,
)
from .SLIAFlowUc1Input import LCTF_WAVELENGTHS_NM
from .SLIAFlowUc2Run import CALIBRATED_DATA_NAME, CALIBRATED_HEADER_NAME

try:
    from slicer.i18n import tr as _
except ImportError:  # Outside Slicer, messages stay in English.
    def _(text):
        return text

__all__ = ["CalibratedCubeError"]

# The name UC1 and UC2 know a received cube by: the folder it is written to.
WORK_CUBE_NAME = "received-from-app"
ASSUMED_WAVELENGTHS_TEXT = "460-1000 nm in 5 nm steps (LCTF grid), assumed: the app sends none"
RAW_REFUSAL = _(
    "The cube received from the app is raw uint16 counts. UC1 and the blood-vessel "
    "enhancement wait for IUMA's calibrated float32 stream: SLIAFlow does no calibration "
    "of its own."
)
NO_WAVELENGTHS_REFUSAL = _(
    "The cube received from the app has {bands} bands, and the app sends no wavelengths, "
    "so it is shown but not classified. Only a 109-band cube is taken to be on the LCTF grid."
)
PARTIAL_WAVELENGTHS_REFUSAL = _(
    "The cube received declares a wavelength on {declared} of its {bands} bands, so its "
    "wavelengths are not known and it is not run."
)


@dataclass(frozen=True)
class WorkWavelengths:
    """The wavelengths a cube is run with, in nm, and whether they were assumed."""

    values: tuple
    assumed: bool


def wavelengthsForRun(dtype, bands: int, declared=()) -> WorkWavelengths:
    """The wavelengths to run a received cube with, or CalibratedCubeError saying why not.

    `declared` holds each band's wavelength as the sender wrote it, or None.
    """
    if not np.issubdtype(np.dtype(dtype), np.floating):
        raise CalibratedCubeError(RAW_REFUSAL)
    declared = tuple(declared) or (None,) * bands
    present = [value for value in declared if value is not None]
    if not present:
        if bands != len(LCTF_WAVELENGTHS_NM):
            raise CalibratedCubeError(NO_WAVELENGTHS_REFUSAL.format(bands=bands))
        return WorkWavelengths(tuple(LCTF_WAVELENGTHS_NM), True)
    if len(present) != bands or len(declared) != bands:
        raise CalibratedCubeError(PARTIAL_WAVELENGTHS_REFUSAL.format(
            declared=len(present), bands=bands))
    # The reader refused a wavelength that is not a finite number (contract 2).
    return WorkWavelengths(tuple(float(value) for value in declared), False)


def writeWorkCube(folder, values, wavelengths, description: str) -> CalibratedCube:
    """Write `values` (bands, lines, samples) as the ENVI float32 cube UC1 and UC2 read.

    Each file is written under a temporary name and renamed into place, so a
    reader never sees half a cube. The cube is then described as for any cube
    on disk, with the same checks.
    """
    values = np.asarray(values)
    bands, lines, samples = values.shape
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    dataPath = folder / CALIBRATED_DATA_NAME
    headerPath = folder / CALIBRATED_HEADER_NAME
    partialData = dataPath.with_name(dataPath.name + ".partial")
    partialHeader = headerPath.with_name(headerPath.name + ".partial")
    try:
        np.ascontiguousarray(values, dtype="<f4").tofile(partialData)
        rows = [", ".join(f"{value:g}" for value in wavelengths[index:index + 6])
                for index in range(0, len(wavelengths), 6)]
        # No semicolon in the description: ENVI readers, SLIAFlow's own
        # included, take one as the start of a comment.
        partialHeader.write_text(
            "ENVI\n"
            f"description = {{{description.replace(';', ',')}}}\n"
            f"samples = {samples}\nlines = {lines}\nbands = {bands}\n"
            f"header offset = 0\ndata type = {ENVI_DATA_TYPE_FLOAT32}\n"
            "interleave = bsq\nbyte order = 0\nwavelength units = Nanometers\n"
            "wavelength = {" + ",\n".join(rows) + "}\n",
            encoding="ascii", errors="replace")
        os.replace(partialData, dataPath)
        os.replace(partialHeader, headerPath)
    finally:
        partialData.unlink(missing_ok=True)
        partialHeader.unlink(missing_ok=True)
    return loadCalibratedCube(headerPath)


def removeWorkCube(folder) -> None:
    """Delete the cube written in `folder`, if there is one."""
    folder = Path(folder)
    for name in (CALIBRATED_DATA_NAME, CALIBRATED_HEADER_NAME):
        (folder / name).unlink(missing_ok=True)
