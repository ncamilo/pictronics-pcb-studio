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


if __name__=="__main__":
    main()
