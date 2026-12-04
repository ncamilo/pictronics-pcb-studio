"""Direction-preserving ordering never mutates the canonical selected rings."""
import pytest
pytest.importorskip("numpy")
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
