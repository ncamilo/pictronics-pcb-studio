"""Worker-safe tasks: no QWidget access, only local source data and files."""
from pathlib import Path
import json


def import_inputs(progress, *, name, top="", bottom="", outline="", drills=()):
    from pcb_studio.infrastructure.cam.project_file import capture_sources, import_sources
    sources = capture_sources(top,bottom,outline,drills,progress=progress)
    project = import_sources(name,sources,progress=progress)
    return project,sources


def write_geometry(path,data,frame):
    from pcb_studio.infrastructure.cam.work_geometry import work_geometry
    if not str(path).lower().endswith(".cam.json"):
        raise ValueError("Use .cam.json for offline geometry")
    Path(path).write_text(json.dumps(work_geometry(data,frame),indent=2,allow_nan=False)+"\n",encoding="utf-8")
