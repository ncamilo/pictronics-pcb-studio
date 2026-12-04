"""Worker-safe tasks: no QWidget access, only local source data and files."""
from pathlib import Path
import json


def import_inputs(progress, *, name, top="", bottom="", outline="", drills=(), repair_outline=False, archive="", reviewed=None):
    from pcb_studio.infrastructure.cam.project_file import capture_sources, capture_archive_sources, import_sources
    if reviewed is not None:
        if not archive or top or bottom or outline or drills or repair_outline:
            raise ValueError("Invalid reviewed archive selection")
        # Import the exact bytes that were reviewed, not a changed ZIP on disk.
        sources=reviewed
    elif archive:
        if top or bottom or outline or drills:
            raise ValueError("Choose ZIP or individual files, not both")
        sources=capture_archive_sources(archive,progress=progress,repair_outline=repair_outline)
    else:
        sources = capture_sources(top,bottom,outline,drills,progress=progress,repair_outline=repair_outline)
    project = import_sources(name,sources,progress=progress)
    return project,sources


def repair_project_outline(progress, project, sources):
    """Use original embedded bytes; approval affects only the derived outline."""
    from pcb_studio.infrastructure.cam.project_file import import_sources
    if project.outline is not None or not project.open_outline_paths or not project.outline_gaps_mm:
        raise ValueError("No repairable open outline")
    approved=[dict(s,repair_outline=True) if s["role"]=="outline" else dict(s) for s in sources]
    fixed=import_sources(project.name,approved,progress=progress)
    if (fixed.outline is None or fixed.open_outline_paths
            or fixed.outline.repair_gaps_mm!=project.outline_gaps_mm
            or fixed.copper!=project.copper or fixed.drills!=project.drills):
        raise ValueError("Repaired project differs from the reviewed geometry")
    return fixed,approved


def write_geometry(path,data,frame):
    from pcb_studio.infrastructure.cam.work_geometry import work_geometry
    if not str(path).lower().endswith(".cam.json"):
        raise ValueError("Use .cam.json for offline geometry")
    Path(path).write_text(json.dumps(work_geometry(data,frame),indent=2,allow_nan=False)+"\n",encoding="utf-8")


def write_double_geometry(path,job,progress=None):
    """Explicit multi-frame offline exchange, not the single-face schema or NC."""
    from dataclasses import asdict
    import os
    import tempfile
    destination=Path(path)
    if not str(destination).lower().endswith(".cam.json"):
        raise ValueError("Use .cam.json for offline geometry")
    phases=[]
    for phase in job.phases:
        if progress:
            progress("Preparing "+phase.name)
        stages=[]
        for stage in phase.stages:
            stages.append(dict(operation=stage.operation,diameter_mm=stage.diameter_mm,
                               feature_count=stage.feature_count,paths=job.paths_work(phase,stage)))
        phases.append(dict(name=phase.name,face=phase.face,work_frame=asdict(phase.frame),
                           stages=stages))
    data=dict(format="offline-double-sided-cam-geometry",schema_version=1,units="mm",
              coordinate_system="individual fixture work XY per phase",
              manufacturing_ready=False,project=job.project_name,registration=asdict(job.registration),
              isolation_complete=job.isolation_complete,phases=phases,
              diagnostics=[dict(face=side,**asdict(d)) for side,d in job.diagnostics])
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=destination.parent,
                                        prefix=".cam-",suffix=".tmp",delete=False) as stream:
            temporary=Path(stream.name)
            json.dump(data,stream,allow_nan=False,separators=(",",":"))
            stream.write("\n")
        os.replace(temporary,destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
