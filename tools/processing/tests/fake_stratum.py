"""The combined app with the fake UC1 and UC2 programs, for the session's tests (SLIA-058)."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

# First: `stratum_processing` puts tools/simulators, which has a `tests` too, on the path.
from tests import support, test_uc1, test_uc2  # noqa: E402, I001
from stratum_processing import stratum_app  # noqa: E402

if __name__ == "__main__":
    support.closeWhenFileExists("FAKE_STRATUM_CLOSE_FILE")
    raise SystemExit(stratum_app.main(
        processTypes=(test_uc1.FakeUc1Process, test_uc2.FakeUc2Process)))
