"""Offline rapid-distance study; no change to selected paths or NC generation."""
import argparse
from dataclasses import asdict
import json
import sys
from pathlib import Path
from random import Random
from time import perf_counter
from statistics import median
from math import dist, fsum
from itertools import groupby
from pcb_studio.infrastructure.cam.forward_order import plan_forward_order, MAX_GROUP_PATHS


def synthetic(count=192,passes=3,*,trials=3):
    rng=Random(20261204)
    paths=[]
    groups=[]
    for p in range(passes):
        points=[(3.*(i%16),3.*(i//16)) for i in range(count)]
        rng.shuffle(points)
        for x,y in points:
            paths.append(((x,y),(x+1,y),(x+1,y+1),(x,y+1),(x,y)))
            groups.append(p)
    closed=compare_methods(paths,groups,trials=trials)
    # Direction-preserving methods are compared separately from the unrestricted reference.
    mixed=[p if group%2==0 else p[:-1] for p,group in zip(paths,groups)]
    return dict(closed=closed,mixed=compare_methods(mixed,groups,trials=trials))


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
    paths,groups=tuple(paths),tuple(groups)
    if type(trials) is not int or not 1<=trials<=15:
        raise ValueError("Expected 1 to 15 trials")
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
    medians={m:median(times[m]) for m in methods}
    best=min(r.candidate_rapid_mm for r in results.values())
    tied=[m for m in methods if results[m].candidate_rapid_mm==best]
    per_pass=[]
    for p,indices in groupby(range(len(paths)),key=lambda i:groups[i]):
        group=tuple(indices)
        per_pass.append(dict(pass_index=p,paths=len(group),
            vertices=sum(len(paths[i]) for i in group),
            open_paths=sum(paths[i][0]!=paths[i][-1] for i in group),
            exceeds_ordering_limit=len(group)>MAX_GROUP_PATHS))
    return dict(paths=len(paths),closed_paths=closed,open_paths=len(paths)-closed,
        vertices=sum(map(len,paths)),trials=trials,group_limit=MAX_GROUP_PATHS,
        per_pass=per_pass,shortest_directed_mm=best,shortest_directed_methods=tied,
        fastest_measured_among_shortest=min(tied,key=lambda m:medians[m]),
        comparison_note="The flatcam method optimizes only entirely closed groups. The projected method also proposes mixed-group permutations using vendor endpoints but discards all reversal bits. Adaptive refines mixed groups with one directed relocation sweep and retains projected if better. All five methods preserve original path direction and pass order.",
        methods={m:summarize(results[m],medians[m],len(paths)) for m in methods},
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


def _analyze_face(project,side,diameter,passes,target,*,trials,progress):
    from pcb_studio.infrastructure.cam.geometry_comparison import geometry_from_copper,geometry_from_outline
    from pcb_studio.infrastructure.cam.multi_tool_preview import ToolSpec,plan_multi_tool_preview
    layers=[c for c in project.copper if c.side==side]
    if len(layers)!=1 or project.outline is None:
        raise ValueError("Exactly one selected copper layer and closed outline required for "+side)
    if progress:
        progress("Building "+side+" geometry")
    tick=perf_counter()
    copper,board=geometry_from_copper(layers[0]),geometry_from_outline(project.outline)
    geometry_seconds=perf_counter()-tick
    if progress:
        progress("Planning "+side+" isolation")
    tick=perf_counter()
    preview=plan_multi_tool_preview(copper,board,(ToolSpec(diameter,passes,.2,"fixed"),),
        target_width_mm=target,allow_edge_overlap=True)
    isolation_seconds=perf_counter()-tick
    if progress:
        progress("Comparing "+side+" ordering methods")
    tick=perf_counter()
    stages=[compare_methods(tuple(r.coordinates for r in stage.rings),
                            tuple(r.pass_index for r in stage.rings),trials=trials)
            for stage in preview.stages]
    return dict(side=side,manufacturing_ready=False,residual_mm2=preview.residual_mm2,
        geometry_seconds=geometry_seconds,isolation_seconds=isolation_seconds,
        comparison_wall_seconds=perf_counter()-tick,stages=stages,
        isolation_pass_reports=[dict(tool_index=i,**asdict(p))
            for i,stage in enumerate(preview.stages) for p in stage.pass_reports],
        rejected_stages=[dict(tool_index=i,reason=stage.rejection)
            for i,stage in enumerate(preview.stages) if stage.rejection is not None])


def real_board(path,side,diameter,passes,target,repair,*,trials=3,progress=None,project_archive=False):
    """Single archive inspection/import, optionally both faces; no NC output."""
    from pcb_studio.infrastructure.cam.project_file import capture_archive_sources,import_sources
    if side not in ("top","bottom","both"):
        raise ValueError("Unknown copper side")
    if progress:
        progress("Inspecting archive and importing project")
    tick=perf_counter()
    if project_archive:
        if repair:
            raise ValueError("Saved projects retain their embedded outline repair approval")
        from benchmark_project import read_project
        record=read_project(path)
        name,sources=record["name"],record["sources"]
        repair=any(s["role"]=="outline" and s.get("repair_outline",False) for s in sources)
    else:
        name=path.stem
        sources=capture_archive_sources(path,repair_outline=repair)
    inventory_seconds=perf_counter()-tick
    tick=perf_counter()
    project=import_sources(name,sources)
    import_seconds=perf_counter()-tick
    metadata=dict(archive=path.name,manufacturing_ready=False,
        input_kind="saved_project" if project_archive else "gerber_zip",
        settings_note="Explicit benchmark settings, not saved machining settings.",
        inventory_seconds=inventory_seconds,import_seconds=import_seconds,
        import_note="Current import cache policy applies; not a guaranteed cold parse.",
        settings=dict(diameter_mm=diameter,passes=passes,target_width_mm=target,
                      overlap=.2,isolation_mode="fixed",repair_outline=repair),
        trials=trials)
    if side=="both":
        return dict(metadata,side="both",faces={
            face:_analyze_face(project,face,diameter,passes,target,trials=trials,progress=progress)
            for face in ("bottom","top")})
    return dict(metadata,**_analyze_face(project,side,diameter,passes,target,
                                        trials=trials,progress=progress))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    source=parser.add_mutually_exclusive_group()
    source.add_argument("--zip",type=Path,help="Gerber ZIP")
    source.add_argument("--project",type=Path,help="Saved .pcbstudio.json or ZIP containing one saved project")
    parser.add_argument("--side",choices=("top","bottom","both"),default="bottom")
    parser.add_argument("--diameter",type=float,default=.15)
    parser.add_argument("--passes",type=int,default=3)
    parser.add_argument("--target",type=float,default=.15)
    parser.add_argument("--repair-outline",action="store_true")
    parser.add_argument("--trials",type=int,default=3,help="Ordering trials per method, median reported (1-15)")
    parser.add_argument("--synthetic-count",type=int,default=192,help="Paths per synthetic pass (1-8192)")
    parser.add_argument("--output",type=Path,help="Write metrics-only JSON to a new file")
    args=parser.parse_args()
    if not 1<=args.trials<=15 or not 1<=args.synthetic_count<=8192 or not 1<=args.passes<=100:
        parser.error("Expected 1-15 trials, 1-8192 synthetic paths per pass and 1-100 passes")
    if args.project and args.repair_outline:
        parser.error("Saved projects retain their embedded outline repair approval")
    if not (args.zip or args.project) and args.synthetic_count*args.passes>100_000:
        parser.error("Synthetic study limited to 100000 paths")
    if args.zip or args.project:
        report=real_board(args.zip or args.project,args.side,args.diameter,args.passes,args.target,args.repair_outline,
                          trials=args.trials,progress=lambda msg:print(msg,file=sys.stderr,flush=True),
                          project_archive=args.project is not None)
    else:
        report=synthetic(args.synthetic_count,args.passes,trials=args.trials)
    payload=json.dumps(report,indent=2,allow_nan=False)
    print(payload)
    if args.output:
        with args.output.open("x",encoding="utf-8") as stream:
            stream.write(payload+"\n")


if __name__=="__main__":
    main()
