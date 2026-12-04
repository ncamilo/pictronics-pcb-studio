"""Fake serial only. G54 updates must not command motion."""
import pytest
from pcb_studio.infrastructure.cnc.grbl_work_zero import set_work_zero,offsets
from pcb_studio.infrastructure.cnc.grbl_jog import envelope_from_home
from pcb_studio.infrastructure.cnc.grbl_monitor import QuerySession
from test_grbl_jog import SETTINGS,HOME,IDLE,MODAL
from test_grbl_inspector import FakePort

def report(g54="3.000,0.000,-10.731",g92="0,0,0"):
    return ("[G54:"+g54+"]\n"+"".join(f"[G{k}:0,0,0]\n" for k in range(55,60))+
            "[G92:"+g92+"]\n[TLO:0]\nok\n").encode()

def setup(axes="XY",*,before=None,after=None,ack=b"ok\n",modal=MODAL,pre=IDLE):
    if after is None:
        after=report(",".join(str(HOME[i] if a in axes else (3.,0.,-10.731)[i]) for i,a in enumerate("XYZ")))
    command=("G10 L20 P1 "+" ".join(a+"0" for a in axes)+"\n").encode()
    rows=[(b"?",IDLE),(b"?",IDLE),(b"$G\n",modal),(b"?",IDLE),
          (b"?",IDLE),(b"$#\n",before or report()),(b"?",IDLE),(b"?",pre),
          (command,ack),(b"?",IDLE),(b"$#\n",after),(b"?",IDLE),(b"?",IDLE)]
    p=FakePort(rows)
    s=QuerySession("COM5",opener=lambda _:p,clock=lambda:p.time,settle=lambda _:None)
    s.open()
    s.settings=SETTINGS
    s.capacities=(35,254)
    return p,s,envelope_from_home(SETTINGS,HOME),command

@pytest.mark.parametrize("axes",["X","Y","Z","XY","XYZ"])
def test_verified_zero_preserves_other_axes(axes):
    p,s,e,cmd=setup(axes)
    result=set_work_zero(s,e,axes,HOME,authorized=True)
    assert result.g54==tuple(HOME[i] if a in axes else (3.,0.,-10.731)[i] for i,a in enumerate("XYZ"))
    assert result.reading.status.mpos==HOME
    assert all(result.wpos[i]==0 for i,a in enumerate("XYZ") if a in axes)
    assert [x for x in p.sent if not x.startswith(b"$") and x!=b"?"]==[cmd]
    assert not p.closed
    s.close()

@pytest.mark.parametrize("kwargs",[
    {"before":report(g92="1,0,0")},
    {"modal":MODAL.replace(b"G54",b"G55")},
    {"pre":IDLE.replace(b"-377,-377",b"-376,-377")},
    {"pre":IDLE.replace(b"35,254",b"34,254")}])
def test_reject_preconditions_without_write(kwargs):
    p,s,e,cmd=setup(**kwargs)
    with pytest.raises(ValueError):
        set_work_zero(s,e,"XY",HOME,authorized=True)
    assert cmd not in p.sent
    s.close()

@pytest.mark.parametrize("kwargs",[{"ack":b"error:20\n"},{"ack":b""},{"after":report()}])
def test_uncertain_write_closes_never_retries(kwargs):
    p,s,e,cmd=setup(**kwargs)
    if kwargs.get("ack")==b"":
        # FakePort keeps later replies queued until a corresponding request.
        pass
    with pytest.raises((ValueError,TimeoutError)):
        set_work_zero(s,e,"XY",HOME,authorized=True)
    assert p.sent.count(cmd)==1 and p.closed

def test_no_consent():
    p,s,e,cmd=setup()
    with pytest.raises(ValueError):
        set_work_zero(s,e,"XY",HOME,authorized=False)
    assert p.sent==[b"?"]
    s.close()


def measured_fixture(thickness,*,stale=False,failed_contact=False):
    from pcb_studio.infrastructure.cnc.grbl_probe import ProbeResult
    from pcb_studio.infrastructure.cnc.grbl_monitor import parse_reading
    start=(-377.,-377.,-32.)
    contact=(-377.,-377.,-32.206)
    surface=contact[2]-thickness
    old=(-377.,-377.,-32.)
    idle=b"<Idle|MPos:-377,-377,-32|Bf:35,254|FS:0,0>\n"
    prb=b"[PRB:-377,-377,-32.206:1]\n"
    if failed_contact:
        prb=prb.replace(b":1]",b":0]")
    def params(z):
        return report(f"-377,-377,{z:.3f}").replace(b"ok\n",prb+b"ok\n")
    cmd=f"G10 L2 P1 Z{surface:.3f}\n".encode()
    p=FakePort([(b"?",idle),(b"?",idle),(b"$G\n",MODAL),(b"?",idle),
                (b"?",idle),(b"$#\n",params(-31. if stale else -32.)),(b"?",idle),
                (b"?",idle),(cmd,b"ok\n"),(b"?",idle),(b"$#\n",params(surface)),(b"?",idle),(b"?",idle)])
    s=QuerySession("COM5",opener=lambda _:p,clock=lambda:p.time,settle=lambda _:None)
    s.open()
    s.settings=SETTINGS
    s.capacities=(35,254)
    e=envelope_from_home(SETTINGS,HOME)
    result=ProbeResult(parse_reading(idle.decode().strip()),contact,surface,thickness,old)
    return p,s,e,result,cmd

@pytest.mark.parametrize("thickness,expected",[(15.,-47.206),(0.,-32.206)])
def test_apply_measured_zero_without_motion(thickness,expected):
    from pcb_studio.infrastructure.cnc.grbl_work_zero import apply_probe_zero
    p,s,e,r,cmd=measured_fixture(thickness)
    result=apply_probe_zero(s,e,r,authorized=True)
    assert result.g54==(-377.,-377.,expected)
    assert result.wpos[2]==pytest.approx(thickness+.206)
    assert result.reading.status.mpos==(-377.,-377.,-32.)
    assert [x for x in p.sent if x.startswith(b"G")]==[cmd]
    assert not p.closed
    s.close()

@pytest.mark.parametrize("kwargs",[{"stale":True},{"failed_contact":True}])
def test_stale_or_unsuccessful_probe_blocks_offset_write(kwargs):
    from pcb_studio.infrastructure.cnc.grbl_work_zero import apply_probe_zero
    p,s,e,r,cmd=measured_fixture(15.,**kwargs)
    with pytest.raises(ValueError):
        apply_probe_zero(s,e,r,authorized=True)
    assert cmd not in p.sent
    s.close()

def test_compensated_surface_outside_envelope_rejected():
    from pcb_studio.infrastructure.cnc.grbl_work_zero import apply_probe_zero
    p,s,e,r,cmd=measured_fixture(25.)
    with pytest.raises(ValueError,match="Invalid compensated surface"):
        apply_probe_zero(s,e,r,authorized=True)
    assert cmd not in p.sent
    s.close()
