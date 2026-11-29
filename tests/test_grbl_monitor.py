"""Persistent read-only session tested with fake serial, not physical hardware."""
import pytest
from pcb_studio.infrastructure.cnc import grbl_monitor as m
from test_grbl_inspector import FakePort,SETTINGS

ALARM=b"<Alarm|MPos:0.000,0.000,0.000|Bf:35,254|FS:0,0>\n"
BUILD=b"[VER:1.1h.20201218:]\n[OPT:V,35,254]\nok\n"

def session(p,logs=None):
    return m.QuerySession("COM5",opener=lambda _:p,clock=lambda:p.time,
                          settle=lambda _:None,log=None if logs is None else logs.append)

def test_session_reads_multiple_queries_without_reopening():
    p=FakePort([(b"?",ALARM),(b"?",ALARM),(b"$I\n",BUILD),(b"?",ALARM),
                (b"?",ALARM),(b"$$\n",SETTINGS),(b"?",ALARM),(b"?",ALARM)])
    logs=[]
    s=session(p,logs)
    r=s.open()
    assert (r.planner_free,r.rx_free,r.feed,r.rpm)==(35,254,0.,0.)
    assert s.query("$I")[0]=="[VER:1.1h.20201218:]"
    assert s.capacities==(35,254)
    assert s.query("$$") and s.settings.startswith("$20=")
    assert s.poll().status.state=="Alarm" and not p.closed
    assert "TX: $$" in logs
    s.close()
    assert p.closed and s.latest is None and s.capacities is None

@pytest.mark.parametrize("command",["$H","$X","G0 X1","M3","$20=1","$$\nG0 X0","!","~","\x18"])
def test_reject_nonquery(command):
    p=FakePort([(b"?",ALARM)])
    s=session(p)
    s.open()
    with pytest.raises(ValueError,match="Only query"):
        s.query(command)
    assert p.sent==[b"?"]
    s.close()

def test_poll_timeout_closes_and_never_reconnects():
    p=FakePort([(b"?",ALARM),(b"?",b"")])
    s=session(p)
    s.open()
    with pytest.raises(TimeoutError):
        s.poll()
    assert p.closed and s.port is None
    with pytest.raises(ValueError,match="not connected"):
        s.poll()

def test_query_error_closes():
    p=FakePort([(b"?",ALARM),(b"?",ALARM),(b"$I\n",b"error:9\n")])
    s=session(p)
    s.open()
    with pytest.raises(ValueError,match="error:9"):
        s.query("$I")
    assert p.closed

def test_busy_controller_does_not_receive_line_query():
    p=FakePort([(b"?",ALARM),(b"?",b"<Run|MPos:0,0,0>\n")])
    s=session(p)
    s.open()
    with pytest.raises(ValueError,match="requires Idle or Alarm"):
        s.query("$$")
    assert p.sent==[b"?",b"?"]
    s.close()

@pytest.mark.parametrize("raw",["<Idle|MPos:0,0,0|Bf:35,-1>","<Idle|MPos:0,0,0|FS:nan,0>",
                                "<Idle|MPos:0,0,0|Bf:35,254|Bf:0,0>"])
def test_invalid_telemetry(raw):
    with pytest.raises(ValueError):
        m.parse_reading(raw)

def test_missing_fields_are_unknown():
    r=m.parse_reading("<Idle|MPos:0,0,0>")
    assert r.planner_free is None and r.rx_free is None and r.rpm is None
    assert r.status.wco is None and r.status.wpos is None
    assert m.reported_capacities(("[OPT:V,35,254]",))==(35,254)
    assert m.reported_capacities(("[OPT:V,-1,254]",)) is None


def test_sampled_input_diagnostics_tracks_observation_and_release():
    d=m.InputDiagnostics()
    assert all(d.state(p)=="unknown" for p in "XYZP")
    d.update(m.parse_reading("<Alarm|MPos:0,0,0>"))
    assert all(d.state(p)=="not observed" for p in "XYZP")
    d.update(m.parse_reading("<Alarm|MPos:0,0,0|Pn:ZPX>"))
    assert [d.state(p) for p in "XYZP"]==["active","not observed","active","active"]
    assert not d.completed("X")
    d.update(m.parse_reading("<Alarm|MPos:0,0,0|Pn:Y>"))
    assert [d.state(p) for p in "XYZP"]==["not active","active","not active","not active"]
    assert d.completed("X") and d.completed("P") and not d.completed("Y")
    d.update(m.parse_reading("<Alarm|MPos:0,0,0>"))
    assert all(d.completed(p) for p in "XYZP")
    d.reset()
    assert all(d.state(p)=="unknown" and not d.completed(p) for p in "XYZP")


