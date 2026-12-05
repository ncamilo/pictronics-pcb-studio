"""Direction-preserving ordering never mutates the canonical selected rings."""
import pytest
pytest.importorskip("numpy")
pytest.importorskip("shapely")
from pcb_studio.infrastructure.cam import forward_order as module


def ring(x,y=0):
    return ((x,y),(x+1,y),(x+1,y+1),(x,y+1),(x,y))


def test_forward_order_reduces_travel_and_preserves_pass_and_seam():
    paths=(ring(90),ring(1),ring(50),ring(90,5),ring(2,5),ring(52,5))
    passes=(0,0,0,1,1,1)
    report=module.plan_forward_order(paths,passes)
    assert sorted(report.indices)==list(range(len(paths)))
    assert tuple(passes[i] for i in report.indices)==passes
    assert report.candidate_rapid_mm<report.original_rapid_mm
    assert report.optimized_groups>0 and not report.manufacturing_ready
    assert report==module.plan_forward_order(paths,passes)
    assert paths[0]==ring(90)


def test_forward_order_preserves_open_paths_duplicates_and_anchor():
    paths=(((80.,0.),(90.,0.)),((2.,0.),(3.,0.)),((2.,0.),(3.,0.)),
           ((60.,1.),(61.,1.)))
    r=module.plan_forward_order(paths,(0,0,0,0),end=(100.,0.))
    assert sorted(r.indices)==[0,1,2,3]
    assert r.candidate_rapid_mm<=r.original_rapid_mm
    assert r==module.plan_forward_order(paths,(0,0,0,0),end=(100.,0.))


def test_forward_order_keeps_baseline_if_anchor_makes_greedy_worse():
    paths=(((9.,0.),(9.,1.)),((1.,0.),(1.,1.)))
    # Greedy prefers path 1, but the large downstream anchor at the left
    # rewards finishing there; no strict improvement means keep input.
    r=module.plan_forward_order(paths,(0,0),start=(5.,0.),end=(-100.,1.))
    assert r.indices==(0,1)
    assert r.candidate_rapid_mm==r.original_rapid_mm


def test_forward_order_bounded_work_and_empty(monkeypatch):
    monkeypatch.setattr(module,"MAX_GROUP_PATHS",2)
    r=module.plan_forward_order((ring(80),ring(1),ring(50)),(0,0,0))
    assert r.indices==(0,1,2) and r.skipped_large_groups==1
    assert module.plan_forward_order((),()).indices==()


@pytest.mark.parametrize("paths,passes",[
    ((ring(0),),(0,1)), ((ring(0),ring(1)),(1,0)),
    ((((0.,0.),(float("nan"),0.)),),(0,)),
    ((((0.,0.),),),(0,)),
])
def test_invalid_forward_input(paths,passes):
    with pytest.raises(ValueError):
        module.plan_forward_order(paths,passes)


def test_report_uses_existing_ring_metadata_without_modification():
    from pcb_studio.infrastructure.cam.multi_tool_preview import (
        ToolSpec, SelectedRing, ToolStage, MultiToolPreview,
    )
    rings=tuple(SelectedRing(0,ring(x),float(i), (i,)) for i,x in enumerate((90,1,50)))
    stage=ToolStage(ToolSpec(.15),rings,3,12.,12.,3.,0.)
    preview=MultiToolPreview(3.,3.,0.,"", (stage,),())
    reports=module.analyze_isolation_order(preview)
    assert len(reports)==1 and reports[0].candidate_rapid_mm<reports[0].original_rapid_mm
    assert preview.stages[0].rings==rings
    assert [r.newly_covered_probes for r in rings]==[(0,),(1,),(2,)]


def test_hybrid_closed_group_competes_with_original_flatcam_and_greedy():
    pytest.importorskip("shapely")
    from random import Random
    points=[(float(x*3),float(y*3)) for x in range(12) for y in range(8)]
    Random(20261204).shuffle(points)
    paths=tuple(ring(*p) for p in points)
    passes=(0,)*len(paths)
    settings=dict(start=(-3.,-3.),end=(40.,28.))
    greedy=module.plan_forward_order(paths,passes,method="greedy",**settings)
    flatcam=module.plan_forward_order(paths,passes,method="flatcam",**settings)
    hybrid=module.plan_forward_order(paths,passes,method="hybrid",**settings)
    assert hybrid.candidate_rapid_mm<=min(greedy.candidate_rapid_mm,flatcam.candidate_rapid_mm)
    assert sorted(hybrid.indices)==list(range(len(paths)))
    assert hybrid==module.plan_forward_order(paths,passes,**settings)


