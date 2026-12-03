"""Import port independent of Gerbonara and Shapely."""
from pathlib import Path
from typing import Literal, Protocol
from pcb_studio.domain.pcb import BoardOutline, PanelOutline, CopperLayer, DrillLayer


class PCBImportError(ValueError):
    """Unsupported or invalid PCB input."""


class OpenOutlinePreview(PCBImportError):
    """Repairable open profile; preserve raw paths without authorizing CAM."""
    def __init__(self,paths,gaps_mm):
        super().__init__("Open EasyEDA outline; approve endpoint correction to plan CAM")
        self.paths=paths
        self.gaps_mm=gaps_mm


class PCBImporter(Protocol):
    def copper(self, path: Path, side: Literal["top", "bottom"]) -> CopperLayer: ...
    def drills(self, path: Path) -> DrillLayer: ...
    def outline(self, path: Path) -> BoardOutline | PanelOutline: ...
