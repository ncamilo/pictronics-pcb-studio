"""Compare indexed and global residual overlay on a synthetic 12-board panel."""
from time import perf_counter
from unittest.mock import patch

from shapely.geometry import box
from shapely.ops import unary_union
from shapely import from_wkb
from pcb_studio.infrastructure.cam import multi_tool_preview as planner


def main():
    board=unary_union([box(30*x,30*y,30*x+28,30*y+28)
                       for x in range(6) for y in range(2)])
    copper=unary_union([box(30*x+2+5*i,30*y+2+5*j,30*x+4+5*i,30*y+4+5*j)
                        for x in range(6) for y in range(2)
                        for i in range(3) for j in range(3)])
    tools=[planner.ToolSpec(0.15)]
    original=planner._Residual
    def run():
        start=perf_counter()
        result=planner.plan_multi_tool_preview(copper,board,tools,target_width_mm=0.15)
        return result,perf_counter()-start
    with patch.object(planner,"_Residual",lambda target:original(target,indexed=False)):
        slow,t1=run()
    fast,t2=run()
    assert [(r.pass_index,r.coordinates) for s in fast.stages for r in s.rings]==[
            (r.pass_index,r.coordinates) for s in slow.stages for r in s.rings]
    delta=from_wkb(fast.residual_wkb_hex).symmetric_difference(from_wkb(slow.residual_wkb_hex)).area
    assert delta<1e-8
    print(f"Residual benchmark: 12 boards; {sum(len(s.rings) for s in fast.stages)} rings; "
          f"global={t1:.3f}s; indexed={t2:.3f}s; speedup={t1/t2:.2f}x; residual delta={delta:.9g} mm2")


def compare_disjoint():
    """Compare the same indexed planner with/without the exact shortcut."""
    from statistics import median
    board=box(0,0,40,28)
    copper=unary_union([box(2+3*x,2+3*y,3+3*x,3+3*y)
                        for x in range(12) for y in range(8)])
    tools=[planner.ToolSpec(.15,5,.2,"fixed")]
    original=planner._Residual
    timings={False:[],True:[]}
    results={}
    for _ in range(3):
        for shortcut in (False,True):
            with patch.object(planner,"_Residual",lambda target:original(
                    target,skip_disjoint=shortcut)):
                start=perf_counter()
                result=planner.plan_multi_tool_preview(copper,board,tools,target_width_mm=.15)
                timings[shortcut].append(perf_counter()-start)
                results[shortcut]=result
    slow,fast=results[False],results[True]
    assert [(r.pass_index,r.coordinates) for s in fast.stages for r in s.rings]==[
            (r.pass_index,r.coordinates) for s in slow.stages for r in s.rings]
    assert [s.pass_reports for s in fast.stages]==[s.pass_reports for s in slow.stages]
    delta=from_wkb(fast.residual_wkb_hex).symmetric_difference(from_wkb(slow.residual_wkb_hex)).area
    assert delta<1e-8
    a,b=median(timings[False]),median(timings[True])
    print(f"Disjoint shortcut (full planner): reference={a:.3f}s; optimized={b:.3f}s; "
          f"speedup={a/b:.2f}x; residual delta={delta:.9g} mm2")


def compare_buffers():
    """Measure exact buffer reuse, separately from residual optimization."""
    from statistics import median
    board=box(0,0,40,28)
    copper=unary_union([box(2+3*x,2+3*y,3+3*x,3+3*y)
                        for x in range(12) for y in range(8)])
    cls=planner._PlanBuffers
    for stages in (1,2):
        tools=[planner.ToolSpec(.15,5,.2,"fixed")]*stages
        timings={False:[],True:[]}
        results={}
        stats={}
        for trial in range(3):
            for enabled in ((False,True) if trial%2==0 else (True,False)):
                instances=[]
                def factory(copper,board):
                    memo=cls(copper,board,max_entries=8 if enabled else 0)
                    instances.append(memo)
                    return memo
                with patch.object(planner,"_PlanBuffers",factory):
                    start=perf_counter()
                    results[enabled]=planner.plan_multi_tool_preview(
                        copper,board,tools,target_width_mm=.15)
                    timings[enabled].append(perf_counter()-start)
                stats[enabled]=(instances[0].hits,instances[0].misses,
                                instances[0].coordinates)
            assert results[True]==results[False]
        a,b=median(timings[False]),median(timings[True])
        hits,misses,coords=stats[True]
        print(f"Exact buffers (full planner, {stages} tool stages): reference={a:.3f}s; "
              f"optimized={b:.3f}s; speedup={a/b:.2f}x; "
              f"hits={hits}; misses={misses}; retained coordinates={coords}; exact plan equal")


if __name__=="__main__":
    main()
    compare_disjoint()
    compare_buffers()
