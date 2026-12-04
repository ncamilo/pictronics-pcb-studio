"""Independent geometric probes for the residual-aware whole-ring planner."""
import pytest
pytest.importorskip("shapely")
from shapely import from_wkb
from shapely.geometry import box, Point, LineString, LinearRing
from pcb_studio.infrastructure.cam.multi_tool_preview import (
    ToolSpec, plan_multi_tool_preview,
)

BOARD = box(0, 0, 20, 20)


def test_coarse_then_fine_reaches_gap():
    copper = box(3, 3, 7, 7).union(box(7.2, 3, 11, 7))
    plan = plan_multi_tool_preview(copper, BOARD, [ToolSpec(0.4), ToolSpec(0.15)],
                                  target_width_mm=0.4, critical_points=[(7.1, 5)])
    coarse, fine = plan.stages
    assert coarse.rings and fine.rings
    assert not coarse.rings[0].newly_covered_probes
    assert any(r.newly_covered_probes == (0,) for r in fine.rings)
    assert not plan.uncovered_probe_indices
    assert fine.residual_mm2 < coarse.residual_mm2
    assert not from_wkb(plan.residual_wkb_hex).covers(Point(7.1, 5))
    assert not plan.manufacturing_ready
    assert plan.covered_mm2 + plan.residual_mm2 == pytest.approx(plan.target_mm2)
    print(f"multi-tool gap: target={plan.target_mm2:.9f}; "
          f"coarse residual={coarse.residual_mm2:.9f}; "
          f"final residual={plan.residual_mm2:.9f}; coverage={plan.coverage_fraction:.9f}; "
          f"lengths={coarse.selected_length_mm:.9f},{fine.selected_length_mm:.9f}")


def test_duplicate_tool_skips_redundant_contours():
    copper = box(5, 5, 15, 10)
    plan = plan_multi_tool_preview(copper, BOARD, [ToolSpec(0.4), ToolSpec(0.4)],
                                  target_width_mm=0.4)
    first, second = plan.stages
    assert first.rings
    assert second.candidate_rings == first.candidate_rings
    assert second.candidate_length_mm > 0
    assert second.rings == ()
    assert second.selected_length_mm == 0
    assert second.residual_mm2 == first.residual_mm2


def test_small_cavity_rest_machining():
    copper = box(5, 5, 15, 15).difference(box(9.9, 9.9, 10.1, 10.1))
    plan = plan_multi_tool_preview(copper, BOARD, [ToolSpec(0.4), ToolSpec(0.15)],
                                  target_width_mm=0.4, critical_points=[(10, 10)])
    first, second = plan.stages
    assert second.candidate_rings == 2
    assert len(second.rings) == 1
    assert second.rings[0].newly_covered_probes == (0,)
    assert LinearRing(second.rings[0].coordinates).is_ccw
    assert not plan.uncovered_probe_indices
    print(f"multi-tool cavity: candidate fine length={second.candidate_length_mm:.9f}; "
          f"selected fine length={second.selected_length_mm:.9f}; "
          f"residual={plan.residual_mm2:.9f}")


def test_rejected_coarse_tool_does_not_discard_fine_stage():
    plan = plan_multi_tool_preview(box(0.3, 3, 4, 7), BOARD,
                                  [ToolSpec(0.4), ToolSpec(0.1)], target_width_mm=0.4)
    assert "leaves board" in plan.stages[0].rejection
    assert plan.stages[0].residual_mm2 == plan.target_mm2
    assert plan.stages[1].rejection is None and plan.stages[1].rings


def test_unreachable_probe_remains_reported():
    copper = box(3, 3, 7, 7).union(box(7.2, 3, 11, 7))
    plan = plan_multi_tool_preview(copper, BOARD, [ToolSpec(0.4)],
                                  target_width_mm=0.4, critical_points=[(7.1, 5)])
    assert plan.uncovered_probe_indices == (0,)


