"""Standard-library test runner for `stratum_processing`.

Nothing under `stratum_processing` imports `slicer`; the distributor runs in its
own process beside Slicer, so its tests run under the repository `.venv`.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROCESSING_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent


def main() -> int:
    if str(PROCESSING_ROOT) not in sys.path:
        sys.path.insert(0, str(PROCESSING_ROOT))

    suite = unittest.TestLoader().discover(
        str(TESTS_ROOT), pattern="test_*.py", top_level_dir=str(PROCESSING_ROOT)
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.testsRun == 0:
        print("ERROR: no test ran.", file=sys.stderr)
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
