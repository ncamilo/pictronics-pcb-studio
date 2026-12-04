"""Fake serial tests for bounded contact, readback and retract."""
import pytest
from pcb_studio.infrastructure.cnc.grbl_probe import plan_probe,supervised_probe,parse_contact
from pcb_studio.infrastructure.cnc.grbl_jog import envelope_from_home
from pcb_studio.infrastructure.cnc.grbl_monitor import QuerySession
from test_grbl_jog import SETTINGS,HOME,MODAL
from test_grbl_inspector import FakePort

START=(-377.,-377.,-10.)
IDLE=b"<Idle|MPos:-377,-377,-10|Bf:35,254|FS:0,0>\n"
TOUCH=b"<Idle|MPos:-377,-377,-10.5|Bf:35,254|FS:0,0|Pn:P>\n"
RUN=b"<Run|MPos:-377,-377,-10.25|Bf:34,254|FS:30,0>\n"
PRB=b"[PRB:-377,-377,-10.5:1]\n"
CMD=b"G38.3 G90 G21 Z-1.000 F10\n"
BACK=b"G53 G90 G21 G1 Z-10.000 F30\n"

def report(prb=b"[PRB:0,0,0:0]\n"):
    return (b"[G54:-377,-377,-10]\n"+b"".join(f"[G{i}:0,0,0]\n".encode() for i in range(55,60))
            +b"[G92:0,0,0]\n[TLO:0]\n"+prb+b"ok\n")

def setup(*,reply=PRB+b"ok\n",pre=IDLE,touch=TOUCH,back=IDLE,after=PRB):
    rows=[(b"?",IDLE),(b"?",IDLE),(b"$G\n",MODAL),(b"?",IDLE),
          (b"?",IDLE),(b"$#\n",report()),(b"?",IDLE),(b"?",pre),(CMD,reply)]
    if reply==PRB+b"ok\n":
        rows.extend([(b"?",touch)])
        if touch==TOUCH:
            rows.extend([(BACK,b"ok\n"),(b"?",RUN),(b"?",back)])
            if back==IDLE:
                rows.extend([(b"?",IDLE),(b"$#\n",report(after)),(b"?",IDLE),(b"?",IDLE)])
    p=FakePort(rows)
    s=QuerySession("COM5",opener=lambda _:p,clock=lambda:p.time,settle=lambda _:None)
    s.open()
    s.settings=SETTINGS
    s.capacities=(35,254)
    e=envelope_from_home(SETTINGS,HOME)
    return p,s,e,plan_probe(e,START,1.,1.5)

def test_probe_contact_and_return_no_offset_write():
    p,s,e,v=setup()
    r=supervised_probe(s,e,v,authorized=True,abort_requested=lambda:False)
    assert r.contact==(-377.,-377.,-10.5)
    assert r.surface_z==-12. and r.reading.status.mpos==START
    assert r.g54_before==(-377.,-377.,-10.)
    assert [x for x in p.sent if x.startswith(b"G")]==[CMD,BACK]
    s.close()

@pytest.mark.parametrize("distance,thickness",[(2,1),(0,0),(1,-1),(1,float("nan"))])
def test_invalid_plan(distance,thickness):
    e=envelope_from_home(SETTINGS,HOME)
    with pytest.raises(ValueError):
        plan_probe(e,START,distance,thickness)

def test_active_input_blocks_probe():
    p,s,e,v=setup(pre=IDLE.replace(b">",b"|Pn:P>"))
    with pytest.raises(ValueError,match="active"):
        supervised_probe(s,e,v,authorized=True,abort_requested=lambda:False)
    assert CMD not in p.sent
    s.close()

@pytest.mark.parametrize("reply",[b"ok\n",b""])
def test_no_contact_never_retracts_or_writes_offsets(reply):
    p,s,e,v=setup(reply=reply)
    p.replies.append((b"\x18",b""))
    with pytest.raises((ValueError,TimeoutError)):
        supervised_probe(s,e,v,authorized=True,abort_requested=lambda:False)
    assert p.closed and BACK not in p.sent and p.sent[-1]==b"\x18"