def test_open_paths_never_enter_reversible_flatcam_candidate(monkeypatch):
    def forbidden(*args,**kwargs):
        pytest.fail("Open group entered FlatCAM closed-only adapter")
    monkeypatch.setattr(module,"_flatcam_closed",forbidden)
    paths=(((2.,1.),(5.,1.)),((10.,5.),(12.,2.)),((1.,0.),(3.,4.)),
           ((7.,8.),(6.,5.)),((8.,2.),(9.,3.)))
    report=module.plan_forward_order(paths,(0,)*len(paths),end=(15.,0.))
    greedy=module.plan_forward_order(paths,(0,)*len(paths),end=(15.,0.),method="greedy")
    assert report.candidate_rapid_mm<=greedy.candidate_rapid_mm
    assert sorted(report.indices)==list(range(len(paths)))
    assert module.plan_forward_order(paths,(0,)*len(paths),method="flatcam").indices==tuple(range(len(paths)))


def test_directed_relocation_improves_without_reversal():
    from random import Random
    rng=Random(20261204)
    improved=0
    for _ in range(25):
        entries=tuple((rng.uniform(0,50),rng.uniform(0,50)) for i in range(20))
        exits=tuple((x+3,y-2) for x,y in entries)
        paths=tuple(zip(entries,exits))
        before=module.plan_forward_order(paths,(0,)*20,method="greedy",end=(50.,50.))
        after=module.plan_forward_order(paths,(0,)*20,method="hybrid",end=(50.,50.))
        assert after.candidate_rapid_mm<=before.candidate_rapid_mm
        assert sorted(after.indices)==list(range(20))
        assert after.candidate_rapid_mm==module._travel(entries,exits,after.indices,(0.,0.),(50.,50.))
        improved+=after.candidate_rapid_mm<before.candidate_rapid_mm
    assert improved>0


def test_hybrid_whole_route_is_no_worse_than_either_constrained_baseline():
    from random import Random
    rng=Random(88)
    for _ in range(5):
        paths=[]
        groups=[]
        for p in range(3):
            for i in range(18):
                x,y=rng.uniform(0,50),rng.uniform(0,50)
                paths.append(ring(x,y) if p!=1 else ((x,y),(x+3,y-1)))
                groups.append(p)
        settings=dict(start=(3.,2.),end=(50.,50.))
        reports=[module.plan_forward_order(paths,groups,method=m,**settings)
                 for m in ("greedy","flatcam","hybrid")]
        assert reports[2].candidate_rapid_mm<=min(r.candidate_rapid_mm for r in reports[:2])
        assert tuple(groups[i] for i in reports[2].indices)==tuple(groups)
        assert sorted(reports[2].indices)==list(range(len(paths)))


def test_unrestricted_benchmark_counts_reversals_and_preserves_passes():
    from pathlib import Path
    from runpy import run_path
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_forward_order.py"
    reference=run_path(str(script))["unrestricted_flatcam"]
    paths=(((10.,0.),(1.,0.)),ring(12),ring(12))
    groups=(0,1,1)
    route,rapid,skipped=reference(paths,groups)
    assert route[0]==(0,True)
    assert sorted(i for i,_ in route)==[0,1,2]
    assert tuple(groups[i] for i,_ in route)==groups
    assert sum(reverse for _,reverse in route)==1
    assert rapid==3. and skipped==0
    assert paths[0]==((10.,0.),(1.,0.))


