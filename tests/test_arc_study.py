"""Analytic and adversarial geometry-only arc compaction tests."""
from dataclasses import replace
from math import cos,sin,pi
import pytest
from pcb_studio.infrastructure.cam.arc_study import fit_spans, verify_spans, Span


def arc(radius=5,start=0,stop=pi/2,n=128,origin=(0,0)):
    return tuple((origin[0]+radius*cos(start+(stop-start)*i/n),
                  origin[1]+radius*sin(start+(stop-start)*i/n)) for i in range(n+1))


@pytest.mark.parametrize("clockwise",[False,True])
@pytest.mark.parametrize("origin",[(0,0),(123.4,-45.6)])
def test_quarter_arc(clockwise,origin):
    p=arc(start=pi/2 if clockwise else 0,stop=0 if clockwise else pi/2,origin=origin)
    spans=list(fit_spans(p))
    assert len(spans)==1 and spans[0].clockwise is clockwise
    result=verify_spans(p,spans)
    assert result["arcs"]==1 and result["source_edges"]==128
    assert 0<result["max_error_mm"]<0.001
    assert spans[0].center==pytest.approx(origin,abs=1e-8)


def test_full_circle_split_without_closing_artificially():
    p=arc(stop=2*pi,n=512)
    p=p[:-1]+(p[0],)
    spans=list(fit_spans(p))
    result=verify_spans(p,spans)
    assert result["arcs"]>=4 and result["proposed_commands"]<20
    assert spans[0].first==0 and spans[-1].last==len(p)-1


def test_sparse_exact_circle_vertices_are_not_enough():
    p=arc(n=4)
    result=verify_spans(p,fit_spans(p))
    assert result["arcs"]==0 and result["lines"]==4


def test_straight_corner_and_duplicate_edges_preserved():
    p=((0,0),(1,0),(2,0),(2,0),(2,1),(2,2),(2,3),(3,3))
    assert list(fit_spans(p))==[Span(i,i+1) for i in range(len(p)-1)]


def test_verify_rejects_wrong_center_direction_or_gap():
    p=arc()
    [s]=list(fit_spans(p))
    for bad in (replace(s,center=(0.1,0)),replace(s,clockwise=True),
                replace(s,first=1),replace(s,last=s.last-1)):
        with pytest.raises(ValueError):
            verify_spans(p,[bad])


def test_reversal_not_hidden_by_arc():
    a=arc(n=64)
    p=a+a[-2::-1]
    result=verify_spans(p,fit_spans(p))
    assert result["arcs"]>=2
    spans=list(fit_spans(p))
    assert not any(s.first<64<s.last for s in spans if s.center is not None)


def test_deviation_bound_checked_against_dense_arc():
    pytest.importorskip("shapely")
    from shapely.geometry import LineString
    p=arc(radius=0.5,n=32)
    [s]=list(fit_spans(p))
    report=verify_spans(p,[s])
    dense=LineString(arc(radius=0.5,n=4096))
    error=LineString(p).hausdorff_distance(dense)
    assert error<=report["max_error_mm"]+1e-9


@pytest.mark.parametrize("tol",[0,-1,float("nan"),0.5])
def test_invalid_tolerance(tol):
    with pytest.raises(ValueError):
        list(fit_spans(arc(),tol))
