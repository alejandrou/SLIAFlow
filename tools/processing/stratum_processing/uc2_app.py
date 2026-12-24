"""The UC2 app (SLIA-057): the UC2 process (`uc2.py`) with a window that shows its map.

It has no controls. The options are the UC2 process's. Run it from
tools/processing:

    ..\\..\\.venv\\Scripts\\python.exe -m stratum_processing.uc2_app

Prototype software, not clinically validated. Nothing here imports `slicer`.
"""

from __future__ import annotations

import functools

from . import uc2, window
from .child_process import PopenProcess


class Uc2Window(window.WorkerWindow):
    # As Slicer names the panel.
    TITLE = "Enhanced Vascularization"


def main(argv=None, processType=PopenProcess) -> int:
    return uc2.main(argv, processType, functools.partial(window.runApp, windowType=Uc2Window),
                    "uc2_app")


if __name__ == "__main__":
    raise SystemExit(main())