def test_projected_vendor_orientation_bits_are_discarded(monkeypatch):
    from pcb_studio.vendor.flatcam import path_order
    entries=((1.,0.),(9.,0.),(12.,0.))
    exits=((2.,0.),(10.,0.),(13.,0.))
    def walk(points,start):
        assert points.tolist()==[[1.,0.],[2.,0.],[9.,0.],[10.,0.],[12.,0.],[13.,0.]]
        return [5,1,2]
    monkeypatch.setattr(path_order,"walk_nearest",walk)
    monkeypatch.setattr(path_order,"improve_order",lambda points,visits,start:visits)
    assert module._flatcam_projected(entries,exits,(0,1,2),(0.,0.))==(2,0,1)
    monkeypatch.setattr(path_order,"improve_order",lambda points,visits,start:[1,0,2])
    assert module._flatcam_projected(entries,exits,(0,1,2),(0.,0.))==(0,1,2)


def test_projected_mixed_groups_compete_without_reversing_paths():
    from random import Random
    rng=Random(20261204)
    paths=[]
    groups=[]
    for p in range(3):
        for i in range(24):
            x,y=rng.uniform(0,100),rng.uniform(0,100)
            paths.append(((x,y),(x+2,y-1)) if i in (0,1) else ring(x,y))
            groups.append(p)
    paths=tuple(paths)
    groups=tuple(groups)
    settings=dict(start=(1.,2.),end=(100.,100.))
    result=module.plan_forward_order(paths,groups,method="projected",**settings)
    assert result==module.plan_forward_order(paths,groups,method="projected",**settings)
    assert sorted(result.indices)==list(range(len(paths)))
    assert tuple(groups[i] for i in result.indices)==groups
    assert result.candidate_rapid_mm==module._travel(
        tuple(p[0] for p in paths),tuple(p[-1] for p in paths),
        result.indices,settings["start"],settings["end"])
    for method in ("greedy","flatcam"):
        reference=module.plan_forward_order(paths,groups,method=method,**settings)
        assert result.candidate_rapid_mm<=reference.candidate_rapid_mm


def test_adaptive_closed_matches_projected_and_reuses_candidates(monkeypatch):
    from collections import Counter
    counts=Counter()
    original=module._flatcam_closed
    def tracked(entries,indices,start):
        counts[(indices,start)]+=1
        return original(entries,indices,start)
    monkeypatch.setattr(module,"_flatcam_closed",tracked)
    paths=(ring(90),ring(1),ring(50),ring(90,5),ring(2,5),ring(52,5))
    groups=(0,0,0,1,1,1)
    projected=module.plan_forward_order(paths,groups,method="projected")
    counts.clear()
    def forbidden(*args,**kwargs):
        pytest.fail("Adaptive should not refine entirely closed groups")
    monkeypatch.setattr(module,"_relocate",forbidden)
    adaptive=module.plan_forward_order(paths,groups,method="adaptive")
    assert adaptive==projected
    assert counts and max(counts.values())==1


def test_adaptive_mixed_route_refines_once_and_retains_projected(monkeypatch):
    from random import Random
    rng=Random(20261204)
    paths=[]
    groups=[]
    for p in range(3):
        for i in range(20):
            x,y=rng.uniform(0,50),rng.uniform(0,50)
            paths.append(((x,y),(x+2,y-1)) if p==1 and i<3 else ring(x,y))
            groups.append(p)
    calls=[]
    original=module._relocate
    def tracked(*args,**kwargs):
        calls.append(kwargs["sweeps"])
        return original(*args,**kwargs)
    monkeypatch.setattr(module,"_relocate",tracked)
    settings=dict(start=(1.,2.),end=(50.,50.))
    adaptive=module.plan_forward_order(paths,groups,method="adaptive",**settings)
    projected=module.plan_forward_order(paths,groups,method="projected",**settings)
    assert calls==[1]
    assert adaptive.candidate_rapid_mm<=projected.candidate_rapid_mm
    assert sorted(adaptive.indices)==list(range(len(paths)))
    assert tuple(groups[i] for i in adaptive.indices)==tuple(groups)
    assert adaptive.candidate_rapid_mm==module._travel(
        tuple(p[0] for p in paths),tuple(p[-1] for p in paths),
        adaptive.indices,settings["start"],settings["end"])


