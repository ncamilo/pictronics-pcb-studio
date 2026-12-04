from math import cos,sin,pi
import pytest
pytest.importorskip("shapely")
from shapely.geometry import box
from pcb_studio.domain.work_frame import WorkFrame
from pcb_studio.infrastructure.cam.arc_study import fit_spans
from pcb_studio.infrastructure.cam.arc_validation import quantized_bound,SweepCheck


def fixture():
    radius=0.5
    points=tuple((2+radius*cos(pi*i/256),2+radius*sin(pi*i/256)) for i in range(129))
    [span]=list(fit_spans(points))
    return points,span


@pytest.mark.parametrize("mirror",["none","x","y"])
def test_rounding_and_direction(mirror):
    p,s=fixture()
    result=quantized_bound(p,s,WorkFrame((0.123456789,-1.987654321),mirror))
    assert result.reason=="accepted"
    assert result.clockwise==(mirror!="none")
    assert 0<result.error_mm<=0.001
    assert result.radius_mismatch_mm<=0.000002


def test_numeric_range_falls_back():
    p,s=fixture()
    assert quantized_bound(p,s,WorkFrame((2_000_000,0))).reason=="numeric_range"


def test_copper_and_board_clearance():
    p,s=fixture()
    check=quantized_bound(p,s,WorkFrame())
    assert check.reason=="accepted"
    assert SweepCheck(box(1,1,1.5,1.5),box(0,0,5,5)).reason(p,s,0.075,check.error_mm)=="accepted"
    assert SweepCheck(box(2.51,1.9,2.6,2.1),box(0,0,5,5)).reason(p,s,0.075,check.error_mm)=="copper_clearance"
    assert SweepCheck(box(1,1,1.5,1.5),box(0,0,2.55,5)).reason(p,s,0.075,check.error_mm)=="board_clearance"


def test_hole_and_disconnected_panel():
    from shapely.ops import unary_union
    p,s=fixture()
    copper=box(1,1,1.5,1.5)
    board=unary_union([box(0,0,5,5).difference(box(2.51,1.9,2.7,2.1)),box(8,0,12,5)])
    assert SweepCheck(copper,board).reason(p,s,0.075,0.0001)=="board_clearance"


def test_quantization_can_exhaust_tolerance():
    p,s=fixture()
    # The original chord sagitta is roughly 9.4 um? Here the actual
    # angular step is pi/256: approximately 0.000009412 mm.
    from pcb_studio.infrastructure.cam.arc_study import arc_bound
    original=arc_bound(p,s.first,s.last,s.center,s.clockwise,0.001)
    result=quantized_bound(p,s,WorkFrame((0.123456789,0.345678912)),original+1e-9)
    assert result.reason=="rounded_tolerance"


def test_indexed_boundary_matches_reference_for_dense_polygons():
    from math import ulp
    from shapely.geometry import Point,LineString
    from pcb_studio.infrastructure.cam.arc_study import Span
    outer=Point(0,0).buffer(10,quad_segs=512)
    hole=Point(0,5).buffer(1,quad_segs=128)
    board=outer.difference(hole)
    copper=Point(0,0).buffer(2,quad_segs=512).difference(
        Point(0,0).buffer(0.5,quad_segs=128))
    check=SweepCheck(copper,board)
    assert check.boundaries[0].tree is not None
    assert check.copper_boundaries[0].tree is not None
    for cx,cy in ((0,0),(0.6,0),(2.1,0),(9.9,0),(0,4),(0,5),(5,0)):
        for r in (0.01,0.1,0.3,0.8):
            path=tuple((cx+r*cos(i*pi/128),cy+r*sin(i*pi/128)) for i in range(65))
            span=Span(0,64,(cx,cy),False)
            line=LineString(path)
            for radius in (0.075,0.2):
                error=0.001
                margin=radius+error+1e-9+64*max(ulp(v) for v in (*line.bounds,radius,error))
                expected=("copper_clearance" if line.distance(copper)<=margin else
                          "accepted" if board.covers(line) and line.distance(board.boundary)>margin
                          else "board_clearance")
                assert check.reason(path,span,radius,error)==expected


def test_boundary_chunk_seams_and_holes():
    from shapely.geometry import Point,LineString
    from pcb_studio.infrastructure.cam.arc_validation import _BoundaryDistance
    polygon=Point(0,0).buffer(10,quad_segs=128).difference(
        Point(0,0).buffer(1,quad_segs=128))
    index=_BoundaryDistance(polygon)
    for ring in (polygon.exterior,*polygon.interiors):
        for k in (0,63,64,65,127,128,len(ring.coords)-2):
            p=ring.coords[k]
            line=LineString((p,(p[0]*1.01,p[1]*1.01)))
            assert index.within(line,1e-8,line.buffer(1e-8).envelope)


def test_dense_clearance_benchmark():
    """Measure both predicates on identical dense geometry, without timing assertions."""
    from math import ulp
    from time import perf_counter
    import json
    from shapely.geometry import Point,LineString
    from pcb_studio.infrastructure.cam.arc_study import Span
    copper=Point(0,0).buffer(2,quad_segs=2048)
    board=Point(0,0).buffer(4,quad_segs=2048)
    radius=0.075
    error=0.001
    paths=[]
    for i in range(512):
        # Alternate clear and too-close centerlines around the entire ring.
        r=2.077 if i%2==0 else 2.074
        theta=i*2*pi/512
        paths.append(tuple((r*cos(theta+k/4096),r*sin(theta+k/4096)) for k in range(65)))
    started=perf_counter()
    reference=[]
    for path in paths:
        line=LineString(path)
        margin=radius+error+1e-9+64*max(ulp(v) for v in (*line.bounds,radius,error))
        reference.append("copper_clearance" if line.distance(copper)<=margin else
                         "accepted" if board.covers(line) and line.distance(board.boundary)>margin
                         else "board_clearance")
    reference_seconds=perf_counter()-started
    started=perf_counter()
    sweep=SweepCheck(copper,board)
    build_seconds=perf_counter()-started
    span=Span(0,64,(0,0),False)
    started=perf_counter()
    indexed=[sweep.reason(path,span,radius,error) for path in paths]
    indexed_seconds=perf_counter()-started
    assert indexed==reference
    assert set(indexed)=={"accepted","copper_clearance"}
    print("ARC CLEARANCE BENCHMARK "+json.dumps(dict(
        queries=len(paths),copper_vertices=len(copper.exterior.coords),
        board_vertices=len(board.exterior.coords),reference_seconds=reference_seconds,
        index_build_seconds=build_seconds,indexed_seconds=indexed_seconds,
        speedup=reference_seconds/indexed_seconds,identical=True)),flush=True)
