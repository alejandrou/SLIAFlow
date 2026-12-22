"""The processes between IUMA's acquisition app and Slicer (ADR-0008).

SLIA-047 adds the distributor: the one client of the app's HS cube port, which
gives each complete cube a capture ID and sends it to Slicer, UC1 and UC2. The
message contract is docs/architecture/SLIAFLOW_PROCESSING_CONTRACT.md.

Prototype software, not clinically validated. Nothing here imports `slicer`; it
runs under the repository-root `.venv`.
"""

from __future__ import annotations

import sys

MINIMUM_PYTHON_VERSION = (3, 10)

if sys.version_info < MINIMUM_PYTHON_VERSION:  # pragma: no cover - guard, not behaviour
    raise RuntimeError(
        "stratum_processing requires Python 3.10 or newer; use the repository-root .venv."
    )

__all__ = ["distributor", "links", "shared"]