def test_benchmark_reports_pass_sizes_and_skipped_groups(monkeypatch):
    from pathlib import Path
    from runpy import run_path
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_forward_order.py"
    compare=run_path(str(script))["compare_methods"]
    paths=(ring(90),ring(1),ring(50),ring(2))
    groups=(0,0,0,1)
    # Set the same test budget for directed and unrestricted reference.
    monkeypatch.setattr(module,"MAX_GROUP_PATHS",2)
    monkeypatch.setitem(compare.__globals__,"MAX_GROUP_PATHS",2)
    report=compare(paths,groups,trials=1)
    assert report["group_limit"]==2 and report["trials"]==1
    assert report["vertices"]==20
    assert report["per_pass"]==[
        dict(pass_index=0,paths=3,vertices=15,open_paths=0,exceeds_ordering_limit=True),
        dict(pass_index=1,paths=1,vertices=5,open_paths=0,exceeds_ordering_limit=False)]
    assert all(m["skipped_large_groups"]==1 for m in report["methods"].values())
    assert report["flatcam_unrestricted_reference"]["skipped_large_groups"]==1
    assert report["fastest_measured_among_shortest"] in report["shortest_directed_methods"]


def test_benchmark_both_faces_imports_once(monkeypatch,tmp_path):
    pytest.importorskip("gerbonara")
    from pathlib import Path
    from runpy import run_path
    from pcb_studio.infrastructure.cam import project_file
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_forward_order.py"
    benchmark=run_path(str(script))["real_board"]
    calls=[]
    project=object()
    def capture(path,*,repair_outline):
        calls.append(("capture",path,repair_outline))
        return ["sources"]
    def import_sources(name,sources):
        calls.append(("import",name,sources))
        return project
    def face(p,side,diameter,passes,target,*,trials,progress):
        assert p is project
        calls.append(("face",side))
        return {"side":side,"manufacturing_ready":False}
    monkeypatch.setattr(project_file,"capture_archive_sources",capture)
    monkeypatch.setattr(project_file,"import_sources",import_sources)
    monkeypatch.setitem(benchmark.__globals__,"_analyze_face",face)
    path=tmp_path/"board.zip"
    report=benchmark(path,"both",.15,3,.15,True,trials=1)
    assert calls==[("capture",path,True),("import","board",["sources"]),
                   ("face","bottom"),("face","top")]
    assert set(report["faces"])=={"bottom","top"}
    assert report["settings"]["repair_outline"] and report["trials"]==1
    assert report["inventory_seconds"]>=0 and report["import_seconds"]>=0


def test_benchmark_saved_project_preserves_embedded_sources(monkeypatch,tmp_path):
    pytest.importorskip("gerbonara")
    import sys
    from types import SimpleNamespace
    from pathlib import Path
    from runpy import run_path
    from pcb_studio.infrastructure.cam import project_file
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_forward_order.py"
    benchmark=run_path(str(script))["real_board"]
    path=tmp_path/"saved.zip"
    sources=[{"role":"bottom"},{"role":"outline","repair_outline":True}]
    calls=[]
    project=object()

    def read(p):
        calls.append(("read",p))
        return {"name":"Original panel","sources":sources}

    def import_sources(name,embedded):
        assert embedded is sources
        calls.append(("import",name))
        return project

    def face(p,side,diameter,passes,target,*,trials,progress):
        assert p is project
        calls.append(("face",side,diameter,passes,target))
        return {"side":side,"manufacturing_ready":False}

    monkeypatch.setitem(sys.modules,"benchmark_project",SimpleNamespace(read_project=read))
    monkeypatch.setattr(project_file,"import_sources",import_sources)
    monkeypatch.setattr(project_file,"capture_archive_sources",
                        lambda *a,**k:pytest.fail("Saved project must not be classified as raw Gerbers"))
    monkeypatch.setitem(benchmark.__globals__,"_analyze_face",face)
    report=benchmark(path,"bottom",.15,5,.15,False,trials=1,project_archive=True)
    assert calls==[("read",path),("import","Original panel"),("face","bottom",.15,5,.15)]
    assert report["input_kind"]=="saved_project"
    assert report["settings"]["repair_outline"] and report["settings"]["passes"]==5
    assert report["settings"]["isolation_mode"]=="fixed"
    with pytest.raises(ValueError,match="embedded outline repair approval"):
        benchmark(path,"bottom",.15,5,.15,True,project_archive=True)
