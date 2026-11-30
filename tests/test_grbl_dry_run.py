import json
import pytest
from dataclasses import replace
from test_grbl_jog import SETTINGS,HOME,MODAL
from test_grbl_work_zero import report
from test_grbl_inspector import FakePort
from test_autolevel_compensation import source,snapshot
from pcb_studio.infrastructure.cnc.grbl_jog import envelope_from_home
from pcb_studio.infrastructure.cnc.grbl_monitor import QuerySession
from pcb_studio.infrastructure.cam.autolevel_review import review_stage
from pcb_studio.infrastructure.cam.autolevel_simulation import simulate_review
from pcb_studio.infrastructure.cnc.dry_run_plan import build_plan,DryRunPlan,save_plan,load_plan
from pcb_studio.infrastructure.cnc.grbl_dry_run import run_dry_xy

def model():
    s=snapshot()
    r=review_stage(source(),s)
    e=envelope_from_home(SETTINGS,HOME)
    return build_plan(r,s,simulate_review(r,s,e),e),e

def test_plan_only_xy_and_checksum(tmp_path):
    p,e=model()
    assert p.request.start==(10.,10.,1.3)
    assert p.points[-1]==(20.,20.)
    assert len(p.points)==15
    assert p.distance==pytest.approx(2**.5*10)
    assert p.feed==300
    file=tmp_path/"xy.json"
    save_plan(file,p)
    assert load_plan(file)==p
    d=json.loads(file.read_text())
    d["points"][-1][0]=25
    file.write_text(json.dumps(d))
    with pytest.raises(ValueError,match="checksum"):
        load_plan(file)
    with pytest.raises(ValueError):
        DryRunPlan(p.request,((100.,100.),))

def fixture(*,fault=None):
    p,e=model()
    # A short, two-segment subset is sufficient for transport tests.
    p=DryRunPlan(p.request,((15.,15.),(20.,20.)))
    z=-38.7
    def status(x,y,state="Idle",zpos=z,free=35):
        f=0 if state=="Idle" else 300
        return f"<{state}|MPos:{x},{y},{zpos}|Bf:{free},254|FS:{f},0>\n".encode()
    idle=status(-367,-367)
    end=status(-357,-357)
    params=report("-377,-377,-40")
    settings=("\n".join(l for l in SETTINGS.splitlines() if l not in ("$$","ok",""))+"\nok\n").encode()
    rows=[(b"?",idle),(b"?",idle)]
    for cmd,response in ((b"$$\n",settings),(b"$I\n",b"[VER:1.1h:test]\n[OPT:V,35,254]\nok\n"),
                         (b"$G\n",MODAL),(b"$#\n",params)):
        rows.extend(((b"?",idle),(cmd,response),(b"?",idle)))
    rows.append((b"?",idle))
    first=b"G53 G90 G21 G1 X-362.000000 Y-362.000000 F300.000000\n"
    second=b"G53 G90 G21 G1 X-357.000000 Y-357.000000 F300.000000\n"
    middle=status(-362,-362)
    rows.append((first,b"error:20\n" if fault=="error" else b"" if fault=="timeout" else b"ok\n"))
    if fault in ("error","timeout","abort"):
        rows.extend(((b"!",b""),(b"\x18",b"")))
    elif fault=="z":
        rows.extend(((b"?",status(-362,-362,zpos=-38.8)),(b"!",b""),(b"\x18",b"")))
    elif fault=="wrong":
        rows.extend(((b"?",status(-364,-362)),(b"!",b""),(b"\x18",b"")))
    else:
        rows.extend(((b"?",status(-365,-365,"Run",free=34)),(b"?",middle),
                     (second,b"ok\n"),(b"?",end)))
        for cmd,response in ((b"$#\n",params),(b"$G\n",MODAL)):
            rows.extend(((b"?",end),(cmd,response),(b"?",end)))
        rows.append((b"?",end))
    port=FakePort(rows)
    session=QuerySession("COM5",opener=lambda _:port,clock=lambda:port.time,settle=lambda _:None)
    session.open()
    session.settings=SETTINGS
    session.capacities=(35,254)
    return p,e,port,session,first,second

def test_xy_motion_waits_for_idle_and_never_moves_z():
    p,e,port,s,first,second=fixture()
    progress=[]
    r=run_dry_xy(s,e,p,authorized=True,abort_requested=lambda:False,
                 progress=lambda n,total,r:progress.append(n))
    assert r.completed==r.total==2 and progress==[1,2]
    assert r.reading.status.mpos==(-357.,-357.,-38.7)
    assert port.sent[port.sent.index(first)+1:port.sent.index(second)]==[b"?",b"?"]
    assert [x for x in port.sent if x.startswith(b"G")]==[first,second]
    assert not port.closed
    s.close()

@pytest.mark.parametrize("fault",["error","timeout","abort","z","wrong"])
def test_failure_stops_without_next_command(fault):
    p,e,port,s,first,second=fixture(fault=fault)
    with pytest.raises((ValueError,TimeoutError)):
        run_dry_xy(s,e,p,authorized=True,abort_requested=lambda:fault=="abort" and first in port.sent)
    assert first in port.sent and second not in port.sent
    assert port.closed and port.sent[-2:]==[b"!",b"\x18"]

def test_no_authorization():
    p,e,port,s,first,second=fixture()
    with pytest.raises(ValueError,match="authorization"):
        run_dry_xy(s,e,p,authorized=False,abort_requested=lambda:False)
    assert port.sent==[b"?"]
    s.close()