def test_probe_readback_mismatch_invalidates():
    p,s,e,v=setup(after=b"[PRB:-377,-377,-10.4:1]\n")
    # Failure happens before the final poll, so replace that unused reply.
    p.replies.pop()
    p.replies.append((b"\x18",b""))
    with pytest.raises(ValueError,match="readback"):
        supervised_probe(s,e,v,authorized=True,abort_requested=lambda:False)
    assert p.closed

def test_cancel_during_probe():
    p,s,e,v=setup(reply=b"")
    p.replies.append((b"\x18",b""))
    with pytest.raises(ValueError,match="cancelled"):
        supervised_probe(s,e,v,authorized=True,abort_requested=lambda:CMD in p.sent)
    assert p.closed and BACK not in p.sent

def test_no_authorization():
    p,s,e,v=setup()
    with pytest.raises(ValueError,match="authorization"):
        supervised_probe(s,e,v,authorized=False,abort_requested=lambda:False)
    assert p.sent==[b"?"]
    s.close()


def test_contact_outside_requested_segment_never_retracts():
    p,s,e,v=setup(reply=b"[PRB:-377,-377,-11.5:1]\nok\n")
    p.replies.append((b"\x18",b""))
    with pytest.raises(ValueError,match="outside requested segment"):
        supervised_probe(s,e,v,authorized=True,abort_requested=lambda:False)
    assert p.closed and BACK not in p.sent

def test_probe_still_active_after_retract_fails():
    p,s,e,v=setup(back=IDLE.replace(b">",b"|Pn:P>"))
    p.replies.append((b"\x18",b""))
    with pytest.raises(ValueError,match="released probe"):
        supervised_probe(s,e,v,authorized=True,abort_requested=lambda:False)
    assert p.closed and BACK in p.sent


@pytest.mark.parametrize("alarm",[b"ALARM:4\n",b"ALARM:5\n"])
def test_probe_alarm_keeps_port_open_without_reset(alarm):
    from pcb_studio.infrastructure.cnc.grbl_probe import ProbeAlarm
    p,s,e,v=setup(reply=alarm)
    with pytest.raises(ProbeAlarm):
        supervised_probe(s,e,v,authorized=True,abort_requested=lambda:False)
    assert not p.closed and s.settings is None and s.latest is None
    assert s.notices==(alarm.decode().strip(),)
    assert p.sent[-1]==CMD and BACK not in p.sent and b"\x18" not in p.sent
    s.close()

def test_g383_no_contact_endpoint_is_not_success():
    from pcb_studio.infrastructure.cnc.grbl_probe import NoContact
    prb=b"[PRB:-377,-377,-11:0]\n"
    end=IDLE.replace(b"-10|",b"-11|")
    p,s,e,v=setup(reply=prb+b"ok\n")
    p.replies.extend([(b"?",end),(b"?",end),(b"$#\n",report(prb)),(b"?",end),(b"?",end)])
    result=supervised_probe(s,e,v,authorized=True,abort_requested=lambda:False)
    assert isinstance(result,NoContact) and result.endpoint==(-377.,-377.,-11.)
    assert not p.closed and BACK not in p.sent and b"\x18" not in p.sent
    s.close()


