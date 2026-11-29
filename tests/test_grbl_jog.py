"""Fake transport tests for single-increment Jog; never opens physical serial."""
import pytest
from pcb_studio.infrastructure.cnc import grbl_jog as j
from pcb_studio.infrastructure.cnc.grbl_monitor import QuerySession
from test_grbl_inspector import FakePort
from test_machine_profile import snapshot,VALUES

SETTINGS=snapshot(VALUES|{13:0,20:0,23:3,27:3,130:380,131:380,132:50,110:2000,
                         111:2000,112:500,120:300,121:300,122:30,102:1600})
HOME=(-377.,-377.,-3.)
IDLE=b"<Idle|MPos:-377,-377,-3|Bf:35,254|FS:0,0>\n"
TARGET=b"<Idle|MPos:-376.9,-377,-3|Bf:35,254|FS:0,0>\n"
JOG=b"<Jog|MPos:-376.95,-377,-3|Bf:34,254|FS:60,0>\n"
MODAL=b"[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]\nok\n"
CMD=b"$J=G91 G21 X0.100 F60\n"

def fixture(reply=b"ok\n",statuses=(JOG,TARGET),modal=MODAL,pre=IDLE):
    rows=[(b"?",IDLE),(b"?",IDLE),(b"$G\n",modal),(b"?",IDLE),(b"?",pre),(CMD,reply)]
    rows.extend((b"?",s) for s in statuses)
    p=FakePort(rows)
    s=QuerySession("COM5",opener=lambda _:p,clock=lambda:p.time,settle=lambda _:None)
    s.open()
    s.settings=SETTINGS
    s.capacities=(35,254)
    e=j.envelope_from_home(SETTINGS,HOME)
    return p,s,e,j.make_preview(e,HOME,"X",.1)

def run(s,e,preview,abort=lambda:False,authorized=True):
    return j.supervised_jog(s,e,preview,authorized=authorized,abort_requested=abort)

def test_single_jog_waits_for_idle_target():
    p,s,e,preview=fixture()
    result=run(s,e,preview)
    assert result.status.mpos==(-376.9,-377.,-3.)
    assert p.sent[-3:]==[CMD,b"?",b"?"] and not p.closed
    s.close()

def test_jog_rejects_wrong_home_and_units():
    with pytest.raises(ValueError,match="negative machine envelope"):
        j.envelope_from_home(SETTINGS,(0.,0.,0.))
    with pytest.raises(ValueError,match="mm status"):
        j.envelope_from_home(SETTINGS.replace("$13=0","$13=1"),HOME)

@pytest.mark.parametrize("delta",[0,2,100])
def test_only_small_increments(delta):
    e=j.envelope_from_home(SETTINGS,HOME)
    with pytest.raises(ValueError):
        j.make_preview(e,HOME,"X",delta)

def test_no_authorization():
    p,s,e,v=fixture()
    with pytest.raises(ValueError,match="authorization"):
        run(s,e,v,authorized=False)
    assert p.sent==[b"?"]
    s.close()

@pytest.mark.parametrize("pre",[b"<Idle|MPos:-376,-377,-3|Bf:35,254|FS:0,0>\n",
    b"<Idle|MPos:-377,-377,-3|Bf:34,254|FS:0,0>\n",
    b"<Idle|MPos:-377,-377,-3|Bf:35,254|FS:0,0|Pn:X>\n"])
def test_fresh_position_and_buffers_required(pre):
    p,s,e,v=fixture(pre=pre)
    with pytest.raises(ValueError,match="changed"):
        run(s,e,v)
    assert CMD not in p.sent
    s.close()

@pytest.mark.parametrize("reply,statuses",[(b"error:15\n",()),(b"",()),
    (b"ok\n",(IDLE,)),(b"ok\n",(b"<Alarm|MPos:-377,-377,-3>\n",))])
def test_fault_invalidates_session_and_attempts_abort(reply,statuses):
    p,s,e,v=fixture(reply,statuses)
    p.replies.extend([(b"\x85",b""),(b"\x18",b"")])
    with pytest.raises((ValueError,TimeoutError)):
        run(s,e,v)
    assert p.closed and p.sent[-2:]==[b"\x85",b"\x18"]

def test_cancel_after_send():
    p,s,e,v=fixture(b"",())
    p.replies.extend([(b"\x85",b""),(b"\x18",b"")])
    with pytest.raises(ValueError,match="cancelled"):
        run(s,e,v,abort=lambda:CMD in p.sent)
    assert p.closed and p.sent[-2:]==[b"\x85",b"\x18"]


@pytest.mark.parametrize("axis,delta,rate",[("X",5,300),("Y",10,300),("Z",-10,120)])
def test_coarse_jog_preview(axis,delta,rate):
    e=j.envelope_from_home(SETTINGS,HOME)
    v=j.make_preview(e,HOME,axis,delta)
    assert v.feed_mm_min==rate
    assert v.target["XYZ".index(axis)]==HOME["XYZ".index(axis)]+delta

def test_coarse_jog_respects_nominal_bounds():
    e=j.envelope_from_home(SETTINGS,HOME)
    with pytest.raises(ValueError):
        j.make_preview(e,HOME,"X",-5)


def test_scan_travel_uses_independent_feed_and_waits_for_target():
    from pcb_studio.domain.jog_preview import preview_jog
    cmd=b"$J=G91 G21 X17.778 F1000\n"
    end=b"<Idle|MPos:-359.225,-377,-3|Bf:35,254|FS:0,0>\n"
    p=FakePort([(b"?",IDLE),(b"?",IDLE),(b"$G\n",MODAL),(b"?",IDLE),
                (b"?",IDLE),(cmd,b"ok\n"),(b"?",end)])
    s=QuerySession("COM5",opener=lambda _:p,clock=lambda:p.time,settle=lambda _:None)
    s.open()
    s.settings=SETTINGS
    s.capacities=(35,254)
    e=j.envelope_from_home(SETTINGS,HOME)
    v=preview_jog(e,HOME,"X",17.778,1000,margin_mm=1)
    assert j.supervised_jog(s,e,v,authorized=True,abort_requested=lambda:False,
                           scan_travel=True).status.mpos==(-359.225,-377.,-3.)
    assert p.sent[-2:]==[cmd,b"?"]
    s.close()


def test_watchdog_expiration_during_serial_jog_aborts():
    p,s,e,v=fixture(b"",())
    p.replies.extend([(b"\x85",b""),(b"\x18",b"")])
    started=None
    def watchdog():
        nonlocal started
        if CMD in p.sent:
            if started is None:
                started=p.time
            if p.time-started>=.3:
                raise ValueError("Autolevel total timeout exceeded")
        return False
    with pytest.raises(ValueError,match="total timeout"):
        run(s,e,v,abort=watchdog)
    assert p.closed and p.sent[-2:]==[b"\x85",b"\x18"]