def test_critical_probe_overrides_area_filter():
    copper = box(3, 3, 7, 7).union(box(7.2, 3, 11, 7))
    plan = plan_multi_tool_preview(copper, BOARD, [ToolSpec(0.15)],
                                  target_width_mm=0.4, min_gain_mm2=100,
                                  critical_points=[(7.1, 5)])
    assert len(plan.stages[0].rings) == 1
    assert not plan.uncovered_probe_indices


def test_retains_direction_and_copper_clearance():
    copper = box(5, 5, 10, 10)
    plan = plan_multi_tool_preview(copper, BOARD, [ToolSpec(0.2, 3)],
                                  target_width_mm=0.6, clockwise=False)
    for stage in plan.stages:
        for ring in stage.rings:
            assert LinearRing(ring.coordinates).is_ccw
            assert LineString(ring.coordinates).distance(copper) >= 0.1
    assert [r.pass_index for r in plan.stages[0].rings] == [0, 1, 2]


@pytest.mark.parametrize("settings", [
    {"target_width_mm": 0}, {"target_width_mm": 0.4, "min_gain_mm2": -1},
    {"target_width_mm": 0.4, "critical_points": [(6, 6)]},
    {"target_width_mm": 0.4, "critical_points": [(float("nan"), 0)]},
])
def test_invalid_plan(settings):
    with pytest.raises(ValueError):
        plan_multi_tool_preview(box(5, 5, 10, 10), BOARD, [ToolSpec(0.4)], **settings)


@pytest.mark.parametrize("diameter,passes,overlap", [(0,1,0.2),(0.2,0,0.2),(0.2,1,1)])
def test_invalid_tool(diameter, passes, overlap):
    with pytest.raises(ValueError):
        ToolSpec(diameter, passes, overlap)


def test_later_rejected_pass_keeps_valid_prefix():
    copper=box(0.20,3,4,7)
    single=plan_multi_tool_preview(copper,BOARD,[ToolSpec(0.15)],
                                   target_width_mm=0.15)
    multiple=plan_multi_tool_preview(copper,BOARD,[ToolSpec(0.15,5,0.1)],
                                     target_width_mm=0.15)
    stage=multiple.stages[0]
    assert stage.rings==single.stages[0].rings
    assert stage.rings and "Pass 2/5" in stage.rejection
    assert "leaves board" in stage.rejection
    assert multiple.residual_mm2==pytest.approx(single.residual_mm2)
    for ring in stage.rings:
        swept=LineString(ring.coordinates).buffer(0.075,quad_segs=64)
        assert swept.disjoint(copper) and BOARD.covers(swept)


def test_first_rejected_pass_retains_no_paths():
    plan=plan_multi_tool_preview(box(0.05,3,4,7),BOARD,[ToolSpec(0.15,5,0.1)],
                                  target_width_mm=0.15)
    assert not plan.stages[0].rings
    assert "Pass 1/5" in plan.stages[0].rejection
    assert plan.residual_mm2==pytest.approx(plan.target_mm2)


