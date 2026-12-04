import re
import pytest
from pcb_studio.domain.autolevel import ScanPlan,plan_grid_counts
from pcb_studio.domain.height_map_file import SavedMap
from pcb_studio.infrastructure.cam.autolevel_compensation import compensate_stage

def snapshot(values=(0.,.1,.2,.3)):
    return SavedMap(ScanPlan(plan_grid_counts(10,20,10,20,2,2),-2,1,5),
        (-377.,-377.,-40.),values,"2026-11-29T23:00:00+00:00")

def source(end="G1 X20.000000 Y20.000000 F100.000000"):
    return "\n".join(["(OFFLINE PREVIEW ONLY - DO NOT RUN ON CNC)","G21","G90","G94",
        "G0 Z1.000000","G0 X10.000000 Y10.000000","G1 Z-0.100000 F20.000000",
        end,"G0 Z1.000000","(END OFFLINE PREVIEW)"])+"\n"

def test_linear_surface_preserves_relative_depth_and_safe_z():
    src=source()
    p=compensate_stage(src,snapshot())
    assert not p.manufacturing_ready
    assert all(l.startswith(";@autolevel ") for l in p.text.splitlines())
    assert ";@autolevel G1 Z-0.100000 F20.000000" in p.text
    assert ";@autolevel G1 X20.000000 Y20.000000 Z0.200000 F100.000000" in p.text
    assert p.text.count("G0 Z1.000000")==2
    assert p.cut_segments==15
    assert p.source_moves==3 and p.output_moves==19
    assert p.z_min==pytest.approx(-.1)
    assert p.z_max==1
    assert p.max_interpolation_error_mm<1e-12
    assert source()==src

def test_bilinear_saddle_chord_error():
    s=snapshot((0.,1.,1.,0.))
    src=source().replace("G0 Z1.000000","G0 Z2.000000")
    p=compensate_stage(src,s)
    h=s.height_map()
    last=(10.,10.,-.1)
    for line in p.text.splitlines():
        if "G1 X" not in line:
            continue
        x,y,z=map(float,re.search(r"X(\S+) Y(\S+) Z(\S+)",line).groups())
        mx,my=(x+last[0])/2,(y+last[1])/2
        assert abs((z+last[2])/2-(h.interpolate(mx,my)-.1))<=.001002
        last=(x,y,z)
    assert p.max_interpolation_error_mm<=.001

@pytest.mark.parametrize("word",["G2 X20.000000 Y20.000000 I1.000000 J0.000000 F100.000000",
    "G1 X21.000000 Y20.000000 F100.000000","G91","M3 S1000",
    "G0 X20.000000 Y20.000000","G1 X10.000000 Y10.000000 F100.000000"])
def test_reject_unsupported_or_outside(word):
    with pytest.raises(ValueError):
        compensate_stage(source(word),snapshot())

def test_grid_cell_boundary_preserved():
    s=SavedMap(ScanPlan(plan_grid_counts(10,20,10,20,3,2),-2,1,5),
        (-377.,-377.,-40.),(0.,.2,0.,0.,.2,0.),"2026-11-29T23:00:00+00:00")
    p=compensate_stage(source(),s)
    assert "X15.000000 Y15.000000 Z0.100000" in p.text

def test_reject_unsafe_height_and_missing_retract():
    with pytest.raises(ValueError,match="safe Z"):
        compensate_stage(source(),snapshot((1.,1.,1.,1.)))
    with pytest.raises(ValueError):
        compensate_stage(source().replace("G0 Z1.000000\n(END","(END"),snapshot())
