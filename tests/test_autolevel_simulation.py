import pytest
from test_autolevel_compensation import source,snapshot
from test_machine_profile import snapshot as settings,VALUES
from pcb_studio.domain.machine_profile import parse_grbl_settings,MachineEnvelope
from pcb_studio.infrastructure.cam.autolevel_review import review_stage
from pcb_studio.infrastructure.cam.autolevel_simulation import simulate_review

def test_full_xyz_playback_and_bounds():
    s=snapshot()
    r=review_stage(source(),s)
    env=MachineEnvelope(parse_grbl_settings(settings()),(-400.,-390.,-60.))
    m=simulate_review(r,s,env)
    assert len(m.moves)==r.preview.output_moves-2
    assert m.moves[0].kind=="plunge" and m.moves[-1].kind=="retract"
    assert m.position(0)[0]==(10.,10.,1.)
    assert m.position(m.cruise_seconds)[0]==(20.,20.,1.)
    assert m.position(m.moves[0].end_s/2)[0]==pytest.approx((10.,10.,.45))
    assert m.limit_report.within_envelope
    assert m.limit_report.machine_bounds==pytest.approx((-367.,-367.,-40.1,-357.,-357.,-39.))
    assert m.stop_to_stop_seconds>=m.cruise_seconds>0
    assert m.max_requested_rates[2]==pytest.approx(20.)
    assert m.limited_moves==0

def test_rate_cap_and_outside_bounds():
    s=snapshot()
    r=review_stage(source(),s)
    p=parse_grbl_settings(settings(VALUES|{110:10,111:10,112:5}))
    m=simulate_review(r,s,MachineEnvelope(p,(-100.,-100.,-20.)))
    assert not m.limit_report.within_envelope
    assert m.limited_moves>0
    assert all(a<=b+1e-8 for a,b in zip(m.max_nominal_rates,p.max_rates_mm_min))

def test_full_playback_includes_rapid_between_passes():
    src=source().replace("(END OFFLINE PREVIEW)",
        "G0 X10.000000 Y10.000000\nG1 Z-0.200000 F20.000000\n"
        "G1 X20.000000 Y20.000000 F100.000000\nG0 Z1.000000\n(END OFFLINE PREVIEW)")
    s=snapshot()
    r=review_stage(src,s)
    m=simulate_review(r,s,MachineEnvelope(parse_grbl_settings(settings()),(-400.,-390.,-60.)))
    rapid=next(v for v in m.moves if v.kind=="rapid XY")
    assert rapid.start[2]==rapid.end[2]==1
    assert m.position((rapid.start_s+rapid.end_s)/2)[0]==pytest.approx((15.,15.,1.))
