"""Offline experiment: compute residual gain from one difference overlay.

Never used by production planner, cache or NC. An independent full reference
plan is required; gain arithmetic cannot itself prove area partition validity.
"""
import argparse
from dataclasses import replace, asdict
from math import fsum, isfinite, isclose
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch
import json
import sys

from shapely import prepare
from shapely.geometry import box
from shapely.ops import unary_union
from pcb_studio.infrastructure.cam import multi_tool_preview as planner


class DifferenceResidual(planner._Residual):
    """Experimental residual transaction, with original overlay as fallback."""
    def __init__(self,target,*,min_gain_mm2=1e-5):
        super().__init__(target)
        self.min_gain_mm2=min_gain_mm2
        self.stats=dict(differences=0,reference_fallbacks=0,
                        near_threshold_fallbacks=0,disjoint_skips=0)

    def measure(self,swept):
        indices=sorted(map(int,self.tree.query(swept))) if self.tree is not None else [0]
        pending=[]
        if indices:
            prepare(swept)
        for i in indices:
            before=self.parts[i]
            if before.is_empty or swept.disjoint(before):
                self.stats["disjoint_skips"]+=1
                continue
            after=before.difference(swept)
            self.stats["differences"]+=1
            old_area,new_area=before.area,after.area
            gain=old_area-new_area
            # Numerical cancellation is especially important near zero.
            # Retain the independently computed intersection in ambiguous
            # cases and for any invalid difference, rather than clamping.
            if (not after.is_valid or not all(isfinite(x) for x in (old_area,new_area,gain))
                    or gain<=max(1e-10,abs(old_area)*1e-9)):
                gain=before.intersection(swept).area
                self.stats["reference_fallbacks"]+=1
            pending.append((i,gain,after))
        total=fsum(gain for _,gain,_ in pending)
        # Compare the complete path gain near the selection threshold,
        # not each component in isolation.
        margin=fsum(max(1e-10,abs(self.parts[i].area)*1e-9) for i,_,_ in pending)
        if pending and abs(total-self.min_gain_mm2)<=margin:
            self.stats["near_threshold_fallbacks"]+=1
            pending=[(i,self.parts[i].intersection(swept).area,after) for i,_,after in pending]
            total=fsum(gain for _,gain,_ in pending)
        return total,pending

    def subtract(self,swept,gains):
        # Commit the exact same GEOS difference computed in measure.
        # This arithmetic check is not independent for inferred gains;
        # full reference comparison is mandatory for the experiment.
        for i,gain,after in gains:
            before=self.parts[i]
            if (not after.is_valid or not isfinite(after.area) or not isfinite(gain)
                    or gain<0 or not isclose(after.area+gain,before.area,
                                             rel_tol=1e-9,abs_tol=1e-10)):
                raise ValueError("Invalid experimental residual partition")
            self.parts[i]=after


def compare_plans(reference,candidate):
    """Require byte-identical residual WKB and identical non-gain fields.

    Small floating-point gain differences are reported, not hidden. Reject
    any changed selection, probe attribution, coordinates, pass or stage.
    """
    if len(reference.stages)!=len(candidate.stages):
        raise AssertionError("Stage count differs")
    max_error=0.
    total_error=[]
    normalized=[]
    for a,b in zip(reference.stages,candidate.stages):
        if len(a.rings)!=len(b.rings):
            raise AssertionError("Selected ring count differs")
        rings=[]
        for x,y in zip(a.rings,b.rings):
            error=abs(x.new_area_mm2-y.new_area_mm2)
            if not isclose(x.new_area_mm2,y.new_area_mm2,rel_tol=1e-9,abs_tol=1e-9):
                raise AssertionError("Per-path gain differs beyond research tolerance")
            max_error=max(max_error,error)
            total_error.append(error)
            rings.append(replace(y,new_area_mm2=x.new_area_mm2))
        normalized.append(replace(b,rings=tuple(rings)))
    if reference!=replace(candidate,stages=tuple(normalized)):
        raise AssertionError("Geometry, selected paths or diagnostics differ")
    return dict(exact_plan_equal=reference==candidate,
                exact_geometry_and_selection_equal=True,
                maximum_gain_error_mm2=max_error,
                sum_absolute_gain_errors_mm2=fsum(total_error))


def benchmark(copper,board,tools,*,target_width_mm,trials=3,**settings):
    if type(trials) is not int or not 1<=trials<=9:
        raise ValueError("Expected 1-9 trials")
    tools=tuple(tools)
    times={"reference":[],"difference":[]}
    reports=[]
    counters=[]
    for trial in range(trials):
        results={}
        for method in (("reference","difference") if trial%2==0 else ("difference","reference")):
            instances=[]
            def factory(target):
                item=DifferenceResidual(target,min_gain_mm2=settings.get("min_gain_mm2",1e-5))
                instances.append(item)
                return item
            tick=perf_counter()
            if method=="difference":
                # Sequential research process only; no GUI or worker threads.
                with patch.object(planner,"_Residual",factory):
                    result=planner.plan_multi_tool_preview(copper,board,tools,
                        target_width_mm=target_width_mm,**settings)
                counters.append(instances[0].stats)
            else:
                result=planner.plan_multi_tool_preview(copper,board,tools,
                    target_width_mm=target_width_mm,**settings)
            times[method].append(perf_counter()-tick)
            results[method]=result
        reports.append(compare_plans(results["reference"],results["difference"]))
    ref,exp=median(times["reference"]),median(times["difference"])
    reference=results["reference"]
    return dict(manufacturing_ready=False,experimental_only=True,trials=trials,
                reference_seconds=ref,difference_seconds=exp,speedup=ref/exp,
                all_exact_plans_equal=all(r["exact_plan_equal"] for r in reports),
                exact_geometry_and_selection_equal=True,
                maximum_gain_error_mm2=max(r["maximum_gain_error_mm2"] for r in reports),
                sum_absolute_gain_errors_mm2=max(r["sum_absolute_gain_errors_mm2"] for r in reports),
                counters=counters[-1],target_mm2=reference.target_mm2,
                residual_mm2=reference.residual_mm2,
                stages=[dict(settings=asdict(s.tool),paths=len(s.rings),
                    vertices=sum(len(r.coordinates) for r in s.rings),
                    rejection=s.rejection,pass_reports=[asdict(p) for p in s.pass_reports])
                    for s in reference.stages],
                limitation="Inferred gains lack independent partition check; exact full reference comparison mandatory. Not a production optimization.")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project",type=Path)
    parser.add_argument("--side",choices=("top","bottom"),default="bottom")
    parser.add_argument("--mode",choices=("legacy","fixed","adaptive"),default="fixed")
    parser.add_argument("--passes",type=int,default=5)
    parser.add_argument("--diameter",type=float,default=.15)
    parser.add_argument("--target",type=float,default=.15)
    parser.add_argument("--overlap",type=float,default=.2)
    parser.add_argument("--trials",type=int,default=3)
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    if not 1<=args.trials<=9:
        parser.error("Expected 1-9 trials")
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
    print("Comparing independent reference and difference-only plans",file=sys.stderr,flush=True)
    report=benchmark(copper,board,(planner.ToolSpec(args.diameter,args.passes,args.overlap,args.mode),),
                     target_width_mm=args.target,trials=args.trials,allow_edge_overlap=args.mode!="legacy")
    report.update(project=args.project.name if args.project else None,side=args.side)
    payload=json.dumps(report,indent=2,allow_nan=False)
    print(payload)
    if args.output:
        with args.output.open("x",encoding="utf-8") as stream:
            stream.write(payload+"\n")


if __name__=="__main__":
    main()
