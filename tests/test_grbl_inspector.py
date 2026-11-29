"""No physical ports: fake serial transport and deterministic clock."""
from collections import deque
import pytest
from pcb_studio.infrastructure.cnc import grbl_inspector as g
from test_machine_profile import snapshot


class FakePort:
    def __init__(self,replies):
        self.replies=deque(replies)
        self.buffer=bytearray(b"Grbl 1.1h ['$' for help]\r\n")
        self.sent=[]
        self.closed=False
        self.time=0.

    @property
    def in_waiting(self):
        return len(self.buffer)

    def read(self,n):
        self.time+=.005  # 1100 fragmented bytes can reach the line limit before timeout
        # Fragment every response regardless of requested size.
        n=min(n,3)
        data=bytes(self.buffer[:n])
        del self.buffer[:n]
        return data

    def write(self,data):
        self.sent.append(data)
        if self.replies:
            expected,response=self.replies.popleft()
            assert expected==data
            self.buffer.extend(response)
        return len(data)

    def close(self):
        self.closed=True


IDLE=b"<Idle|MPos:-1.000,-2.000,-3.000|WCO:0.000,0.000,-1.000>\r\n"
BUILD=b"[VER:1.1h.20190825:]\r\n[OPT:V,15,128]\r\nok\r\n"
SETTINGS=snapshot().replace("$$\n","").encode("ascii")
def inspect(port,full=True):
    return g.inspect_controller("COM42",full=full,opener=lambda _:port,clock=lambda:port.time,settle=lambda _:None)


def test_full_inspection_only_allowed_commands():
    port=FakePort([(b"?",IDLE),(b"$I\n",BUILD),(b"$$\n",SETTINGS),
                   (b"$#\n",b"[G54:0.000,0.000,0.000]\r\nok\r\n"),
                   (b"$G\n",b"[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]\r\nok\r\n"),
                   (b"?",IDLE)])
    result=inspect(port)
    assert port.closed and port.sent==[b"?",b"$I\n",b"$$\n",b"$#\n",b"$G\n",b"?"]
    assert result.status.mpos==(-1.,-2.,-3.)
    assert result.status.wpos is None
    assert result.settings.startswith("$20=")
    assert result.offsets[0].startswith("[G54:")


@pytest.mark.parametrize("state",["Run","Hold:0","Jog","Door:1"])
def test_busy_status_only_and_full_rejected(state):
    raw=f"<{state}|WPos:1,2,3>\n".encode()
    p=FakePort([(b"?",raw)])
    assert inspect(p,False).status.state==state and p.closed
    p=FakePort([(b"?",raw)])
    with pytest.raises(ValueError,match="requires Idle"):
        inspect(p)
    assert p.sent==[b"?"] and p.closed


@pytest.mark.parametrize("reply,error",[(b"",TimeoutError),(b"error:8\n",ValueError),
    (b"Grbl 1.1h\n",ValueError),(b"ok\n",ValueError),(b"x"*1100,ValueError),
    (b"[VER:0.9j:]\nok\n",ValueError)])
def test_query_failure_closes_and_never_continues(reply,error):
    p=FakePort([(b"?",IDLE),(b"$I\n",reply)])
    with pytest.raises(error):
        inspect(p)
    assert p.closed and p.sent==[b"?",b"$I\n"]


@pytest.mark.parametrize("command",[b"G0 X10\n",b"$H\n",b"$X\n",b"$100=80\n",b"\x18",b"!",b"~",b"$$\nG0 X1\n"])
def test_motion_and_writes_rejected(command):
    p=FakePort([])
    with pytest.raises(ValueError,match="not permitted"):
        g._write(p,command)
    assert not p.sent


@pytest.mark.parametrize("raw",["<Idle|MPos:1,2>","<Idle|MPos:nan,0,0>",
                                "<Idle|WCO:0,0,0>","<Idle|MPos:1,2,3|MPos:0,0,0>"])
def test_malformed_status(raw):
    with pytest.raises(ValueError):
        g.parse_status(raw)


def test_alarm_configuration_without_unlock():
    alarm=b"<Alarm|MPos:0.000,0.000,0.000|Bf:35,254|FS:0,0>\n"
    p=FakePort([(b"?",alarm),(b"$I\n",BUILD),(b"$$\n",SETTINGS),
                (b"$#\n",b"[G54:0,0,0]\nok\n"),
                (b"$G\n",b"[GC:G0 G54 G21 G90]\nok\n"),(b"?",alarm)])
    result=inspect(p)
    assert result.status.state=="Alarm" and "Bf:35,254" in result.status.raw
    assert result.settings and not result.profile_warning
    assert p.closed and p.sent==[b"?",b"$I\n",b"$$\n",b"$#\n",b"$G\n",b"?"]


def test_firmware_only_in_alarm_reports_unknown_version_without_unlock():
    p=FakePort([(b"?",b"<Alarm|MPos:0,0,0>\n"),
                (b"$I\n",b"[VER:custom:]\n[OPT:V,35,255]\nok\n")])
    result=g.inspect_controller("COM42",identify_only=True,opener=lambda _:p,
                                clock=lambda:p.time,settle=lambda _:None)
    assert result.build[0]=="[VER:custom:]" and not result.settings
    assert p.closed and p.sent==[b"?",b"$I\n"]


def test_incompatible_settings_retained_for_diagnosis():
    p=FakePort([(b"?",IDLE),(b"$I\n",BUILD),(b"$$\n",b"$100=80\nok\n"),
                (b"$#\n",b"[G54:0,0,0]\nok\n"),
                (b"$G\n",b"[GC:G0 G54 G21 G90]\nok\n"),(b"?",IDLE)])
    result=inspect(p)
    assert result.settings=="$100=80\n" and result.profile_warning
    assert p.closed


def test_alarm_rejection_preserves_response_and_closes():
    p=FakePort([(b"?",b"<Alarm|MPos:0,0,0>\n"),(b"$I\n",b"error:9\n")])
    logs=[]
    with pytest.raises(ValueError,match="error:9"):
        g.inspect_controller("COM42",opener=lambda _:p,clock=lambda:p.time,
                             settle=lambda _:None,progress=logs.append)
    assert "RX: error:9" in logs and any("Alarm" in line for line in logs)
    assert p.closed and p.sent==[b"?",b"$I\n"]