def test_scan_probe_uses_absolute_work_depth_and_independent_retract_feed():
    from pcb_studio.domain.autolevel import ScanPlan,plan_grid_counts
    from pcb_studio.infrastructure.cnc.grbl_probe import ProbePlan
    start=(-377.,-377.,-8.)
    idle=b"<Idle|MPos:-377,-377,-8|Bf:35,254|FS:0,0>\n"
    touch=b"<Idle|MPos:-377,-377,-10.010|Bf:35,254|FS:0,0|Pn:P>\n"
    prb=b"[PRB:-377,-377,-10:1]\n"
    cmd=b"G38.3 G90 G21 Z-2.000 F5\n"
    back=b"G53 G90 G21 G1 Z-8.000 F300\n"
    p=FakePort([(b"?",idle),(b"?",idle),(b"$G\n",MODAL),(b"?",idle),
                (b"?",idle),(b"$#\n",report()),(b"?",idle),(b"?",idle),
                (cmd,prb+b"ok\n"),(b"?",touch),(back,b"ok\n"),(b"?",idle),
                (b"?",idle),(b"$#\n",report(prb)),(b"?",idle),(b"?",idle)])
    s=QuerySession("COM5",opener=lambda _:p,clock=lambda:p.time,settle=lambda _:None)
    s.open()
    s.settings=SETTINGS
    s.capacities=(35,254)
    e=envelope_from_home(SETTINGS,HOME)
    scan=ScanPlan(plan_grid_counts(0,160,0,150,10,10),-2,2,5,1000,300)
    r=supervised_probe(s,e,ProbePlan(start,(-377.,-377.,-12.),0.),
                       authorized=True,abort_requested=lambda:False,scan_plan=scan,
                       expected_g54=(-377.,-377.,-10.))
    assert r.contact==(-377.,-377.,-10.) and r.reading.status.mpos==start
    assert [x for x in p.sent if x.startswith(b"G")]==[cmd,back]
    s.close()


def test_watchdog_expiration_during_serial_probe_aborts_without_retract():
    p,s,e,v=setup(reply=b"")
    p.replies.append((b"\x18",b""))
    started=None
    def watchdog():
        nonlocal started
        if CMD in p.sent:
            if started is None:
                started=p.time
            if p.time-started>=.3:
                raise ValueError("Autolevel point timeout exceeded")
        return False
    with pytest.raises(ValueError,match="point timeout"):
        supervised_probe(s,e,v,authorized=True,abort_requested=watchdog)
    assert p.closed and p.sent[-1]==b"\x18" and BACK not in p.sent


@pytest.mark.parametrize("early",[False,True])
def test_guarded_approach_serial_stops_at_safe_z_or_retracts_on_early_contact(early):
    from pcb_studio.domain.autolevel import ScanPlan,plan_grid_counts
    from pcb_studio.infrastructure.cnc.grbl_probe import ProbePlan,ProbeResult,NoContact
    high=b"<Idle|MPos:-377,-377,-5|Bf:35,254|FS:0,0>\n"
    safe=b"<Idle|MPos:-377,-377,-8|Bf:35,254|FS:0,0>\n"
    touch=b"<Idle|MPos:-377,-377,-6.01|Bf:35,254|FS:0,0|Pn:P>\n"
    prb=b"[PRB:-377,-377,-6:1]\n" if early else b"[PRB:-377,-377,-8:0]\n"
    cmd=b"G38.3 G90 G21 Z2.000 F5\n"
    back=b"G53 G90 G21 G1 Z-5.000 F300\n"
    rows=[(b"?",high),(b"?",high),(b"$G\n",MODAL),(b"?",high),
          (b"?",high),(b"$#\n",report()),(b"?",high),(b"?",high),(cmd,prb+b"ok\n")]
    if early:
        rows.extend([(b"?",touch),(back,b"ok\n"),(b"?",high)])
    else:
        rows.append((b"?",safe))
    final=high if early else safe
    rows.extend([(b"?",final),(b"$#\n",report(prb)),(b"?",final),(b"?",final)])
    p=FakePort(rows)
    s=QuerySession("COM5",opener=lambda _:p,clock=lambda:p.time,settle=lambda _:None)
    s.open()
    s.settings=SETTINGS
    s.capacities=(35,254)
    e=envelope_from_home(SETTINGS,HOME)
    scan=ScanPlan(plan_grid_counts(0,20,0,20,3,3),-2,2,5,1000,300)
    result=supervised_probe(s,e,ProbePlan((-377.,-377.,-5.),(-377.,-377.,-8.),0.),
        authorized=True,abort_requested=lambda:False,scan_plan=scan,
        expected_g54=(-377.,-377.,-10.),approach=True)
    assert isinstance(result,ProbeResult if early else NoContact)
    assert result.reading.status.mpos==(-377.,-377.,-5. if early else -8.)
    assert [x for x in p.sent if x.startswith(b"G")]==([cmd,back] if early else [cmd])
    assert not p.closed
    s.close()
