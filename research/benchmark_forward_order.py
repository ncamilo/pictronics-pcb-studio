"""Offline rapid-distance study; no change to selected paths or NC generation."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
from random import Random
from time import perf_counter
from statistics import median
from math import dist, fsum
from itertools import groupby
from pcb_studio.infrastructure.cam.forward_order import plan_forward_order, MAX_GROUP_PATHS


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
    closed=compare_methods(paths,groups)
    # Direction-preserving methods are compared separately from the unrestricted reference.
    mixed=[p if group%2==0 else p[:-1] for p,group in zip(paths,groups)]
    return dict(closed=closed,mixed=compare_methods(mixed,groups))


def unrestricted_flatcam(paths,groups,*,start=(0.,0.)):
    """Reference only: original vendor order_paths, allowing open-path reversal.

    Preserve pass boundaries and fixed seams of closed rings; no downstream
    anchor during vendor optimization. Measure actual directed rapid links
    across passes. Never apply this sequence to CAM or generate machine output.
    """
    from shapely.geometry import LineString
    from pcb_studio.vendor.flatcam.path_order import order_paths
    paths,groups=tuple(paths),tuple(groups)
    if len(paths)!=len(groups):
        raise ValueError("One pass index per path required")
    current=start
    route=[]
    links=[]
    skipped=0
    for _,members in groupby(range(len(paths)),key=lambda i:groups[i]):
        indices=tuple(members)
        if len(indices)>MAX_GROUP_PATHS:
            skipped+=1
            visits=[(i,False) for i in indices]
        else:
            lines=[LineString(paths[i]) for i in indices]
            lookup={id(line):i for i,line in zip(indices,lines)}
            visits=[]
            for entry,line in order_paths(lines,start=current):
                i=lookup[id(line)]
                a,b=paths[i][0],paths[i][-1]
                entry=tuple(entry)
                if entry not in (a,b):
                    raise AssertionError("Unexpected vendor path entry")
                visits.append((i,a!=b and entry==b))
            if sorted(i for i,_ in visits)!=list(indices):
                raise AssertionError("Vendor lost or repeated a path")
        for i,reverse in visits:
            a,b=paths[i][0],paths[i][-1]
            entry,exit_point=(b,a) if reverse else (a,b)
            links.append(dist(current,entry))
            route.append((i,reverse))
            current=exit_point
    return tuple(route),fsum(links),skipped


def compare_methods(paths,groups,*,trials=3):
    methods=("greedy","flatcam","hybrid","projected","adaptive")
    times={m:[] for m in methods}
    results={}
    for trial in range(trials):
        for method in (methods if trial%2==0 else tuple(reversed(methods))):
            tick=perf_counter()
            result=plan_forward_order(paths,groups,method=method)
            times[method].append(perf_counter()-tick)
            assert sorted(result.indices)==list(range(len(paths)))
            assert tuple(groups[i] for i in result.indices)==tuple(groups)
            assert result.candidate_rapid_mm<=result.original_rapid_mm
            assert method not in results or result==results[method]
            results[method]=result
    for method in ("hybrid","projected","adaptive"):
        assert results[method].candidate_rapid_mm<=min(results[m].candidate_rapid_mm for m in ("greedy","flatcam"))
    assert results["adaptive"].candidate_rapid_mm<=results["projected"].candidate_rapid_mm
    # A separate reference, not a candidate in the constrained optimizer.
    reference=None
    samples=[]
    for _ in range(trials):
        tick=perf_counter()
        result=unrestricted_flatcam(paths,groups)
        samples.append(perf_counter()-tick)
        assert reference is None or result==reference
        reference=result
    route,rapid,skipped=reference
    assert sorted(i for i,_ in route)==list(range(len(paths)))
    assert tuple(groups[i] for i,_ in route)==tuple(groups)
    original=results["greedy"].original_rapid_mm
    closed=sum(p[0]==p[-1] for p in paths)
    return dict(paths=len(paths),closed_paths=closed,open_paths=len(paths)-closed,
        comparison_note="The flatcam method optimizes only entirely closed groups. The projected method also proposes mixed-group permutations using vendor endpoints but discards all reversal bits. Adaptive refines mixed groups with one directed relocation sweep and retains projected if better. All five methods preserve original path direction and pass order.",
        methods={m:summarize(results[m],median(times[m]),len(paths)) for m in methods},
        flatcam_unrestricted_reference=dict(candidate_rapid_mm=rapid,
            reduction_percent=100*(1-rapid/original) if original else 0.,
            reversed_open_paths=sum(reverse for _,reverse in route),
            ordering_seconds=median(samples),skipped_large_groups=skipped,
            manufacturing_ready=False,
            note="Original order_paths per pass; reversal allowed, no fixed downstream anchor. Diagnostic only, different constraints; not a candidate for directed CAM."))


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
    return dict(archive=path.name,side=side,manufacturing_ready=False,
        residual_mm2=preview.residual_mm2,
        stages=[compare_methods(tuple(r.coordinates for r in stage.rings),
                               tuple(r.pass_index for r in stage.rings))
                for stage in preview.stages])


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
