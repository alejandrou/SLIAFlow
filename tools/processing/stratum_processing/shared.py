"""The code the processing side shares with SLIAFlow and the stand-in, loaded in place.

There is one reader of the app's HS cube stream, `SLIAFlowReceivedCube` in
SLIAFlowLib, and one sender, `stratum_sim.igtl_transport`. Neither is copied
here (SLIA-047 requirement 2). The same holds for UC2's run and its checks
(`SLIAFlowUc2Run`, `SLIAFlowUc1Run`), the rule that makes a received cube
runnable (`SLIAFlowWorkCube`) and the result link's messages (`SLIAFlowResults`),
which the UC2 process uses (SLIA-048), and UC1's run and band mapping
(`SLIAFlowUc1Run`, `SLIAFlowUc1Input`), which the UC1 process uses (SLIA-049). SLIAFlowLib's `__init__` imports Slicer,
so the package is registered without running it, as
`scripts/development/check-captures.py` does, and only modules that need
nothing from Slicer are imported from it. `tools/simulators` is put on the path
for `stratum_sim`, whose reader of ENVI headers the calibration uses (SLIA-051).

Both are found by their place in the repository: moving either breaks this
module, and every processing test fails on its import.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SLIAFLOW_LIB = REPOSITORY_ROOT / "extensions" / "SLIAFlow" / "SLIAFlow" / "SLIAFlowLib"
SIMULATORS_ROOT = REPOSITORY_ROOT / "tools" / "simulators"

if "SLIAFlowLib" not in sys.modules:
    _library = types.ModuleType("SLIAFlowLib")
    _library.__path__ = [str(SLIAFLOW_LIB)]
    sys.modules["SLIAFlowLib"] = _library
if str(SIMULATORS_ROOT) not in sys.path:
    sys.path.insert(0, str(SIMULATORS_ROOT))

from SLIAFlowLib import SLIAFlowReceivedCube as receivedCube  # noqa: E402
from SLIAFlowLib import SLIAFlowResults as results  # noqa: E402
from SLIAFlowLib import SLIAFlowUc1Input as uc1Input  # noqa: E402
from SLIAFlowLib import SLIAFlowUc1Run as uc1Run  # noqa: E402
from SLIAFlowLib import SLIAFlowUc2Run as uc2Run  # noqa: E402
from SLIAFlowLib import SLIAFlowWorkCube as workCube  # noqa: E402
from stratum_sim import contract, igtl_transport  # noqa: E402
from stratum_sim import iuma_app_standin as standIn  # noqa: E402

__all__ = ["REPOSITORY_ROOT", "contract", "igtl_transport", "receivedCube", "results", "standIn",
           "uc1Input", "uc1Run", "uc2Run", "workCube"]
