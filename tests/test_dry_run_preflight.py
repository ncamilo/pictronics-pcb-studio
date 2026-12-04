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
from pcb_studio.infrastructure.cnc.dry_run_preflight import make_request,save_request,load_request,check_live_preflight

def model():
    s=snapshot()
    r=review_stage(source(),s)
    env=envelope_from_home(SETTINGS,HOME)
    return make_request(r,s,simulate_review(r,s,env),env),env

def fixture(*,modal=MODAL,offset=None,last=None,settings=SETTINGS,info=b"[VER:1.1h:test]\n[OPT:V,35,254]\nok\n"):
    request,env=model()
    idle=b"<Idle|MPos:-367,-367,-39|Bf:35,254|FS:0,0>\n"
    last=idle if last is None else last
    offset=report("-377,-377,-40") if offset is None else offset
    settings=("\n".join(line for line in settings.splitlines() if line not in ("$$","ok",""))+"\nok\n").encode()
    rows=[(b"?",idle),(b"?",idle)]
    for command,response in ((b"$$\n",settings),(b"$I\n",info),(b"$G\n",modal),(b"$#\n",offset)):
        rows.extend(((b"?",idle),(command,response),(b"?",idle)))
    rows.append((b"?",last))
    p=FakePort(rows)
    s=QuerySession("COM5",opener=lambda _:p,clock=lambda:p.time,settle=lambda _:None)
    s.open()
    s.settings=SETTINGS
    s.capacities=(35,254)
    return request,env,p,s

def test_request_roundtrip_and_constant_clearance(tmp_path):
    r,e=model()
    path=tmp_path/"request.json"
    save_request(path,r)
    assert load_request(path)==r
    assert r.start==(10.,10.,1.)
    assert r.bounds==(10.,10.,1.,20.,20.,1.)
    with pytest.raises(FileExistsError):
        save_request(path,r)
    with pytest.raises(ValueError):
        replace(r,surface_max=1.)

def test_live_read_only_preflight():
    r,e,p,s=fixture()
    result=check_live_preflight(s,e,r)
    assert result.actual_machine==result.start_machine==(-367.,-367.,-39.)
    assert result.capacities==(35,254)
    assert set(p.sent)=={b"?",b"$$\n",b"$I\n",b"$G\n",b"$#\n"}
    assert not p.closed
    s.close()

@pytest.mark.parametrize("kwargs",[
    {"modal":MODAL.replace(b"M5",b"M3")},
    {"offset":report("-377,-377,-41")},
    {"offset":report("-377,-377,-40",g92="1,0,0")},
    {"last":b"<Idle|MPos:-367,-367,-39|Bf:34,254|FS:0,0>\n"},
    {"last":b"<Idle|MPos:-367,-367,-38|Bf:35,254|FS:0,0>\n"},
    {"settings":SETTINGS.replace("$112=500","$112=400")},
    {"info":b"[VER:1.1h:test]\n[OPT:V,15,127]\nok\n"}])
def test_live_rejects_changed_inputs_without_motion(kwargs):
    r,e,p,s=fixture(**kwargs)
    with pytest.raises(ValueError):
        check_live_preflight(s,e,r)
    assert set(p.sent)<={b"?",b"$$\n",b"$I\n",b"$G\n",b"$#\n"}
    s.close()