@pytest.mark.parametrize("passes,overlap",[(1,0.2),(3,0.1)])
def test_indexed_panel_residual_matches_global_overlay(monkeypatch,passes,overlap):
    from shapely.ops import unary_union
    from pcb_studio.infrastructure.cam import multi_tool_preview as module
    board=unary_union([box(20*x,20*y,20*x+18,20*y+18)
                       for x in range(6) for y in range(2)])
    copper=unary_union([box(20*x+3+6*i,20*y+3,20*x+5+6*i,20*y+5)
                        for x in range(6) for y in range(2) for i in range(2)])
    tools=[ToolSpec(0.15,passes,overlap),ToolSpec(0.15)]
    settings=dict(target_width_mm=0.4,critical_points=[(2.9,4),(8.9,4)])
    fast=module.plan_multi_tool_preview(copper,board,tools,**settings)
    original=module._Residual
    monkeypatch.setattr(module,"_Residual",lambda target:original(target,indexed=False))
    slow=module.plan_multi_tool_preview(copper,board,tools,**settings)
    assert fast.uncovered_probe_indices==slow.uncovered_probe_indices
    assert fast.target_mm2==pytest.approx(slow.target_mm2,abs=1e-9)
    assert fast.residual_mm2==pytest.approx(slow.residual_mm2,abs=1e-9)
    for a,b in zip(fast.stages,slow.stages):
        assert a.rejection==b.rejection
        assert a.candidate_rings==b.candidate_rings
        assert a.candidate_length_mm==b.candidate_length_mm
        assert a.selected_length_mm==b.selected_length_mm
        assert [(r.pass_index,r.coordinates,r.newly_covered_probes) for r in a.rings]==[
            (r.pass_index,r.coordinates,r.newly_covered_probes) for r in b.rings]
        assert [r.new_area_mm2 for r in a.rings]==pytest.approx([r.new_area_mm2 for r in b.rings],abs=1e-9)
    assert from_wkb(fast.residual_wkb_hex).symmetric_difference(from_wkb(slow.residual_wkb_hex)).area<1e-8


def test_residual_index_handles_sweep_across_multiple_components():
    from shapely.geometry import MultiPolygon
    from pcb_studio.infrastructure.cam.multi_tool_preview import _Residual
    target=MultiPolygon([box(0,0,2,2),box(3,0,5,2),box(8,0,10,2)])
    fast,slow=_Residual(target),_Residual(target,indexed=False)
    for sweep in (box(1,-1,4,1),box(0,0,5,2),box(7,0,9,1)):
        for residual in (fast,slow):
            gain,affected=residual.measure(sweep)
            assert gain>=0
            residual.subtract(sweep,affected)
        assert fast.area==pytest.approx(slow.area)
        assert fast.geometry().equals(slow.geometry())


def test_fixed_and_adaptive_clipping_have_different_selection():
    copper=box(0.50,3,4,7)
    fixed=plan_multi_tool_preview(copper,BOARD,[ToolSpec(0.15,5,0.1,"fixed")],target_width_mm=0.15)
    adaptive=plan_multi_tool_preview(copper,BOARD,[ToolSpec(0.15,5,0.1,"adaptive")],target_width_mm=0.15)
    a,b=fixed.stages[0],adaptive.stages[0]
    assert a.rejection is None and b.rejection is None
    assert {r.pass_index for r in a.rings}==set(range(5))
    assert len(a.rings)>len(b.rings)
    assert a.pass_reports[3].clipped_contours==a.pass_reports[4].clipped_contours==1
    assert a.pass_reports[4].selected_paths>0
    assert b.pass_reports[4].valid_paths>0 and b.pass_reports[4].selected_paths==0
    assert a.selected_length_mm>b.selected_length_mm
    assert a.residual_mm2<=b.residual_mm2+1e-9


