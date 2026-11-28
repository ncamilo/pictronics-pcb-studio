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
