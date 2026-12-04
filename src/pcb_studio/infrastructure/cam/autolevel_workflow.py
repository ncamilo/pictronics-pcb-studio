"""Connect current CAM isolation stage to the verified offline compensation pipeline."""
from dataclasses import dataclass,replace
from tempfile import TemporaryDirectory
from pathlib import Path
import json
from pcb_studio.domain.height_map_file import SavedMap
from pcb_studio.infrastructure.cam.nc_stream import export_stream
from pcb_studio.infrastructure.cam.autolevel_compensation import MAX_SOURCE_BYTES
from pcb_studio.infrastructure.cam.autolevel_review import review_stage,Review

@dataclass(frozen=True)
class CamReview:
    label: str
    review: Review
    snapshot: SavedMap

def review_cam_stage(job,setup,settings,index,snapshot,*,start_xy,frame,progress=None,**options):
    """No user NC file or physical motion. Select exactly one isolation tool.
    Temporary original NC is independently verified by the existing exporter,
    then compensated and independently read back. No temporary files retained.
    """
    settings=tuple(settings)
    if (type(index) is not int or not 0<=index<len(job.stages) or
            len(settings)!=len(job.stages) or job.stages[index].operation!="isolation"):
        raise ValueError("Select a single isolation stage with matching process settings")
    if not isinstance(snapshot,SavedMap):
        raise ValueError("Complete saved map required")
    selected=replace(job,stages=(job.stages[index],))
    with TemporaryDirectory(prefix="pcb-autolevel-") as root:
        folder=export_stream(root,selected,setup,(settings[index],),start_xy=start_xy,
                            frame=frame,isolation_only=True,progress=progress,**options)
        data=json.loads((folder/"manifest.json").read_text(encoding="utf-8"))
        row,=data["stages"]
        file=folder/row["file"]
        with file.open("rb") as f:
            source=f.read(MAX_SOURCE_BYTES+1)
        if len(source)>MAX_SOURCE_BYTES:
            raise ValueError("Isolation stage exceeds 16 MiB compensation review limit")
        if progress:
            progress("Compensating isolation and checking serialized XYZ")
        review=review_stage(source.decode("ascii"),snapshot)
        return CamReview(f"{job.project_name} | {job.copper_side} | isolation stage {index+1} | "
                         f"{job.stages[index].diameter_mm:g} mm tool",review,snapshot)
