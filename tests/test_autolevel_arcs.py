from dataclasses import replace
from hashlib import sha256
import pytest
from pcb_studio.domain.autolevel import ScanPlan,plan_grid_counts
from pcb_studio.domain.height_map_file import SavedMap
from pcb_studio.infrastructure.cam.autolevel_review import review_stage,verify_compensation
from pcb_studio.infrastructure.cam.autolevel_arcs import linearize_arcs

def surface(xmax=20):
    return SavedMap(ScanPlan(plan_grid_counts(0,xmax,0,20,3,3),-2,2,5),
        (-377.,-377.,-40.),tuple(.01*i for i in range(9)),"2026-11-29T23:00:00+00:00")

def nc(clockwise=False):
    start="X10.000000 Y5.000000" if clockwise else "X15.000000 Y10.000000"
    end="G2 X5.000000 Y10.000000 I0.000000 J5.000000" if clockwise else "G3 X10.000000 Y15.000000 I-5.000000 J0.000000"
    # CW: bottom to left; CCW: right to top.
    return "\n".join(["(OFFLINE PREVIEW ONLY - DO NOT RUN ON CNC)","G21","G90","G94","G17","G91.1",
        "G0 Z2.000000","G0 "+start,"G1 Z-0.100000 F20.000000",end+" F100.000000",
        "G0 Z2.000000","(END OFFLINE PREVIEW)"])+"\n"

@pytest.mark.parametrize("clockwise",[False,True])
def test_arc_expansion_and_serialized_compensation(clockwise):
    src=nc(clockwise)
    s=surface()
    r=review_stage(src,s)
    assert r.arc_count==1 and r.original_moves==5
    assert r.max_arc_xy_error_mm<=.001
    assert r.max_depth_error_mm<=.001002
    assert r.cutting_distance_mm==pytest.approx(5*3.141592653589793/2,abs=.002)
    assert r.preview.source_sha256==sha256(src.encode("ascii")).hexdigest()
    assert all(v.startswith(";@autolevel ") for v in r.preview.text.splitlines())
    assert verify_compensation(src,s,r.preview)==r
    end="X5.000000 Y10.000000" if clockwise else "X10.000000 Y15.000000"
    assert end in r.preview.text
    assert "G2 X" not in r.preview.text and "G3 X" not in r.preview.text

def test_reject_arc_without_mode_or_radius_mismatch():
    for src in (nc().replace("G91.1\n",""),nc().replace("X10.000000 Y15.000000","X10.000000 Y16.000000")):
        with pytest.raises(ValueError):
            review_stage(src,surface())

def test_reject_arc_bulge_outside_measured_grid():
    # A 90-degree arc around (10,10) with endpoints near x=13.535534;
    # the center of the arc reaches x=15.
    src=nc().replace("X15.000000 Y10.000000","X13.535534 Y6.464466").replace(
        "X10.000000 Y15.000000 I-5.000000 J0.000000","X13.535534 Y13.535534 I-3.535534 J3.535534")
    with pytest.raises(ValueError,match="outside"):
        linearize_arcs(src,surface(14))

def test_reject_tampered_arc_compensation():
    src=nc()
    s=surface()
    r=review_stage(src,s)
    p=replace(r.preview,text=r.preview.text.replace("F100.000000","F101.000000",1))
    with pytest.raises(ValueError):
        verify_compensation(src,s,p)

def test_mixed_linear_and_arc():
    src=nc().replace("G0 Z2.000000\n(END","G1 X9.000000 Y15.000000 F100.000000\nG0 Z2.000000\n(END")
    r=review_stage(src,surface())
    assert r.original_moves==6 and r.arc_count==1
    assert r.cutting_distance_mm==pytest.approx(1+5*3.141592653589793/2,abs=.002)
