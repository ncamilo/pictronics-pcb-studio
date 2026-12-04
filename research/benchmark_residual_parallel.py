"""Research-only exact residual kernel benchmark for a single fixed tool stage.

The production fixed plan supplies validated paths and an independent reference.
Both intersection and difference are retained. Parallel work is limited to
disjoint sets of original residual component indices; each component receives
sweeps in the original order. No NC, cache or production planner changes.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from itertools import islice
import json
from math import fsum,isclose,isfinite
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

from shapely import prepare
from shapely.geometry import LineString,box
from shapely.ops import unary_union
from pcb_studio.infrastructure.cam import multi_tool_preview as planner


MAX_BATCH_PATHS=32
MAX_BATCH_INPUT_VERTICES=100_000


def batches(paths,size):
    """Bound pending input complexity; a single long path is always allowed."""
    batch=[]
    count=0
    for path in paths:
        if batch and (len(batch)>=size or count+len(path)>MAX_BATCH_INPUT_VERTICES):
            yield tuple(batch)
            batch=[]
            count=0
        batch.append(path)
        count+=len(path)
    if batch:
        yield tuple(batch)


def independent_clusters(index_sets):
    """Connected components of the conservative sweep/component graph."""
    parent=list(range(len(index_sets)))
    def root(i):
        while parent[i]!=i:
            parent[i]=parent[parent[i]]
            i=parent[i]
        return i
    owners={}
    for i,indices in enumerate(index_sets):
        for index in indices:
            if index in owners:
                a,b=root(i),root(owners[index])
                if a!=b:
                    parent[max(a,b)]=min(a,b)
            else:
                owners[index]=i
    groups={}
    for i in range(len(index_sets)):
        groups.setdefault(root(i),[]).append(i)
    return tuple(tuple(group) for group in groups.values())


def _cluster(parts,sweeps,index_sets,group):
    """Private component states; no writes to the parent residual or index."""
    local={index:parts[index] for j in group for index in index_sets[j]}
    gains=[]
    for j in group:
        swept=sweeps[j]
        indices=index_sets[j]
        if indices:
            prepare(swept)
        affected=[]
        for i in indices:
            before=local[i]
            if before.is_empty or swept.disjoint(before):
                continue
            gain=before.intersection(swept).area
            affected.append((i,gain))
        gains.append((j,fsum(gain for _,gain in affected)))
        for i,gain in affected:
            before=local[i]
            after=before.difference(swept)
            if (not after.is_valid or not isfinite(after.area) or not isfinite(gain)
                    or not isclose(after.area+gain,before.area,rel_tol=1e-9,abs_tol=1e-10)):
                raise ValueError("Invalid residual area partition")
            local[i]=after
    return gains,local


def run_kernel(target,paths,radius,*,workers=1,batch_size=32):
    """Reference workers=1; parallel candidate workers>=2.

    Wall timing includes building nominal sweeps, index queries, scheduling,
    exact overlays, result merge and residual assembly, but not contours.
    """
    if type(workers) is not int or not 1<=workers<=8:
        raise ValueError("Expected 1-8 workers")
    if type(batch_size) is not int or not 1<=batch_size<=MAX_BATCH_PATHS:
        raise ValueError("Expected 1-32 paths per batch")
    residual=planner._Residual(target)
    gains=[]
    counters=dict(batches=0,clusters=0,max_independent_clusters=0,
                  parallel_batches=0,max_batch_paths=0,components=len(residual.parts))
    if workers==1:
        for path in paths:
            swept=LineString(path).buffer(radius,quad_segs=64)
            gain,affected=residual.measure(swept)
            residual.subtract(swept,affected)
            gains.append(gain)
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            for batch in batches(paths,batch_size):
                sweeps=tuple(LineString(path).buffer(radius,quad_segs=64) for path in batch)
                sets=tuple(tuple(sorted(map(int,residual.tree.query(swept)))) if residual.tree is not None
                           else (0,) for swept in sweeps)
                groups=independent_clusters(sets)
                counters["batches"]+=1
                counters["clusters"]+=len(groups)
                counters["max_independent_clusters"]=max(counters["max_independent_clusters"],len(groups))
                counters["max_batch_paths"]=max(counters["max_batch_paths"],len(batch))
                # No simultaneous GEOS calls on shared component geometry.
                # A sweep and every candidate component it touches belong to
                # one cluster only; all tree queries happen on caller thread.
                if len(groups)>1:
                    counters["parallel_batches"]+=1
                    futures=[executor.submit(_cluster,residual.parts,sweeps,sets,group)
                             for group in groups]
                    completed=[f.result() for f in futures]
                else:
                    completed=[_cluster(residual.parts,sweeps,sets,groups[0])]
                # Do not publish partial states until every cluster succeeds.
                ordered=[None]*len(batch)
                for measured,updated in completed:
                    for j,gain in measured:
                        ordered[j]=gain
                    for index,part in updated.items():
                        residual.parts[index]=part
                if any(gain is None for gain in ordered):
                    raise AssertionError("Missing residual gain")
                gains.extend(ordered)
    area=residual.area
    geometry=residual.geometry()
    if geometry.area>target.area and not isclose(geometry.area,target.area,rel_tol=1e-9,abs_tol=0):
        raise ValueError("Residual exceeds target")
    if geometry.area>target.area:
        geometry=target
    return (tuple(gains),area,geometry.area,geometry.wkb_hex),counters


def benchmark(copper,board,tool,*,target_width_mm=.15,clearance_mm=.002,trials=3,
              workers=(2,4),batch_size=32,progress=None):
    if tool.mode!="fixed":
        raise ValueError("Only fixed selection is eligible for independent batches")
    if type(trials) is not int or not 1<=trials<=9:
        raise ValueError("Expected 1-9 trials")
    workers=tuple(workers)
    if not workers or len(set(workers))!=len(workers) or any(type(n) is not int or not 2<=n<=8 for n in workers):
        raise ValueError("Expected distinct parallel worker counts from 2 to 8")
    if progress:
        progress("Generating complete independent fixed-mode reference")
    tick=perf_counter()
    plan=planner.plan_multi_tool_preview(copper,board,(tool,),target_width_mm=target_width_mm,
                                        clearance_mm=clearance_mm,allow_edge_overlap=True)
    full_reference_seconds=perf_counter()-tick
    stage=plan.stages[0]
    if stage.rejection or len(stage.pass_reports)!=tool.passes or not stage.rings:
        raise ValueError("Complete nonempty fixed plan required")
    target=copper.buffer(target_width_mm,quad_segs=64).difference(
        copper.buffer(clearance_mm,quad_segs=64)).intersection(board)
    if target.area!=plan.target_mm2:
        raise AssertionError("Reference target differs")
    paths=tuple(r.coordinates for r in stage.rings)
    expected=(tuple(r.new_area_mm2 for r in stage.rings),stage.residual_mm2,
              plan.residual_mm2,plan.residual_wkb_hex)
    timings={n:[] for n in (1,*workers)}
    counters={}
    for trial in range(trials):
        modes=(1,*workers)
        for n in modes if trial%2==0 else tuple(reversed(modes)):
            if progress:
                progress(f"Trial {trial+1}/{trials}, {n} worker(s)")
            tick=perf_counter()
            result,stats=run_kernel(target,paths,tool.diameter_mm/2,workers=n,batch_size=batch_size)
            seconds=perf_counter()-tick
            if result!=expected:
                raise AssertionError("Residual WKB, exact area or per-path gain differs")
            timings[n].append(seconds)
            counters[n]=stats
    baseline=median(timings[1])
    return dict(experimental_only=True,manufacturing_ready=False,
                exact_residual_and_gains_equal=True,settings=asdict(tool),
                target_width_mm=target_width_mm,clearance_mm=clearance_mm,
                paths=len(paths),vertices=sum(map(len,paths)),target_mm2=plan.target_mm2,
                residual_mm2=plan.residual_mm2,pass_reports=[asdict(p) for p in stage.pass_reports],
                full_reference_seconds=full_reference_seconds,trials=trials,batch_size=batch_size,
                max_batch_input_vertices=MAX_BATCH_INPUT_VERTICES,
                methods={str(n):dict(kernel_seconds=median(timings[n]),speedup=baseline/median(timings[n]),
                                     **counters[n]) for n in timings},
                note="Kernel-only timings include nominal sweep buffers, exact independent intersection/difference, scheduling and final assembly. Full reference time is a single context measurement, not an end-to-end speedup. Fixed, single tool, no probes; no production integration.")



def benchmark_full(copper,board,tool,*,target_width_mm=.15,clearance_mm=.002,
                   trials=3,workers=(2,4),progress=None):
    """Compare the complete opt-in fixed planner, not only the residual kernel."""
    workers=tuple(workers)
    if tool.mode!="fixed" or type(trials) is not int or not 1<=trials<=9:
        raise ValueError("Expected fixed tool and 1-9 trials")
    if not workers or len(set(workers))!=len(workers) or any(type(n) is not int or not 2<=n<=8 for n in workers):
        raise ValueError("Expected distinct parallel worker counts from 2 to 8")
    timings={n:[] for n in (1,*workers)}
    reference=None
    for trial in range(trials):
        modes=(1,*workers)
        results={}
        for n in modes if trial%2==0 else tuple(reversed(modes)):
            if progress:
                progress(f"Full isolation trial {trial+1}/{trials}, {n} worker(s)")
            tick=perf_counter()
            result=planner.plan_multi_tool_preview(
                copper,board,(tool,),target_width_mm=target_width_mm,
                clearance_mm=clearance_mm,allow_edge_overlap=True,residual_workers=n)
            timings[n].append(perf_counter()-tick)
            stage=result.stages[0]
            if stage.rejection or len(stage.pass_reports)!=tool.passes or not stage.rings:
                raise ValueError("Complete nonempty fixed plan required")
            results[n]=result
        if reference is None:
            reference=results[1]
        if any(value!=reference for value in results.values()):
            raise AssertionError("Complete MultiToolPreview differs from sequential reference")
    baseline=median(timings[1])
    stage=reference.stages[0]
    return dict(experimental_only=True,manufacturing_ready=False,
                benchmark_scope="full_isolation_planner",exact_plan_equal=True,
                settings=asdict(tool),target_width_mm=target_width_mm,
                clearance_mm=clearance_mm,paths=len(stage.rings),
                vertices=sum(len(r.coordinates) for r in stage.rings),
                target_mm2=reference.target_mm2,residual_mm2=reference.residual_mm2,
                pass_reports=[asdict(p) for p in stage.pass_reports],
                trials=trials,batch_size=MAX_BATCH_PATHS,
                methods={str(n):dict(planner_seconds=median(samples),
                                     speedup=baseline/median(samples),
                                     samples_seconds=samples)
                         for n,samples in timings.items()},
                note="Complete isolation planning including contour generation, swept-tool checks and residual calculation; excludes import, drill, cutout, GUI, NC and machine execution. Exact dataclass equality required; fixed, one tool, no probes.")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project",type=Path)
    parser.add_argument("--side",choices=("top","bottom"),default="bottom")
    parser.add_argument("--passes",type=int,default=5)
    parser.add_argument("--diameter",type=float,default=.15)
    parser.add_argument("--target",type=float,default=.15)
    parser.add_argument("--overlap",type=float,default=.2)
    parser.add_argument("--workers",type=int,nargs="+",default=[2,4])
    parser.add_argument("--batch-size",type=int,default=32)
    parser.add_argument("--full-planner",action="store_true",help="Benchmark complete opt-in fixed isolation planner")
    parser.add_argument("--trials",type=int,default=3)
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    if args.full_planner and args.batch_size!=MAX_BATCH_PATHS:
        parser.error("Full planner uses its fixed bounded batch size")
    if args.output and args.output.exists():
        parser.error("Choose a new output file")
    if args.project:
        from benchmark_project import read_project
        from pcb_studio.infrastructure.cam.project_file import import_sources
        from pcb_studio.infrastructure.cam.geometry_comparison import geometry_from_copper,geometry_from_outline
        record=read_project(args.project)
        project=import_sources(record["name"],record["sources"])
        layers=[c for c in project.copper if c.side==args.side]
        if len(layers)!=1 or project.outline is None:
            parser.error("Selected copper and closed outline required")
        copper,board=geometry_from_copper(layers[0]),geometry_from_outline(project.outline)
    else:
        board=box(0,0,40,28)
        copper=unary_union([box(2+3*x,2+3*y,3+3*x,3+3*y)
                            for x in range(12) for y in range(8)])
    tool=planner.ToolSpec(args.diameter,args.passes,args.overlap,"fixed")
    common=dict(target_width_mm=args.target,trials=args.trials,workers=args.workers,
                progress=lambda msg:print(msg,file=sys.stderr,flush=True))
    report=(benchmark_full(copper,board,tool,**common) if args.full_planner else
            benchmark(copper,board,tool,batch_size=args.batch_size,**common))
    report.update(project=args.project.name if args.project else None,side=args.side)
    payload=json.dumps(report,indent=2,allow_nan=False)
    print(payload)
    if args.output:
        with args.output.open("x",encoding="utf-8") as stream:
            stream.write(payload+"\n")


if __name__=="__main__":
    main()