@pytest.mark.parametrize("mode",["legacy","fixed","adaptive"])
def test_disjoint_shortcut_preserves_reference_plan(monkeypatch,mode):
    from shapely.ops import unary_union
    from pcb_studio.infrastructure.cam import multi_tool_preview as module
    board=box(0,0,20,20)
    copper=unary_union([box(2+3*x,2+3*y,3+3*x,3+3*y)
                        for x in range(4) for y in range(3)])
    # Include a copper cavity and later passes outside the residual target.
    copper=copper.union(box(15,4,18,7).difference(box(16,5,17,6)))
    tools=(ToolSpec(.15,5,.2,mode),ToolSpec(.15,2,.2,mode))
    settings=dict(target_width_mm=.15,critical_points=((1.9,2.5),))
    fast=module.plan_multi_tool_preview(copper,board,tools,**settings)
    cls=module._Residual
    monkeypatch.setattr(module,"_Residual",lambda target:cls(target,skip_disjoint=False))
    reference=module.plan_multi_tool_preview(copper,board,tools,**settings)
    assert fast.target_mm2==reference.target_mm2
    assert fast.residual_mm2==pytest.approx(reference.residual_mm2,abs=1e-9)
    assert fast.uncovered_probe_indices==reference.uncovered_probe_indices
    for a,b in zip(fast.stages,reference.stages):
        assert a.pass_reports==b.pass_reports and a.rejection==b.rejection
        assert a.candidate_rings==b.candidate_rings
        assert a.candidate_length_mm==b.candidate_length_mm
        assert a.selected_length_mm==b.selected_length_mm
        assert [(r.pass_index,r.coordinates,r.newly_covered_probes) for r in a.rings]==[
            (r.pass_index,r.coordinates,r.newly_covered_probes) for r in b.rings]
        assert [r.new_area_mm2 for r in a.rings]==pytest.approx(
            [r.new_area_mm2 for r in b.rings],abs=1e-9)
    assert from_wkb(fast.residual_wkb_hex).symmetric_difference(
        from_wkb(reference.residual_wkb_hex)).area<1e-8


def test_disjoint_shortcut_does_not_skip_touching_components():
    from pcb_studio.infrastructure.cam.multi_tool_preview import _Residual
    target=box(0,0,2,2)
    residual=_Residual(target)
    gain,affected=residual.measure(box(2,0,3,2))
    assert gain==0 and affected==[(0,0.0)]
    residual.subtract(box(2,0,3,2),affected)
    assert residual.geometry().equals(target)
    gain,affected=residual.measure(box(3,0,4,2))
    assert gain==0 and affected==[]
    residual.subtract(box(3,0,4,2),affected)
    assert residual.geometry().equals(target)


@pytest.mark.parametrize("mode",["legacy","fixed","adaptive"])
def test_buffer_memo_preserves_entire_plan(monkeypatch,mode):
    from pcb_studio.infrastructure.cam import multi_tool_preview as module
    copper=box(1,3,5,7).union(box(5.2,3,8,7)).union(
        box(11,5,16,12).difference(box(12,7,15,10)))
    board=box(0,0,20,20)
    tools=(ToolSpec(.15,3,.2,mode),ToolSpec(.15,3,.2,mode))
    cls=module._PlanBuffers
    instances=[]
    def memo(copper,board):
        instance=cls(copper,board)
        instances.append(instance)
        return instance
    monkeypatch.setattr(module,"_PlanBuffers",memo)
    settings=dict(target_width_mm=.15,critical_points=((.9,5),))
    fast=module.plan_multi_tool_preview(copper,board,tools,**settings)
    assert instances[0].hits>=3
    monkeypatch.setattr(module,"_PlanBuffers",
                        lambda copper,board:cls(copper,board,max_entries=0))
    reference=module.plan_multi_tool_preview(copper,board,tools,**settings)
    assert fast==reference


def test_buffer_memo_is_bounded_and_preserves_exact_distances():
    from shapely import get_num_coordinates
    from pcb_studio.infrastructure.cam.isolation_preview import _PlanBuffers
    copper,board=box(3,3,5,5),BOARD
    memo=_PlanBuffers(copper,board,max_entries=2,max_coordinates=550)
    a=memo.buffer("copper",.15)
    assert memo.buffer("copper",.15) is a
    assert memo.buffer("copper",.15000000000001) is not a
    memo.buffer("board",-.15)
    assert len(memo.entries)<=2
    assert memo.coordinates==sum(get_num_coordinates(g) for g,_ in memo.entries.values())
    assert memo.coordinates<=550
    assert memo.hits==1
    tiny=_PlanBuffers(copper,board,max_coordinates=1)
    a=tiny.buffer("copper",.15)
    assert tiny.buffer("copper",.15).equals_exact(a,0)
    assert not tiny.entries and tiny.hits==0
    assert tiny.coordinates==0


