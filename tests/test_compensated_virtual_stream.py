import pytest
from dataclasses import replace
from test_autolevel_compensation import source,snapshot
from test_autolevel_arcs import nc,surface
from test_machine_profile import snapshot as settings
from pcb_studio.domain.machine_profile import parse_grbl_settings,MachineEnvelope
from pcb_studio.infrastructure.cam.autolevel_review import review_stage
from pcb_studio.infrastructure.cam.autolevel_simulation import simulate_review
from pcb_studio.application.compensated_virtual_stream import CompensatedVirtualStream,TERMINAL

def model(src=None,s=None,lower=(-400.,-390.,-60.)):
    s=snapshot() if s is None else s
    return simulate_review(review_stage(source() if src is None else src,s),s,
        MachineEnvelope(parse_grbl_settings(settings()),lower))

def finish(r,limit=100000):
    for _ in range(limit):
        if r.tick() in TERMINAL:
            return
    pytest.fail("Virtual stream did not terminate")

@pytest.mark.parametrize("rx,planner,delay",[(127,15,0),(254,35,5),(64,2,10)])
def test_exact_compensated_virtual_completion(rx,planner,delay):
    sim=model()
    r=CompensatedVirtualStream(sim,rx_capacity=rx,planner_capacity=planner,ack_delay_ticks=delay)
    for _ in range(30):
        r.tick(execute=False)
    assert r.completed==0
    assert r.stream.acknowledged>0
    finish(r)
    assert r.state=="complete" and r.completed==len(sim.moves)
    assert r.stream.acknowledged==r.stream.sent==len(sim.moves)+3
    assert r.emulator.position==sim.moves[-1].end
    assert r.emulator.max_rx_used<=rx and r.emulator.overflow_count==0

def test_arc_compensated_hold_resume():
    r=CompensatedVirtualStream(model(nc(),surface()))
    for _ in range(6):
        r.tick()
    r.hold()
    before=r.completed,r.emulator.position,r.stream.sent
    for _ in range(30):
        assert r.tick()=="held"
    assert (r.completed,r.emulator.position,r.stream.sent)==before
    r.resume()
    finish(r)
    assert r.state=="complete"

@pytest.mark.parametrize("fault",["alarm","disconnect","ack","abort"])
def test_faults_are_terminal_without_automatic_replay(fault):
    r=CompensatedVirtualStream(model(),timeout_ticks=5)
    r.tick(execute=False)
    if fault=="ack":
        r.emulator.suppress_ack=True
    elif fault=="abort":
        r.cancel()
    else:
        getattr(r.emulator,fault)()
    finish(r)
    assert r.state==("cancelled" if fault=="abort" else "failed")
    before=r.stream.sent
    r.resume()
    assert r.tick() in ("failed","cancelled") and r.stream.sent==before

def test_reject_outside_bounds_and_detect_wrong_endpoint():
    with pytest.raises(ValueError,match="Within-envelope"):
        CompensatedVirtualStream(model(lower=(-100.,-100.,-20.)))
    r=CompensatedVirtualStream(model())
    while not r.emulator.planner:
        r.tick(execute=False)
    r.emulator.planner[0]=(99.,99.,99.)
    assert r.tick()=="failed"
    assert "XYZ differs" in r.error

def test_too_small_window_fails_closed():
    r=CompensatedVirtualStream(model(),rx_capacity=8)
    finish(r)
    assert r.state=="failed" and r.emulator.overflow_count==0
