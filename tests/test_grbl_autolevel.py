"""Offline tests: fake session and scripted motion/probe results, never hardware."""
from types import SimpleNamespace
import pytest
from pcb_studio.domain.autolevel import ScanPlan,plan_grid_counts
from pcb_studio.infrastructure.cnc import grbl_autolevel as a
from pcb_studio.infrastructure.cnc.grbl_monitor import parse_reading
from pcb_studio.infrastructure.cnc.grbl_probe import ProbeResult,NoContact
from pcb_studio.infrastructure.cnc.grbl_jog import envelope_from_home
from test_grbl_jog import SETTINGS,HOME

OLD=(-377.,-377.,-40.)
def reading(p):
    return parse_reading(f"<Idle|MPos:{p[0]},{p[1]},{p[2]}|Bf:35,254|FS:0,0>")
class Session:
    port=object()
    settings=SETTINGS
    capacities=(35,254)
    def __init__(self):
        self.latest=reading((-377.,-377.,-38.))
        self.now=0.
    def clock(self):
        return self.now
    def poll(self,**kwargs):
        return self.latest
    def query(self,cmd):
        if cmd=="$G":
            return ("[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]",)
        assert cmd=="$#"
        return ("[G54:-377,-377,-40]",*[f"[G{i}:0,0,0]" for i in range(55,60)],
                "[G92:0,0,0]","[TLO:0]")
def setup(monkeypatch,fail_at=None):
    s=Session()
    e=envelope_from_home(SETTINGS,HOME)
    plan=ScanPlan(plan_grid_counts(0,10,0,5,3,2),-2,2,5,1000,300)
    calls=[]
    def jog(session,envelope,preview,**kwargs):
        assert kwargs["scan_travel"] and preview.start[2]==preview.target[2]==-38.
        assert preview.feed_mm_min==1000
        calls.append(("xy",preview.target))
        session.latest=reading(preview.target)
        return session.latest
    def probe(session,envelope,p,**kwargs):
        assert p.start[2]==-38. and p.target[2]==-42. and p.thickness_mm==0
        assert kwargs["scan_plan"] is plan and kwargs["expected_g54"]==OLD
        calls.append(("probe",p.start))
        if sum(k=="probe" for k,_ in calls)==fail_at:
            session.latest=reading(p.target)
            return NoContact(session.latest,p.target)
        contact=(*p.start[:2],-40.+.1*(p.start[0]+377)/10)
        return ProbeResult(session.latest,contact,contact[2],0.,OLD)
    monkeypatch.setattr(a,"supervised_jog",jog)
    monkeypatch.setattr(a,"supervised_probe",probe)
    return s,e,plan,calls

def test_scan_complete_serpentine_and_progress(monkeypatch):
    s,e,p,calls=setup(monkeypatch)
    updates=[]
    out=a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False,
                         progress=lambda sample,n,total,r:updates.append((n,total)))
    assert out.complete and len(out.samples)==6
    assert updates==[(n,6) for n in range(1,7)]
    assert [xy[:2] for kind,xy in calls if kind=="probe"]==[
        (-377,-377),(-372,-377),(-367,-377),(-367,-372),(-372,-372),(-377,-372)]
    assert out.height_map().interpolate(10,5)==pytest.approx(.1)
    assert out.reading.status.mpos==(-377.,-377.,-38.)

def test_no_contact_stops_without_next_travel_or_compensation(monkeypatch):
    s,e,p,calls=setup(monkeypatch,fail_at=2)
    out=a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False)
    assert not out.complete and out.reason=="no contact" and len(out.samples)==1
    assert [k for k,_ in calls]==["probe","xy","probe"]
    with pytest.raises(ValueError,match="Incomplete"):
        out.height_map()

def test_reject_wrong_start_and_no_consent(monkeypatch):
    s,e,p,calls=setup(monkeypatch)
    with pytest.raises(ValueError,match="authorization"):
        a.scan_autolevel(s,e,p,authorized=False,abort_requested=lambda:False)
    s.latest=reading((-377,-377,-39))
    with pytest.raises(ValueError,match="first XY"):
        a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False)
    assert not calls

def test_cancel_between_points(monkeypatch):
    s,e,p,calls=setup(monkeypatch)
    with pytest.raises(ValueError,match="cancelled"):
        a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:len(calls)>0)
    assert [k for k,_ in calls]==["probe"]


def test_repeat_scan_from_last_point_and_compare(monkeypatch):
    s,e,p,calls=setup(monkeypatch)
    first=a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False)
    second=a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False,
                            allow_positioning=True,expected_g54=OLD,expected_start=s.latest.status.mpos)
    assert second.complete
    assert a.repeatability(first,second)==pytest.approx((0,0,0))

