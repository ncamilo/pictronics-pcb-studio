"""NC serialization stress benchmark, using only synthetic CAM geometry.

Densify already planned straight edges without changing their shape. This
exercises export/readback at panel scale independently of Gerber parsing.
No machine operation; temporary output is deleted after verification.
"""
from dataclasses import replace
import json
from math import ceil, dist
from pathlib import Path
import tempfile
from time import perf_counter

from pcb_studio.domain.pcb import BoardOutline, PCBProject, CopperLayer, CopperPolygon
from pcb_studio.domain.depth import DepthSetup
from pcb_studio.domain.tools import ProcessSettings
from pcb_studio.domain.work_frame import WorkFrame
from pcb_studio.infrastructure.cam.job_preview import plan_job_preview
from pcb_studio.infrastructure.cam.multi_tool_preview import ToolSpec
from pcb_studio.infrastructure.cam.nc_stream import export_stream
from pcb_studio.infrastructure.cam.motion_preview import estimate_motion_budget, MAX_PREVIEW_EVENTS


def rect(x,y,w,h):
    return ((x,y),(x+w,y),(x+w,y+h),(x,y+h),(x,y))


def dense(path,factor):
    # Retain all original vertices, including endpoints of open paths.
    points=[]
    for a,b in zip(path,path[1:]):
        points.append(a)
        points.extend((a[0]+(b[0]-a[0])*k/factor,
                       a[1]+(b[1]-a[1])*k/factor) for k in range(1,factor))
    points.append(path[-1])
    return tuple(points)


def main():
    outline=BoardOutline("outline",rect(0,0,30,20))
    stock=BoardOutline("stock",rect(-5,-5,40,30))
    copper=CopperLayer("copper","bottom",tuple(
        CopperPolygon(rect(x,y,2,2)) for x in (3,9,15,21) for y in (3,9,15)))
    project=PCBProject("synthetic-stress",(copper,),(),outline)
    job=plan_job_preview(project,stock,isolation_tools=(ToolSpec(0.15,5,0.1,"fixed"),),
                         target_width_mm=0.15,cutout_diameter_mm=1)
    iso=job.isolation.stages[0]
    assert iso.rejection is None and iso.rings
    edges=sum(len(r.coordinates)-1 for r in iso.rings)
    factor=ceil(1_140_000/edges)
    rings=tuple(replace(r,coordinates=dense(r.coordinates,factor)) for r in iso.rings)
    length=sum(dist(a,b) for r in rings for a,b in zip(r.coordinates,r.coordinates[1:]))
    assert abs(length-iso.selected_length_mm)<1e-5
    iso=replace(iso,rings=rings)
    job=replace(job,isolation=replace(job.isolation,stages=(iso,)))
    params=tuple(ProcessSettings(0.1,0.1,30,10000,100) if s.operation=="isolation"
                 else ProcessSettings(1.6,0.8,30,10000,80) for s in job.stages)
    budget=sum(estimate_motion_budget(job,params))
    assert budget>MAX_PREVIEW_EVENTS
    messages=[]
    with tempfile.TemporaryDirectory(prefix="nc-stress-") as temp:
        started=perf_counter()
        folder=export_stream(temp,job,DepthSetup(1.6,3,0.1),params,
                             start_xy=(-5,-5),frame=WorkFrame((1,2),"x"),
                             progress=messages.append)
        seconds=perf_counter()-started
        manifest=json.loads((folder/"manifest.json").read_text())
        assert manifest["manufacturing_ready"] is False
        assert manifest["export_mode"]=="streaming"
        assert manifest["estimated_event_upper_bound"]==budget
        assert len(manifest["stages"])==len(job.stages)
        total=sum(s["movements"] for s in manifest["stages"])
        assert MAX_PREVIEW_EVENTS<total<=budget
        assert sum(s["collapsed_moves"] for s in manifest["stages"])==0
        for stage in manifest["stages"]:
            with (folder/stage["file"]).open(encoding="ascii") as stream:
                assert sum(1 for _ in stream)==stage["movements"]+7
        percentages=[int(m.split("%")[0].split()[-1]) for m in messages if m.startswith("NC progress ")]
        assert percentages==sorted(percentages) and percentages[-1]==100
        size=sum((folder/s["file"]).stat().st_size for s in manifest["stages"])
        print("NC STREAM STRESS "+json.dumps(dict(
            estimated_events=budget,verified_movements=total,bytes=size,
            seconds=seconds,paths=len(rings),stages=len(manifest["stages"]),
            collapsed_moves=0,progress_complete=True,manufacturing_ready=False)),
            flush=True)


if __name__=="__main__":
    main()