def test_coordinate_display_retains_intermittent_wco_only_for_same_state():
    tracker=m.CoordinateTracker()
    a=tracker.update(m.parse_reading("<Idle|MPos:-377,-377,-3|WCO:3,0,-10.731>").status)
    assert a.wpos==pytest.approx((-380,-377,7.731)) and a.wpos_derived and not a.wco_cached
    b=tracker.update(m.parse_reading("<Idle|MPos:-376,-377,-3>").status)
    assert b.wco_cached and b.wpos==pytest.approx((-379,-377,7.731))
    c=tracker.update(m.parse_reading("<Idle|MPos:-376,-377,-3|WCO:0,0,0>").status)
    assert c.wpos==c.mpos and not c.wco_cached
    a=tracker.update(m.parse_reading("<Alarm|MPos:0,0,0>").status)
    assert a.wco is None and a.wpos is None
    tracker.update(m.parse_reading("<Idle|WPos:1,2,3|WCO:4,5,6>").status)
    a=tracker.update(m.parse_reading("<Idle|WPos:2,3,4>").status)
    assert a.mpos==(6,8,10) and a.mpos_derived and a.wco_cached
    tracker.reset()
    a=tracker.update(m.parse_reading("<Idle|MPos:0,0,0>").status)
    assert a.wco is None and a.wpos is None


def test_idle_monitor_reset_banner_does_not_close_usb():
    p=FakePort([(b"?",ALARM),(b"?",b"Grbl 1.1h ['$' for help]\n"+ALARM),(b"?",ALARM)])
    s=session(p)
    s.open()
    s.settings="old"
    s.capacities=(35,254)
    assert s.observe().status.state=="Alarm"
    assert s.notices==("Grbl 1.1h ['$' for help]",)
    assert s.settings is None and s.capacities is None and not p.closed
    assert s.observe().status.state=="Alarm" and s.notices==()
    assert p.sent==[b"?"]*3
    s.close()

def test_critical_alarm_keeps_port_and_never_resets_automatically():
    p=FakePort([(b"?",ALARM),(b"?",b"ALARM:1\n[MSG:Reset to continue]\n"),
                (b"?",b""),(b"\x18",b"Grbl 1.1h ['$' for help]\n"),(b"?",ALARM)])
    s=session(p)
    s.open()
    assert s.observe() is None and s.critical_alarm and not p.closed
    assert s.observe() is None and s.critical_alarm and not p.closed
    with pytest.raises(ValueError,match="Explicit"):
        s.recover_critical_alarm(authorized=False)
    assert p.sent==[b"?"]*3
    s.recover_critical_alarm(authorized=True)
    assert not s.critical_alarm and s.latest is None
    assert s.observe().status.state=="Alarm" and not p.closed
    assert p.sent==[b"?",b"?",b"?",b"\x18",b"?"]
    s.close()

def test_monitor_silence_keeps_port_for_explicit_recovery():
    p=FakePort([(b"?",ALARM),(b"?",b""),(b"?",b""),(b"?",b""),
                (b"\x18",b"Grbl 1.1h ['$' for help]\n"),(b"?",ALARM)])
    s=session(p)
    s.open()
    for _ in range(3):
        assert s.observe() is None
    assert not p.closed and s.latest is None and s.missed_status==3
    assert s.reset_controller(authorized=True)
    assert s.observe().status.state=="Alarm" and not p.closed
    s.close()


def test_initial_status_with_delayed_banner_keeps_port_open():
    p=FakePort([(b"?",b"Grbl 1.1h ['$' for help]\n"+ALARM)])
    s=session(p)
    assert s.open().status.state=="Alarm"
    assert s.notices and not p.closed
    s.close()

def test_initial_critical_alarm_keeps_port_open_without_reset():
    p=FakePort([(b"?",b"ALARM:1\n[MSG:Reset to continue]\n")])
    s=session(p)
    assert s.open() is None and s.critical_alarm and not p.closed
    assert p.sent==[b"?"]
    s.close()


def test_explicit_unlock_does_not_home_or_move():
    idle=ALARM.replace(b"Alarm",b"Idle")
    p=FakePort([(b"?",ALARM),(b"?",ALARM),(b"$X\n",b"[MSG:Caution: Unlocked]\nok\n"),(b"?",idle)])
    s=session(p)
    s.open()
    s.capacities=(35,254)
    s.settings="old"
    with pytest.raises(ValueError,match="Explicit unlock"):
        s.unlock_alarm(authorized=False)
    assert s.unlock_alarm(authorized=True).status.state=="Idle"
    assert s.capacities is None and s.settings is None and not p.closed
    assert p.sent==[b"?",b"?",b"$X\n",b"?"]
    s.close()

def test_unlock_rejects_critical_alarm():
    p=FakePort([(b"?",b"ALARM:1\n[MSG:Reset to continue]\n")])
    s=session(p)
    s.open()
    with pytest.raises(ValueError,match="requires reset"):
        s.unlock_alarm(authorized=True)
    assert p.sent==[b"?"] and not p.closed
    s.close()

def test_reset_timeout_keeps_port_open():
    p=FakePort([(b"?",ALARM),(b"\x18",b"")])
    s=session(p)
    s.open()
    assert not s.reset_controller(authorized=True)
    assert s.latest is None and not p.closed
    s.close()
