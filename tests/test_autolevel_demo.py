"""Exercise the exact bundled Windows demo, including its offline-only provenance."""
from pathlib import Path
from dataclasses import replace
import pytest
from pcb_studio.domain.height_map_file import load_map,save_map
from pcb_studio.domain.machine_profile import MachineEnvelope,parse_grbl_settings
from pcb_studio.infrastructure.cnc.profile_file import load_profile
from pcb_studio.infrastructure.cam.autolevel_review import review_stage
from pcb_studio.infrastructure.cam.autolevel_simulation import simulate_review
from pcb_studio.application.compensated_virtual_stream import CompensatedVirtualStream
from pcb_studio.infrastructure.cnc.dry_run_plan import build_plan,save_plan,load_plan
from pcb_studio.infrastructure.cnc.dry_run_preflight import make_request,save_request,load_request,check_live_preflight
from pcb_studio.infrastructure.cnc.grbl_dry_run import run_dry_xy

ROOT=Path(__file__).resolve().parents[1]/"examples"/"autolevel_demo"

def test_bundled_demo_complete_offline_and_physical_rejection(tmp_path):
    s=load_map(ROOT/"demo-height-map.json")
    assert s.synthetic and s.plan.grid.count==25
    path=tmp_path/"map.json"
    save_map(path,s)
    assert load_map(path)==s
    profile,settings=load_profile(ROOT/"demo-machine-profile.json")
    env=MachineEnvelope(profile,(-380.,-380.,-50.))
    r=review_stage((ROOT/"demo-isolation.preview.nc").read_text(encoding="ascii"),s)
    assert r.arc_count==1 and r.max_arc_xy_error_mm<=.001
    sim=simulate_review(r,s,env)
    assert sim.limit_report.within_envelope
    runner=CompensatedVirtualStream(sim,rx_capacity=127,planner_capacity=15,ack_delay_ticks=5)
    for _ in range(100000):
        if runner.tick() in ("complete","failed","cancelled"):
            break
    assert runner.state=="complete" and runner.completed==len(sim.moves)
    assert runner.emulator.overflow_count==0
    request=make_request(r,s,sim,env)
    plan=build_plan(r,s,sim,env)
    assert request.synthetic and plan.request.synthetic
    rp=tmp_path/"request.json"
    pp=tmp_path/"plan.json"
    save_request(rp,request)
    save_plan(pp,plan)
    assert load_request(rp)==request and load_plan(pp)==plan
    class NeverMove:
        port=object()
        def __getattr__(self,name):
            pytest.fail("Synthetic preflight attempted session access: "+name)
    live=MachineEnvelope(parse_grbl_settings(settings),env.minimum_machine_xyz)
    with pytest.raises(ValueError,match="Synthetic demo"):
        check_live_preflight(NeverMove(),live,request)
    with pytest.raises(ValueError,match="Synthetic demo"):
        run_dry_xy(NeverMove(),live,plan,authorized=True,abort_requested=lambda:False)
