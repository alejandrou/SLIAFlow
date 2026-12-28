"""The UC1 app (SLIA-057): the UC1 process (`uc1.py`) with a window that shows its images.

The selector chooses which of the five images of the run on screen is seen; it
starts nothing. The options are the UC1 process's. Run it from
tools/processing:

    ..\\..\\.venv\\Scripts\\python.exe -m stratum_processing.uc1_app

Prototype software, not clinically validated. Nothing here imports `slicer`.
"""

from __future__ import annotations

import functools

from PySide6.QtWidgets import QComboBox, QHBoxLayout

from . import uc1, window
from .child_process import PopenProcess

_CLASS_COLOURS = ("each pixel is painted with its class: green normal tissue, red tumour, blue "
                  "hypervascularised, black background.")
# File name, name in the selector, and what it means, as Slicer's panel says.
OUTPUTS = (
    ("svm.bmp", "SVM", f"SVM: {_CLASS_COLOURS}"),
    ("knn.bmp", "KNN", f"KNN: {_CLASS_COLOURS}"),
    ("kmeans.bmp", "K-means", "K-means colours clusters with no fixed meaning."),
    ("pca.bmp", "PCA", "PCA is not a classification."),
    ("imageRGB.bmp", "RGB image", "RGB image: UC1's majority-voting map."),
)
# What Slicer shows first (SLIAFlowParameterNode.DEFAULT_RESULT_OUTPUT).
DEFAULT_OUTPUT = "imageRGB.bmp"


class Uc1Window(window.WorkerWindow):
    # As Slicer names the panel.
    TITLE = "Tumour Delineation"

    def _addControls(self, layout) -> None:
        self.selector = QComboBox()
        for fileName, name, _meaning in OUTPUTS:
            self.selector.addItem(name, fileName)
        self.selector.setCurrentIndex(self.selector.findData(DEFAULT_OUTPUT))
        self.meaning = window.textLabel("")
        row = QHBoxLayout()
        row.addWidget(window.textLabel("Image:"))
        row.addWidget(self.selector)
        row.addWidget(self.meaning, 1)
        layout.addLayout(row)
        self._showMeaning()
        self.selector.currentIndexChanged.connect(self._onSelected)

    def _showMeaning(self) -> None:
        self.meaning.setText(OUTPUTS[self.selector.currentIndex()][2])

    def _onSelected(self, _index: int) -> None:
        self._showMeaning()
        self.showImage()

    def _pixels(self, outputs: dict):
        return outputs[self.selector.currentData()]


def main(argv=None, processType=PopenProcess) -> int:
    return uc1.main(argv, processType, functools.partial(window.runApp, windowType=Uc1Window),
                    "uc1_app")


if __name__ == "__main__":
    raise SystemExit(main())