def test_buffer_memo_cannot_cross_source_geometries():
    from pcb_studio.infrastructure.cam.isolation_preview import (
        _PlanBuffers,generate_isolation_preview)
    copper=box(3,3,5,5)
    memo=_PlanBuffers(copper,BOARD)
    with pytest.raises(ValueError,match="different source geometry"):
        generate_isolation_preview(box(4,4,6,6),BOARD,.15,_buffers=memo)


def test_unique_buffer_requests_are_not_retained():
    from pcb_studio.infrastructure.cam.isolation_preview import _PlanBuffers
    memo=_PlanBuffers(box(3,3,5,5),BOARD)
    requests=[("copper",.15),("copper",.2),("board",-.1),("copper",.2)]
    memo.restrict_to_repeated(requests)
    for role,distance in requests:
        memo.buffer(role,distance)
    assert list(memo.entries)==[("copper",.2)]
    assert memo.hits==1 and memo.misses==3


@pytest.mark.parametrize("count",[0,1,31,32,80])
def test_probe_index_matches_exact_scan_with_boundary_and_duplicates(count):
    from pcb_studio.infrastructure.cam.multi_tool_preview import _ProbeIndex
    points=tuple((Point(0,0),Point(1,1),Point(2,1),Point(1,1))[i%4]
                 for i in range(count))
    indexed=_ProbeIndex(points)
    reference=_ProbeIndex(points,indexed=False)
    assert (indexed.tree is not None)==(count>=32)
    missing=set(range(count))
    for swept in (box(0,0,1,1),box(1,1,2,2),box(9,9,10,10)):
        a=indexed.reached(swept,missing)
        b=reference.reached(swept,missing)
        assert a==b
        missing.difference_update(a)
    assert not missing
    assert indexed.reached(box(0,0,3,3),set())==()


@pytest.mark.parametrize("mode",["legacy","fixed","adaptive"])
def test_indexed_probes_preserve_complete_isolation_plan(monkeypatch,mode):
    from pcb_studio.infrastructure.cam import multi_tool_preview as module
    copper=box(3,3,7,7).union(box(11,3,15,7))
    probes=tuple((x,3+i*.1) for x in (2.9,10.9) for i in range(40))
    probes+=(probes[0],)
    settings=dict(target_width_mm=.4,critical_points=probes)
    tools=(ToolSpec(.15,3,.2,mode),ToolSpec(.3,2,.2,mode))
    fast=module.plan_multi_tool_preview(copper,BOARD,tools,**settings)
    cls=module._ProbeIndex
    monkeypatch.setattr(module,"_ProbeIndex",lambda points:cls(points,indexed=False))
    reference=module.plan_multi_tool_preview(copper,BOARD,tools,**settings)
    assert fast==reference
    reached=[i for stage in fast.stages for ring in stage.rings for i in ring.newly_covered_probes]
    assert len(reached)==len(set(reached))
    assert set(reached).union(fast.uncovered_probe_indices)==set(range(len(probes)))


@pytest.mark.parametrize("mode",["legacy","fixed","adaptive"])
def test_optional_phase_profile_preserves_exact_plan(mode):
    from pcb_studio.infrastructure.cam import multi_tool_preview as module
    # Include clipped paths in fixed/adaptive mode and rejected later pass
    # in legacy mode, plus residual overlap and critical points.
    copper=box(.50,3,4,7).union(box(10,3,13,6))
    tools=(ToolSpec(.15,5,.1,mode),)
    settings=dict(target_width_mm=.15,critical_points=((.4,5),))
    original=module.plan_multi_tool_preview(copper,BOARD,tools,**settings)
    profile={}
    actual=module.plan_multi_tool_preview(copper,BOARD,tools,profile=profile,**settings)
    assert original==actual
    assert profile["target.buffer"]["calls"]==2
    assert profile["contours.total"]["calls"]==1
    assert profile["validation.swept_buffer"]["calls"]>0
    assert profile["coverage.swept_buffer"]["calls"]==actual.stages[0].candidate_rings
    assert profile["residual.measure"]["calls"]==actual.stages[0].candidate_rings
    assert profile["residual.subtract"]["calls"]==len(actual.stages[0].rings)
    assert all(row["seconds"]>=0 and row["calls"]>0 for row in profile.values())
    assert sum(row["seconds"] for name,row in profile.items()
               if name.startswith("validation."))<=profile["contours.total"]["seconds"]
    if mode=="legacy":
        assert actual.stages[0].rejection
    else:
        assert not actual.stages[0].rejection
        assert profile["validation.clip_intersection"]["calls"]>0


