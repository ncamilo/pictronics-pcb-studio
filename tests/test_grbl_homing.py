"""Fake serial tests: no physical CNC access."""
import pytest
from pcb_studio.infrastructure.cnc.grbl_homing import supervised_home
from pcb_studio.infrastructure.cnc.grbl_monitor import QuerySession
from test_grbl_inspector import FakePort,SETTINGS

ALARM=b"<Alarm|MPos:0,0,0|Bf:35,254|FS:0,0>\n"
IDLE=b"<Idle|MPos:-3,-3,-3|Bf:35,254|FS:0,0>\n"
BUILD=b"[VER:1.1h.20201218:]\n[OPT:V,35,254]\nok\n"
MODAL=b"[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]\nok\n"
STARTUP=b"$N0=\n$N1=\nok\n"

def setup(*,startup=STARTUP,reply=b"ok\n",after=IDLE):
    rows=[(b"?",ALARM),(b"?",ALARM)]
    for cmd,data in ((b"$I\n",BUILD),(b"$$\n",SETTINGS),(b"$G\n",MODAL),(b"$N\n",startup)):
        rows.extend([(b"?",ALARM),(cmd,data),(b"?",ALARM)])
    rows.extend([(b"?",ALARM),(b"$H\n",reply)])
    if reply==b"ok\n":
        rows.append((b"?",after))
        if after!=IDLE:
            rows.append((b"\x18",b""))
    else:
        rows.append((b"\x18",b""))
    p=FakePort(rows)
    s=QuerySession("COM5",opener=lambda _:p,clock=lambda:p.time,settle=lambda _:None)
    s.open()
    return p,s

def test_supervised_homing_waits_for_ack_then_idle():
    p,s=setup()
    result=supervised_home(s,authorized=True,abort_requested=lambda:False)
    assert result.status.state=="Idle" and result.status.mpos==(-3.,-3.,-3.)
    assert p.sent[-2:]==[b"$H\n",b"?"] and not p.closed
    assert p.sent.count(b"$H\n")==1 and b"\x18" not in p.sent
    s.close()

def test_no_authorization_no_motion():
    p,s=setup()
    with pytest.raises(ValueError,match="authorization"):
        supervised_home(s,authorized=False,abort_requested=lambda:False)
    assert p.sent==[b"?"]
    s.close()

def test_nonempty_startup_rejected_before_motion():
    p,s=setup(startup=b"$N0=G0 X1\n$N1=\nok\n")
    with pytest.raises(ValueError,match="startup"):
        supervised_home(s,authorized=True,abort_requested=lambda:False)
    assert b"$H\n" not in p.sent and b"\x18" not in p.sent
    s.close()

@pytest.mark.parametrize("reply",[b"ALARM:9\n",b"error:5\n",b"",b"Grbl 1.1h\n"])
def test_failure_after_motion_attempt_aborts_and_closes(reply):
    p,s=setup(reply=reply)
    with pytest.raises((ValueError,TimeoutError)):
        supervised_home(s,authorized=True,abort_requested=lambda:False,timeout=.5)
    assert p.sent[-2:]==[b"$H\n",b"\x18"] and p.closed

def test_ack_not_enough():
    p,s=setup(after=ALARM)
    with pytest.raises(ValueError,match="clean Idle"):
        supervised_home(s,authorized=True,abort_requested=lambda:False)
    assert p.sent[-1]==b"\x18" and p.closed

def test_abort_while_waiting():
    p,s=setup(reply=b"")
    with pytest.raises(ValueError,match="cancelled"):
        supervised_home(s,authorized=True,abort_requested=lambda:b"$H\n" in p.sent)
    assert p.sent[-1]==b"\x18" and p.closed
