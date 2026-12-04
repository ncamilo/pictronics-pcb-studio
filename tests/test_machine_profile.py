from dataclasses import dataclass
import pytest
from pcb_studio.domain.machine_profile import (
    parse_grbl_settings,MachineEnvelope,check_work_bounds,check_double_simulation,
    MASUTER_PRO_NOMINAL_TRAVEL_MM)

# Synthetic data only, not a Masuter Pro firmware dump.
VALUES={20:1,21:1,22:1,23:3,24:25,25:500,26:250,27:1,30:1000,31:0,32:0,
        100:80,101:81,102:400,110:2000,111:1800,112:400,
        120:50,121:40,122:10,130:400,131:390,132:60}


def snapshot(values=VALUES):
    return "$$\n"+"\n".join(f"${k}={v}" for k,v in values.items())+"\nok\n"


def test_profile_and_reference_are_independent():
    p=parse_grbl_settings(snapshot(),"Fixture")
    assert p.name=="Fixture" and p.travel_mm==(400,390,60)
    assert p.travel_mm!=MASUTER_PRO_NOMINAL_TRAVEL_MM
    assert p.axes[1].steps_per_mm==81 and p.max_rates_mm_min==(2000,1800,400)
    assert p.homing_direction_mask==3 and p.homing and p.soft_limits and p.hard_limits
    assert p.spindle_min_rpm==0 and p.spindle_max_rpm==1000
    assert dict(p.settings)==VALUES


@pytest.mark.parametrize("key,value",[(100,0),(111,-1),(132,0),(120,0),(23,8),
                                      (23,1.5),(26,1.2),(20,2),(22,0),(31,2000),
                                      (27,60),(32,-1),(130,float("nan"))])
def test_invalid_settings(key,value):
    with pytest.raises(ValueError):
        parse_grbl_settings(snapshot(VALUES|{key:value}))


@pytest.mark.parametrize("text",[snapshot()+"$100=80",snapshot()+"G0 X0",
                                 snapshot({k:v for k,v in VALUES.items() if k!=132})])
def test_duplicate_invalid_or_missing_setting(text):
    with pytest.raises(ValueError):
        parse_grbl_settings(text)


def test_work_to_machine_bounds_negative_coordinates():
    envelope=MachineEnvelope(parse_grbl_settings(snapshot()),(-400.,-390.,-60.))
    assert envelope.maximum_machine_xyz==(0.,0.,0.)
    b=(0.,0.,-1.6,30.,20.,3.)
    good=check_work_bounds(envelope,b,(-100.,-100.,-20.))
    assert good.within_envelope and good.machine_bounds==(-100.,-100.,-21.6,-70.,-80.,-17.)
    bad=check_work_bounds(envelope,b,(-10.,-10.,-2.))
    assert not bad.within_envelope and len(bad.violations)==3
    assert all(axis in bad.violations[i] for i,axis in enumerate("XYZ"))


def test_touching_bounds_and_no_inferred_origin():
    p=parse_grbl_settings(snapshot())
    envelope=MachineEnvelope(p,(0.,0.,0.))
    assert check_work_bounds(envelope,(0.,0.,0.,400.,390.,60.),(0.,0.,0.)).within_envelope
    assert not check_work_bounds(envelope,(0.,0.,0.,400.,390.,60.),(.000001,0.,0.)).within_envelope
    with pytest.raises(ValueError):
        check_work_bounds(envelope,(1.,0.,0.,0.,1.,1.),(0.,0.,0.))
    with pytest.raises(ValueError):
        check_work_bounds(envelope,(0.,0.,0.,1.,1.,1.),(0.,0.,float("nan")))


def test_double_face_offsets_even_without_animation():
    @dataclass
    class Stage:
        phase:str
        file:str
        bounds:tuple
        moves:object=None
    @dataclass
    class Simulation:
        stages:tuple
    bounds=(0.,0.,-1.6,30.,20.,3.)
    simulation=Simulation((Stage("top_isolation","top",bounds),
                           Stage("bottom_isolation","bottom",bounds),
                           Stage("drilling","drill",bounds),Stage("cutout","cut",bounds)))
    env=MachineEnvelope(parse_grbl_settings(snapshot()),(-400.,-390.,-60.))
    reports=check_double_simulation(simulation,env,top_wco=(-100.,-100.,-20.),
                                  bottom_wco=(-100.,-100.,-2.))
    assert [r.within_envelope for r in reports]==[True,False,False,False]
    assert [r.face for r in reports]==["top","bottom","bottom","bottom"]


def test_profile_file_roundtrip_and_rejection(tmp_path):
    import json
    from pcb_studio.infrastructure.cnc.profile_file import save_profile,load_profile
    path=tmp_path/"machine.json"
    p=save_profile(path,"Fixture",snapshot())
    assert load_profile(path)==(p,snapshot())
    data=json.loads(path.read_text())
    assert set(data)=={"format","schema_version","name","settings","hardware_verified"}
    old=path.read_bytes()
    with pytest.raises(ValueError):
        save_profile(path,"Fixture","$100=0")
    assert path.read_bytes()==old
    data["hardware_verified"]=True
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        load_profile(path)


def test_motion_timing_triangular_trapezoid_and_axis_projection():
    from pcb_studio.domain.motion_timing import segment_timing
    p=parse_grbl_settings(snapshot(VALUES|{110:600,111:300,120:100,121:100}))
    short=segment_timing(p,(0.,0.,0.),(.25,0.,0.))
    assert short.stop_to_stop_seconds==pytest.approx(.1)
    long=segment_timing(p,(0.,0.,0.),(100.,0.,0.),1200)
    assert long.cruise_seconds==pytest.approx(10)
    assert long.stop_to_stop_seconds==pytest.approx(10.1) and long.feed_limited
    diagonal=segment_timing(p,(0.,0.,0.),(10.,10.,0.))
    assert diagonal.cruise_seconds==pytest.approx(2)
    assert diagonal.stop_to_stop_seconds==pytest.approx(2.05)
    assert segment_timing(p,(0.,)*3,(0.,)*3).stop_to_stop_seconds==0


def test_motion_timing_complete_or_unavailable():
    from types import SimpleNamespace as S
    from pcb_studio.domain.motion_timing import estimate_simulation_timing
    p=parse_grbl_settings(snapshot())
    moves=(S(kind="rapid_xy",end=(1.,0.,3.),feed_mm_min=None),
           S(kind="plunge",end=(1.,0.,-1.),feed_mm_min=30.))
    stage=S(initial=(0.,0.,3.),moves=moves,count=2)
    report=estimate_simulation_timing(S(stages=(stage,)),p)
    assert report.segments==2 and report.stop_to_stop_seconds>report.cruise_seconds>8
    stage.moves=None
    with pytest.raises(ValueError,match="memory budget"):
        estimate_simulation_timing(S(stages=(stage,)),p)