def test_offline_profiler_reports_nonoverlapping_phase_totals():
    from pathlib import Path
    from runpy import run_path
    script=Path(__file__).resolve().parents[1]/"research"/"profile_isolation.py"
    profile_plan=run_path(str(script))["profile_plan"]
    report=profile_plan(box(5,5,10,10),BOARD,ToolSpec(.15,1,.2,"fixed"),
                        target_width_mm=.15)
    assert report["exact_plan_equal"] and not report["manufacturing_ready"]
    assert report["tools"][0]["paths"]==1
    assert "contours.total" in report["phases"]
    assert "validation.swept_buffer" in report["contour_breakdown"]
    assert not set(report["phases"]).intersection(report["contour_breakdown"])
    assert report["unaccounted_seconds"]>=0


@pytest.mark.parametrize("mode",["legacy","fixed","adaptive"])
def test_difference_only_research_requires_exact_geometry_and_selection(mode):
    from pathlib import Path
    from runpy import run_path
    from pcb_studio.infrastructure.cam import multi_tool_preview as module
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_residual_difference.py"
    research=run_path(str(script))
    original=module._Residual
    copper=box(.50,3,4,7).union(box(10,3,13,6))
    report=research["benchmark"](copper,BOARD,(ToolSpec(.15,5,.1,mode),),
        target_width_mm=.15,trials=1,critical_points=((.4,5),))
    assert report["exact_geometry_and_selection_equal"]
    assert report["experimental_only"] and not report["manufacturing_ready"]
    assert report["maximum_gain_error_mm2"]<=1e-7
    assert report["counters"]["differences"]>0
    assert module._Residual is original


def test_difference_only_research_handles_threshold_and_touching():
    from pathlib import Path
    from runpy import run_path
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_residual_difference.py"
    cls=run_path(str(script))["DifferenceResidual"]
    residual=cls(box(0,0,2,2),min_gain_mm2=1.)
    sweep=box(1.5,0,3,2)
    gain,pending=residual.measure(sweep)
    assert gain==1. and residual.stats["near_threshold_fallbacks"]==1
    assert residual.area==4. # measurement is not committed yet
    residual.subtract(sweep,pending)
    assert residual.area==3.
    sweep=box(1.5,0,2,2)
    gain,pending=residual.measure(sweep)
    assert gain==0. and residual.stats["reference_fallbacks"]>=1
    residual.subtract(sweep,pending)
    assert residual.area==3.


def test_parallel_residual_dependency_clusters_are_transitive():
    from pathlib import Path
    from runpy import run_path
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_residual_parallel.py"
    cluster=run_path(str(script))["independent_clusters"]
    sets=((1,2),(4,),(2,3),(3,4),(),(9,),(9,))
    assert cluster(sets)==((0,1,2,3),(4,),(5,6))


