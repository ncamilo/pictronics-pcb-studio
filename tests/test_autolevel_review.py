from dataclasses import replace
import pytest
from test_autolevel_compensation import source,snapshot
from pcb_studio.infrastructure.cam.autolevel_review import review_stage,verify_compensation
from pcb_studio.infrastructure.cam.autolevel_compensation import compensate_stage

def test_comparison_profile_reads_all_serialized_moves():
    r=review_stage(source(),snapshot())
    assert len(r.profile)==15
    assert r.cutting_distance_mm==pytest.approx(2**.5*10)
    assert r.profile[0].start_z==pytest.approx(-.1)
    assert r.profile[-1].end_z==pytest.approx(.2)
    assert r.profile[0].start_xy==(10.,10.)
    assert r.profile[-1].end_xy==(20.,20.)
    assert all(s.original_z==-.1 for s in r.profile)
    assert r.max_depth_error_mm<.000002
    assert r.min_correction_mm==pytest.approx(0)
    assert r.max_correction_mm==pytest.approx(.3)

@pytest.mark.parametrize("old,new",[
    ("Z0.200000 F100","Z0.210000 F100"),
    ("X20.000000 Y20.000000","X19.900000 Y20.000000"),
    ("F100.000000","F200.000000"),
    (";@autolevel G0 Z1.000000\n;@autolevel END",";@autolevel END")])
def test_readback_rejects_tampering(old,new):
    p=compensate_stage(source(),snapshot())
    changed=p.text.replace(old,new)
    assert changed!=p.text
    with pytest.raises(ValueError):
        verify_compensation(source(),snapshot(),replace(p,text=changed))

def test_nonplanar_surface_serialized_error():
    src=source().replace("G0 Z1.000000","G0 Z2.000000")
    r=review_stage(src,snapshot((0.,1.,1.,0.)))
    assert 0<r.max_depth_error_mm<=.001002

def test_multi_pass_no_false_profile_connection():
    src=source().replace("(END OFFLINE PREVIEW)",
        "G0 X10.000000 Y10.000000\nG1 Z-0.200000 F20.000000\n"
        "G1 X20.000000 Y20.000000 F100.000000\nG0 Z1.000000\n(END OFFLINE PREVIEW)")
    r=review_stage(src,snapshot())
    assert len(r.profile)==30
    assert r.profile[14].end_z==pytest.approx(.2)
    assert r.profile[15].start_z==pytest.approx(-.2)
    assert r.profile[15].original_z==-.2
