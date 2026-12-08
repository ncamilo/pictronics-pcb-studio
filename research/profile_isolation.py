"""Profile actual isolation costs, checking the exact unprofiled plan first.

Read a saved .pcbstudio.json or ZIP containing one saved project.
No changes to saved settings, project, geometry, NC output or machine.
"""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
from time import perf_counter

from pcb_studio.infrastructure.cam.geometry_comparison import geometry_from_copper, geometry_from_outline
from pcb_studio.infrastructure.cam.multi_tool_preview import ToolSpec, plan_multi_tool_preview


def profile_plan(copper,board,tool,*,target_width_mm,allow_edge_overlap=False,progress=None):
    settings=dict(target_width_mm=target_width_mm,allow_edge_overlap=allow_edge_overlap)
    # Two independent plans using identical coordinates and operation order.
    if progress:
        progress("Running uninstrumented reference")
    tick=perf_counter()
    reference=plan_multi_tool_preview(copper,board,(tool,),**settings)
    reference_seconds=perf_counter()-tick
    phases={}
    if progress:
        progress("Running instrumented isolation")
    tick=perf_counter()
    actual=plan_multi_tool_preview(copper,board,(tool,),profile=phases,**settings)
    elapsed=perf_counter()-tick
    if actual!=reference:
        raise AssertionError("Instrumented plan differs from the complete reference")
    # contours.total includes the validation.* rows. Do not sum them twice.
    top={k:v for k,v in phases.items() if not k.startswith("validation.")}
    children={k:v for k,v in phases.items() if k.startswith("validation.")}
    accounted=sum(v["seconds"] for v in top.values())
    def ordered(rows):
        return dict(sorted(rows.items(),key=lambda item:-item[1]["seconds"]))
    return dict(manufacturing_ready=False,exact_plan_equal=True,
                reference_seconds=reference_seconds,profiled_seconds=elapsed,
                phases=ordered(top),contour_breakdown=ordered(children),
                contour_breakdown_note="Included in contours.total; do not add twice.",
                unaccounted_seconds=max(0.,elapsed-accounted),
                target_mm2=actual.target_mm2,residual_mm2=actual.residual_mm2,
                uncovered_probe_indices=actual.uncovered_probe_indices,
                tools=[dict(settings=asdict(s.tool),paths=len(s.rings),
                    vertices=sum(len(r.coordinates) for r in s.rings),
                    open_paths=sum(r.coordinates[0]!=r.coordinates[-1] for r in s.rings),
                    rejection=s.rejection,pass_reports=[asdict(p) for p in s.pass_reports])
                    for s in actual.stages])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path)
    parser.add_argument("--side",choices=("top","bottom"),default="bottom")
    parser.add_argument("--mode",choices=("legacy","fixed","adaptive"),default="fixed")
    parser.add_argument("--passes",type=int,default=1)
    parser.add_argument("--diameter",type=float,default=.15)
    parser.add_argument("--target",type=float,default=.15)
    parser.add_argument("--overlap",type=float,default=.2)
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    if args.output and args.output.exists():
        parser.error("Output already exists; choose a new file")
    tool=ToolSpec(args.diameter,args.passes,args.overlap,args.mode)
    from benchmark_project import read_project
    from pcb_studio.infrastructure.cam.project_file import import_sources
    def progress(message):
        print(message,file=sys.stderr,flush=True)
    progress("Reading saved project and validating embedded sources")
    record=read_project(args.project)
    tick=perf_counter()
    project=import_sources(record["name"],record["sources"],progress=progress)
    import_seconds=perf_counter()-tick
    layers=[c for c in project.copper if c.side==args.side]
    if len(layers)!=1 or project.outline is None:
        parser.error("Exactly one selected copper layer and a closed outline required")
    tick=perf_counter()
    copper,board=geometry_from_copper(layers[0]),geometry_from_outline(project.outline)
    geometry_seconds=perf_counter()-tick
    report=profile_plan(copper,board,tool,target_width_mm=args.target,
                        allow_edge_overlap=args.mode!="legacy",progress=progress)
    report.update(project=args.project.name,side=args.side,
                  import_seconds=import_seconds,geometry_seconds=geometry_seconds,
                  settings=dict(mode=args.mode,passes=args.passes,diameter_mm=args.diameter,
                                target_width_mm=args.target,overlap=args.overlap),
                  timing_note="Explicit research settings; current import cache policy; one reference followed by one instrumented run, not an A/B speedup claim.")
    payload=json.dumps(report,indent=2,allow_nan=False)
    print(payload)
    if args.output:
        with args.output.open("x",encoding="utf-8") as stream:
            stream.write(payload+"\n")


if __name__=="__main__":
    main()