def test_parallel_residual_kernel_retains_exact_overlay_for_cross_component_paths():
    from pathlib import Path
    from runpy import run_path
    from shapely.geometry import MultiPolygon
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_residual_parallel.py"
    run=run_path(str(script))["run_kernel"]
    target=MultiPolygon([box(0,0,2,2),box(3,0,5,2),box(8,0,10,2)])
    paths=(((0.,1.),(4.,1.)),((8.,1.),(10.,1.)),((1.,1.),(4.,1.)),
           ((0.,.4),(4.,.4)),((8.,.6),(10.,.6)),((20.,0.),(21.,0.)))
    expected,_=run(target,paths,.2)
    for workers in (2,4):
        for size in (1,3,6):
            actual,stats=run(target,paths,.2,workers=workers,batch_size=size)
            assert actual==expected
            assert stats["max_batch_paths"]<=size
            if size==6:
                assert stats["parallel_batches"]==1
                assert stats["max_independent_clusters"]==3


def test_parallel_residual_research_matches_complete_fixed_plan():
    from pathlib import Path
    from runpy import run_path
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_residual_parallel.py"
    bench=run_path(str(script))["benchmark"]
    copper=box(.50,3,4,7).union(box(10,3,13,6))
    report=bench(copper,BOARD,ToolSpec(.15,5,.1,"fixed"),target_width_mm=.15,
                 trials=1,workers=(2,),batch_size=4)
    assert report["exact_residual_and_gains_equal"]
    assert len(report["pass_reports"])==5
    assert report["methods"]["2"]["parallel_batches"]>0
    assert not report["manufacturing_ready"]
    with pytest.raises(ValueError,match="Only fixed"):
        bench(copper,BOARD,ToolSpec(.15,1,.2,"adaptive"),trials=1,workers=(2,))


@pytest.mark.parametrize("workers",[2,4])
def test_opt_in_parallel_full_plan_preserves_all_fields(workers):
    from pcb_studio.infrastructure.cam import multi_tool_preview as module
    copper=box(.50,3,4,7).union(box(10,3,13,6))
    tools=(ToolSpec(.15,5,.1,"fixed"),)
    settings=dict(target_width_mm=.15)
    serial=module.plan_multi_tool_preview(copper,BOARD,tools,**settings)
    profile={}
    parallel=module.plan_multi_tool_preview(copper,BOARD,tools,
        residual_workers=workers,profile=profile,**settings)
    assert parallel==serial
    assert profile["residual.parallel_pass"]["calls"]==5
    assert parallel.stages[0].pass_reports[-1].clipped_contours>0
    assert parallel.stages[0].rejection is None


def test_parallel_full_plan_is_explicit_fixed_single_tool_without_probes():
    from pcb_studio.infrastructure.cam import multi_tool_preview as module
    copper=box(3,3,7,7)
    fixed=ToolSpec(.15,1,.2,"fixed")
    for tools,settings in [
            ((ToolSpec(.15),),{}),
            ((ToolSpec(.15,1,.2,"adaptive"),),{}),
            ((fixed,fixed),{}),
            ((fixed,),{"critical_points":((2.9,5),)})]:
        with pytest.raises(ValueError,match="one fixed tool and no critical probes"):
            module.plan_multi_tool_preview(copper,BOARD,tools,target_width_mm=.15,
                                           residual_workers=2,**settings)
    for workers in (0,9,True,2.5):
        with pytest.raises(ValueError,match="1-8 residual workers"):
            module.plan_multi_tool_preview(copper,BOARD,(fixed,),target_width_mm=.15,
                                           residual_workers=workers)


def test_full_parallel_benchmark_compares_complete_plan():
    from pathlib import Path
    from runpy import run_path
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_residual_parallel.py"
    bench=run_path(str(script))["benchmark_full"]
    copper=box(.50,3,4,7).union(box(10,3,13,6))
    report=bench(copper,BOARD,ToolSpec(.15,5,.1,"fixed"),
                 target_width_mm=.15,trials=1,workers=(2,))
    assert report["exact_plan_equal"]
    assert report["benchmark_scope"]=="full_isolation_planner"
    assert len(report["pass_reports"])==5
    assert len(report["methods"]["2"]["samples_seconds"])==1
    assert not report["manufacturing_ready"]
