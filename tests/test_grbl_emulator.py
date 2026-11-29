"""Pure Python offline protocol tests; no serial devices, GUI or CAM dependencies."""
import pytest
from pcb_studio.infrastructure.grbl_emulator import GrblEmulator
from pcb_studio.application.offline_grbl_stream import OfflineStreamer


def finish(stream,limit=100000):
    for _ in range(limit):
        if stream.tick() in ("complete","failed","cancelled"):
            return
    pytest.fail("Streaming did not terminate")


def test_acknowledgement_is_not_motion_completion():
    e=GrblEmulator(planner_capacity=2)
    s=OfflineStreamer(e,["G0 X10","G1 X20 F100"])
    s.tick(execute=False)
    s.tick(execute=False)
    assert s.acknowledged==2 and s.state=="draining"
    assert e.position==(0.,0.,0.) and e.state=="Run"
    s.tick()
    assert s.state=="draining" and e.position==(10.,0.,0.)
    s.tick()
    assert s.state=="complete" and e.position==(20.,0.,0.)


@pytest.mark.parametrize("window",[32,64,127])
def test_large_stream_respects_rx_and_planner_budget(window):
    e=GrblEmulator(planner_capacity=3)
    count=10000
    s=OfflineStreamer(e,(f"G1 X{i} F100" for i in range(count)),window=window)
    for _ in range(10):
        s.tick(execute=False)
    assert len(e.planner)==3 and s.acknowledged==3
    assert s.buffered<=window
    finish(s)
    assert s.state=="complete" and s.sent==s.acknowledged==count
    assert e.completed==count and e.position==(float(count-1),0.,0.)
    assert e.max_rx_used<=window and s.peak_buffered<=window
    assert e.overflow_count==0 and not s.pending and not e.rx and not e.planner


def test_hold_resume_and_cancel():
    e=GrblEmulator()
    s=OfflineStreamer(e,["G0 X1","G0 X2","G0 X3"])
    s.tick(execute=False)
    s.hold()
    saved=(e.position,s.acknowledged,s.sent)
    for _ in range(5):
        assert s.tick()=="held"
        assert (e.position,s.acknowledged,s.sent)==saved
    assert s.controller_state=="Hold:0"
    s.resume()
    finish(s)
    assert s.state=="complete" and e.position==(3.,0.,0.)
    other=OfflineStreamer(e,["G0 X9","G0 X10"])
    other.tick(execute=False)
    other.cancel()
    assert other.state=="cancelled" and e.state=="Idle" and not e.planner
    assert e.position==(3.,0.,0.)


def test_informational_messages_do_not_acknowledge():
    e=GrblEmulator()
    s=OfflineStreamer(e,["$I","G0 X1"])
    s.tick(execute=False)
    assert s.acknowledged==1
    e.responses.append("[MSG:ok]")
    e.write(b"?")
    s.tick(execute=False)
    assert s.acknowledged==2 and s.state=="draining"
    finish(s)
    assert s.state=="complete"


@pytest.mark.parametrize("bad",["M3","G2 X2 Y2","G1 X2","G0 X2 X3","G0 X1\nG0 X2","G0 X"+"1"*200])
def test_invalid_stream_fails_closed(bad):
    e=GrblEmulator()
    s=OfflineStreamer(e,["G0 X1",bad,"G0 X999"])
    finish(s)
    assert s.state=="failed" and s.error
    assert not e.rx and not e.planner and e.position[0]!=999
    assert s.tick()=="failed"


@pytest.mark.parametrize("fault",["reset","alarm"])
def test_external_fault_stops_stream(fault):
    e=GrblEmulator()
    s=OfflineStreamer(e,["G0 X1","G0 X2"])
    s.tick(execute=False)
    getattr(e,fault)()
    assert s.tick()=="failed" and not e.rx and not e.planner


def test_emulator_realtime_and_fragmented_input():
    e=GrblEmulator()
    e.read_lines()
    e.write(b"G0 X")
    e.write(b"?")
    assert e.read_lines()[0].startswith("<Idle|")
    e.tick()
    assert not e.read_lines()
    e.write(b"12\n")
    e.tick(execute=False)
    assert e.read_lines()==("ok",)
    assert e.position==(0.,0.,0.)
    e.tick()
    assert e.position==(12.,0.,0.) and e.state=="Idle"
    e.write(b"x"*128)
    assert e.overflow_count==1 and e.state=="Alarm"
    assert e.read_lines()==("ALARM:1",)
    e.write(b"$X\n")
    e.tick()
    assert e.read_lines()==("ok",) and e.state=="Idle"


def test_no_physical_transport():
    with pytest.raises(ValueError,match="Offline emulator"):
        OfflineStreamer(object(),["G0 X1"])
