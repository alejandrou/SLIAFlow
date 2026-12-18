"""SLIAFlow scripted-module entry point."""

from SLIAFlowLib import (
    SLIAFlowLogic,
    SLIAFlowParameterNode,
    SLIAFlowTest,
    SLIAFlowWidget,
)
from slicer.i18n import tr as _
from slicer.i18n import translate
from slicer.ScriptedLoadableModule import ScriptedLoadableModule


class SLIAFlow(ScriptedLoadableModule):
    """Register the SLIAFlow scripted module with 3D Slicer."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.parent.title = _("SLIAFlow")
        self.parent.categories = [
            translate("qSlicerAbstractCoreModule", "STRATUM")
        ]
        self.parent.dependencies = []
        self.parent.contributors = ["STRATUM project contributors"]
        self.parent.helpText = _(
            "SLIAFlow is the non-clinical 3D Slicer visualization component of "
            "the STRATUM demonstrator. On Capture it runs UC1 tumour "
            "classification and UC2 vessel enhancement on a recorded IUMA LCTF "
            "capture, or on a compatible calibrated float32 cube received from "
            "IUMA's acquisition app, and shows their output images as written. "
            "Raw cubes can be displayed but not processed. It does not interpret "
            "diagnostic images."
        )
        self.parent.acknowledgementText = _(
            "Prototype software only. Not clinically validated. Do not use with "
            "private or identifiable patient data."
        )


__all__ = [
    "SLIAFlow",
    "SLIAFlowLogic",
    "SLIAFlowParameterNode",
    "SLIAFlowTest",
    "SLIAFlowWidget",
]
