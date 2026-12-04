"""Offline full-job comparison; never sends NC or machine commands."""
import argparse
from dataclasses import asdict
from pathlib import Path
from statistics import median
from time import perf_counter
import json

from pcb_studio.domain.pcb import BoardOutline, CopperLayer, CopperPolygon, PCBProject, DrillLayer, Drill
from pcb_studio.domain.work_frame import RegistrationSettings
from pcb_studio.infrastructure.cam.double_side_job import plan_double_side_job
from pcb_studio.infrastructure.cam.multi_tool_preview import ToolSpec


def rectangle(x,y,w,h):
    return ((x,y),(x+w,y),(x+w,y+h),(x,y+h),(x,y))


def synthetic():
    top=tuple(CopperPolygon(rectangle(2+3*x,2+3*y,1,1)) for x in range(12) for y in range(8))
    bottom=tuple(CopperPolygon(rectangle(2.5+3*x,2.5+3*y,1.1,1)) for x in range(12) for y in range(8))
    drills=DrillLayer("synthetic",(Drill((3,3),.5,True),Drill((12,12),.7,True)))
    return PCBProject("synthetic-96-pads-per-face",
        (CopperLayer("top","top",top),CopperLayer("bottom","bottom",bottom)),
        (drills,),BoardOutline("outline",rectangle(0,0,40,28)))


def compare(project, *, trials=3, passes=3, diameter=.15, mirror="x"):
    fixture=RegistrationSettings((10.,)*4,mirror,3.,1.)
    tools=(ToolSpec(diameter,passes,.2,"fixed"),)
    settings=dict(top_tools=tools,bottom_tools=tools,top_target_mm=diameter,
                  bottom_target_mm=diameter,cutout_diameter_mm=1.)
    samples={"serial":[],"parallel":[]}
    reference=None
    for i in range(trials):
        for concurrent in ((False,True) if i%2==0 else (True,False)):
            tick=perf_counter()
            job=plan_double_side_job(project,fixture,parallel=concurrent,**settings)
            samples["parallel" if concurrent else "serial"].append(perf_counter()-tick)
            if reference is None:
                reference=job
            if job!=reference:
                raise AssertionError("Full double CAM job differs from reference")
    a,b=median(samples["serial"]),median(samples["parallel"])
    return dict(project=project.name,manufacturing_ready=False,settings=dict(
                passes=passes,diameter_mm=diameter,mirror=mirror,trials=trials),
                samples_s=samples,serial_median_s=a,parallel_median_s=b,speedup=a/b,
                exact_job_equal=True,isolation_complete=reference.isolation_complete,
                phases=[dict(name=p.name,stages=len(p.stages),
                             features=sum(s.feature_count for s in p.stages)) for p in reference.phases],
                diagnostics=[dict(face=face,**asdict(d)) for face,d in reference.diagnostics])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip",type=Path,help="Optional real PCB archive; never uploaded")
    parser.add_argument("--repair-outline",action="store_true")
    parser.add_argument("--trials",type=int,default=3)
    parser.add_argument("--passes",type=int,default=3)
    parser.add_argument("--diameter",type=float,default=.15)
    parser.add_argument("--mirror",choices=("x","y"),default="x")
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    if not 1<=args.trials<=20:
        parser.error("Choose 1–20 trials")
    if args.zip:
        from pcb_studio.infrastructure.cam.project_file import capture_archive_sources,import_sources
        sources=capture_archive_sources(args.zip,repair_outline=args.repair_outline)
        project=import_sources(args.zip.stem,sources)
    else:
        project=synthetic()
    report=compare(project,trials=args.trials,passes=args.passes,diameter=args.diameter,mirror=args.mirror)
    data=json.dumps(report,indent=2,allow_nan=False)
    print(data)
    if args.output:
        args.output.write_text(data+"\n",encoding="utf-8")


if __name__=="__main__":
    main()
