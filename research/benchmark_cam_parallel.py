"""Compare complete offline CAM with opt-in residual parallelism.

No CAM cache access, NC output, machine connection or saved-project mutation.
Import cache policy is unchanged; geometry planning is recomputed each trial.
"""
import argparse
import inspect
import json
import os
import platform
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

from pcb_studio.infrastructure.cam.geometry_job import plan_geometry_job
from pcb_studio.infrastructure.persistence.performance import system_info


def benchmark(project,settings,*,workers=(2,4),trials=3,progress=None):
    settings=dict(settings)
    workers=tuple(workers)
    if settings.get("isolation_mode")!="fixed":
        raise ValueError("Fixed isolation mode required")
    if not workers or len(set(workers))!=len(workers) or any(type(n) is not int or not 2<=n<=8 for n in workers):
        raise ValueError("Expected distinct worker counts from 2 to 8")
    if type(trials) is not int or not 1<=trials<=9:
        raise ValueError("Expected 1-9 trials")
    modes=(1,*workers)
    timings={n:[] for n in modes}
    reference=None
    trial_orders=[]
    for trial in range(trials):
        order=modes if trial%2==0 else tuple(reversed(modes))
        trial_orders.append(list(order))
        for n in order:
            if progress:
                progress(f"Offline CAM trial {trial+1}/{trials}, {n} worker(s)")
            tick=perf_counter()
            result=plan_geometry_job(project,**settings,residual_workers=n,progress=progress)
            timings[n].append(perf_counter()-tick)
            data,job=result
            if (not job.isolation.stages or any(s.rejection or not s.rings or
                    len(s.pass_reports)!=s.tool.passes for s in job.isolation.stages)):
                raise ValueError("Complete nonempty isolation required for comparison")
            if reference is None:
                reference=result
            elif result!=reference:
                raise AssertionError("Complete JobPreview or CAM exchange differs from reference")
    data,job=reference
    baseline=median(timings[1])
    return dict(experimental_only=True,manufacturing_ready=False,
                exact_job_equal=True,exact_cam_exchange_equal=True,
                scope="uncached_offline_geometry_job",trials=trials,
                system=dict(system_info(),python=platform.python_version(),
                            logical_cpu_count=os.cpu_count()),
                trial_orders=trial_orders,
                settings=data["settings"],side=data["side"],
                residual_mm2=job.isolation.residual_mm2,
                pass_reports=data["isolation_passes"],
                isolation_vertices=sum(len(r.coordinates) for s in job.isolation.stages for r in s.rings),
                operations=[dict(operation=s.operation,features=s.feature_count,
                                 cutting_xy_mm=s.cutting_xy_mm) for s in job.stages],
                diagnostics=[d.code for d in job.diagnostics],
                methods={str(n):dict(cam_seconds=median(samples),speedup=baseline/median(samples),
                                     samples_seconds=samples,min_seconds=min(samples),max_seconds=max(samples),
                                     reduction_percent=100*(1-median(samples)/baseline))
                         for n,samples in timings.items()},
                note="Full offline CAM including import-independent copper/board geometry, isolation, drilling, cutout and exchange data. Excludes import, cache, GUI, NC and physical execution. Worker count is research-only and is not persisted.")


def saved_research_settings(record, args):
    """Saved project CAM is already a planner recipe, not an exchange."""
    settings=dict(record["cam"])
    settings["tab_anchors"]=tuple(tuple(xy) for xy in settings["tab_anchors"])
    settings.update(isolation_mode="fixed",passes=args.passes,diameter=args.diameter,
                    target=args.target,overlap=args.overlap)
    if args.side:
        settings["side"]=args.side
    # Reject unexpected or missing recipe keys before starting costly import.
    if {"progress", "residual_workers", "project"} & settings.keys():
        raise ValueError("Unexpected saved CAM runtime setting")
    inspect.signature(plan_geometry_job).bind(None, **settings)
    return settings


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path)
    parser.add_argument("--workers",type=int,nargs="+",default=[2,4])
    parser.add_argument("--trials",type=int,default=3)
    parser.add_argument("--passes",type=int,default=5)
    parser.add_argument("--diameter",type=float,default=.15)
    parser.add_argument("--target",type=float,default=.15)
    parser.add_argument("--overlap",type=float,default=.2)
    parser.add_argument("--side",choices=("top","bottom"))
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    if args.output and args.output.exists():
        parser.error("Choose a new output file")
    from benchmark_project import read_project
    from pcb_studio.infrastructure.cam.project_file import import_sources
    def progress(msg):
        print(msg,file=sys.stderr,flush=True)
    record=read_project(args.project)
    settings=saved_research_settings(record,args)
    tick=perf_counter()
    project=import_sources(record["name"],record["sources"],progress=progress)
    import_seconds=perf_counter()-tick
    report=benchmark(project,settings,workers=args.workers,trials=args.trials,progress=progress)
    report.update(project=args.project.name,import_seconds=import_seconds,
                  import_cache_policy="current local policy; not included in CAM times",
                  settings_note="Explicit fixed isolation research parameters; saved cutter, stock margin and holding tabs retained.")
    payload=json.dumps(report,indent=2,allow_nan=False)
    print(payload)
    if args.output:
        with args.output.open("x",encoding="utf-8") as stream:
            stream.write(payload+"\n")


if __name__=="__main__":
    main()
