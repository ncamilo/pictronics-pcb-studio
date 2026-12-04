"""Offline rapid-distance study; no change to selected paths or NC generation."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
from random import Random
from time import perf_counter
from pcb_studio.infrastructure.cam.forward_order import plan_forward_order, analyze_isolation_order


def synthetic(count=192,passes=3):
    rng=Random(20261204)
    paths=[]
    groups=[]
    for p in range(passes):
        points=[(3.*(i%16),3.*(i//16)) for i in range(count)]
        rng.shuffle(points)
        for x,y in points:
            paths.append(((x,y),(x+1,y),(x+1,y+1),(x,y+1),(x,y)))
            groups.append(p)
    tick=perf_counter()
    result=plan_forward_order(paths,groups)
    return summarize(result,perf_counter()-tick,len(paths))


def summarize(result,seconds,count):
    data=asdict(result)
    data.pop("indices")
    data.update(paths=count,ordering_seconds=seconds,manufacturing_ready=False)
    data["reduction_percent"]=(100*(1-result.candidate_rapid_mm/result.original_rapid_mm)
                               if result.original_rapid_mm else 0.)
    return data


def real_board(path,side,diameter,passes,target,repair):
    from pcb_studio.infrastructure.cam.project_file import capture_archive_sources,import_sources
    from pcb_studio.infrastructure.cam.geometry_comparison import geometry_from_copper,geometry_from_outline
    from pcb_studio.infrastructure.cam.multi_tool_preview import ToolSpec,plan_multi_tool_preview
    project=import_sources(path.stem,capture_archive_sources(path,repair_outline=repair))
    layers=[c for c in project.copper if c.side==side]
    if len(layers)!=1 or project.outline is None:
        raise ValueError("Exactly one selected copper layer and closed outline required")
    preview=plan_multi_tool_preview(geometry_from_copper(layers[0]),geometry_from_outline(project.outline),
        (ToolSpec(diameter,passes,.2,"fixed"),),target_width_mm=target,allow_edge_overlap=True)
    tick=perf_counter()
    reports=analyze_isolation_order(preview)
    elapsed=perf_counter()-tick
    return dict(archive=path.name,side=side,ordering_seconds=elapsed,manufacturing_ready=False,
        residual_mm2=preview.residual_mm2,
        stages=[summarize(r,elapsed,len(stage.rings)) for r,stage in zip(reports,preview.stages)])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip",type=Path)
    parser.add_argument("--side",choices=("top","bottom"),default="bottom")
    parser.add_argument("--diameter",type=float,default=.15)
    parser.add_argument("--passes",type=int,default=3)
    parser.add_argument("--target",type=float,default=.15)
    parser.add_argument("--repair-outline",action="store_true")
    args=parser.parse_args()
    if args.zip:
        report=real_board(args.zip,args.side,args.diameter,args.passes,args.target,args.repair_outline)
    else:
        report=synthetic()
    print(json.dumps(report,indent=2,allow_nan=False))


if __name__=="__main__":
    main()