def test_scan_rejects_stale_g54_before_motion(monkeypatch):
    s,e,p,calls=setup(monkeypatch)
    with pytest.raises(ValueError,match="G54 changed"):
        a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False,
                        allow_positioning=True,expected_g54=(-377,-377,-41))
    assert not calls


def test_repeatability_detects_known_deviation(monkeypatch):
    from dataclasses import replace
    s,e,p,calls=setup(monkeypatch)
    first=a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False)
    second=replace(first,samples=tuple(replace(v,height=v.height+.01) for v in first.samples))
    assert a.repeatability(first,second)==pytest.approx((.01,.01,.01))
    with pytest.raises(ValueError,match="matching"):
        a.repeatability(first,replace(second,g54=(-377,-377,-41)))


@pytest.mark.parametrize("which",["point","total"])
def test_timeout_inside_probe_prevents_next_point(monkeypatch,which):
    from dataclasses import replace
    s,e,p,calls=setup(monkeypatch)
    p=replace(p,point_timeout_s=2 if which=="point" else 0,
              scan_timeout_s=2 if which=="total" else 0)
    def expired(session,envelope,probe,**kwargs):
        calls.append(("probe",probe.start))
        session.now+=3
        kwargs["abort_requested"]()
        pytest.fail("Timeout did not propagate to active probe")
    monkeypatch.setattr(a,"supervised_probe",expired)
    with pytest.raises(ValueError,match="point 1 timeout" if which=="point" else "total timeout"):
        a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False)
    assert [k for k,_ in calls]==["probe"]

def test_total_timeout_during_preflight_never_moves(monkeypatch):
    from dataclasses import replace
    s,e,p,calls=setup(monkeypatch)
    p=replace(p,scan_timeout_s=1)
    query=s.query
    def delayed(cmd):
        s.now+=2
        return query(cmd)
    s.query=delayed
    with pytest.raises(ValueError,match="total timeout"):
        a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False)
    assert not calls


def test_guarded_initial_approach_then_measure(monkeypatch):
    s,e,p,calls=setup(monkeypatch)
    s.latest=reading((-377.,-377.,-35.))
    original=a.supervised_probe
    def probe(session,envelope,plan,**kwargs):
        if kwargs.get("approach"):
            assert plan.start[2]==-35. and plan.target[2]==-38.
            calls.append(("approach",plan.start))
            session.latest=reading(plan.target)
            return NoContact(session.latest,plan.target)
        return original(session,envelope,plan,**kwargs)
    monkeypatch.setattr(a,"supervised_probe",probe)
    out=a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False,allow_positioning=True)
    assert out.complete and calls[0][0]=="approach" and calls[1][0]=="probe"

def test_contact_above_safe_stops_before_measurement(monkeypatch):
    s,e,p,calls=setup(monkeypatch)
    s.latest=reading((-377.,-377.,-35.))
    def early(session,envelope,plan,**kwargs):
        assert kwargs.get("approach")
        calls.append(("approach",plan.start))
        contact=(-377.,-377.,-36.)
        return ProbeResult(session.latest,contact,contact[2],0.,OLD)
    monkeypatch.setattr(a,"supervised_probe",early)
    with pytest.raises(ValueError,match="Contact above safe"):
        a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False,allow_positioning=True)
    assert [k for k,_ in calls]==["approach"]

def test_too_high_requires_manual_positioning(monkeypatch):
    s,e,p,calls=setup(monkeypatch)
    s.latest=reading((-377.,-377.,-20.))
    with pytest.raises(ValueError,match="more than 10"):
        a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False,allow_positioning=True)
    assert not calls


def test_history_csv_raw_coordinates_and_reference(monkeypatch):
    import csv
    from io import StringIO
    s,e,p,calls=setup(monkeypatch)
    out=a.scan_autolevel(s,e,p,authorized=True,abort_requested=lambda:False)
    records=[a.ScanRecord(n,"2026-11-29T20:00:00+00:00",p,out,1) for n in (1,2)]
    rows=list(csv.DictReader(StringIO(a.scan_history_csv(records))))
    assert len(rows)==12
    assert rows[0]["planned_x_mm"]=="0.000000"
    assert rows[0]["machine_z_mm"]=="-40.000000"
    assert rows[0]["g54_z_mm"]=="-40.000000"
    assert rows[0]["work_z_mm"]=="0.000000"
    assert rows[6]["scan"]=="2" and rows[6]["reference_scan"]=="1"
    assert rows[2]["work_z_mm"]=="0.100000"
    assert rows[2]["probe_feed_mm_min"]=="5"
