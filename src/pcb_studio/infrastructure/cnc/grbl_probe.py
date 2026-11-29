"""Supervised bounded Z contact and retract. No persistent offset write."""
from dataclasses import dataclass
from math import isfinite
import re
from pcb_studio.domain.machine_profile import parse_grbl_settings
from pcb_studio.domain.jog_preview import preview_jog
from pcb_studio.infrastructure.cnc.grbl_jog import stopped,close_enough,MARGIN,TOLERANCE
from pcb_studio.infrastructure.cnc.grbl_work_zero import offsets
from pcb_studio.infrastructure.cnc.grbl_monitor import parse_reading
from pcb_studio.infrastructure.cnc import grbl_inspector as g

DISTANCES=(.1,.5,1.)
FEED=10.
RETRACT_FEED=30.

@dataclass(frozen=True)
class ProbePlan:
    start: tuple[float,float,float]
    target: tuple[float,float,float]
    thickness_mm: float

@dataclass(frozen=True)
class ProbeResult:
    reading: object
    contact: tuple[float,float,float]
    surface_z: float
    thickness_mm: float
    g54_before: tuple[float,float,float]

    @property
    def method(self):
        return "Direct PCB contact" if self.thickness_mm==0 else "Touch plate"

@dataclass(frozen=True)
class NoContact:
    reading: object
    endpoint: tuple[float,float,float]


class ProbeAlarm(ValueError):
    """Explicit controller alarm during probe descent; not transport failure."""


def plan_probe(envelope,start,distance,thickness):
    if type(distance) not in (int,float) or distance not in DISTANCES:
        raise ValueError("Select a probe travel of 0.1, 0.5 or 1 mm")
    if type(thickness) not in (int,float) or not isfinite(thickness) or not 0<=thickness<=25:
        raise ValueError("Measured plate thickness must be 0 to 25 mm")
    p=preview_jog(envelope,start,"Z",-distance,FEED,margin_mm=MARGIN)
    return ProbePlan(p.start,p.target,thickness)

def parse_probe_report(line):
    match=re.fullmatch(r"\[PRB:([^:]+):([01])\]",line)
    if match is None:
        raise ValueError("Invalid probe report")
    values=tuple(float(v) for v in match[1].split(","))
    if len(values)!=3 or not all(isfinite(v) and abs(v)<=1e6 for v in values):
        raise ValueError("Invalid probe position")
    return values,match[2]=="1"

def parse_contact(line):
    values,success=parse_probe_report(line)
    if not success:
        raise ValueError("Probe contact not successful")
    return values

def supervised_probe(session,envelope,plan,*,authorized,abort_requested,scan_plan=None,expected_g54=None,approach=False):
    if authorized is not True or session.port is None:
        raise ValueError("Explicit supervised probe authorization required")
    def abort():
        if abort_requested():
            raise ValueError("Probe cancelled")
    abort()
    if parse_grbl_settings(session.settings)!=envelope.profile or dict(envelope.profile.settings).get(13)!=0:
        raise ValueError("Verified mm homing profile required")
    modal=session.query("$G")
    if len(modal)!=1 or not {"G54","G21","G90","G94","M5"}.issubset(modal[0][4:-1].split()):
        raise ValueError("Probe requires G54, G21, G90, G94 and M5")
    old,old_rows=offsets(session.query("$#"))
    r=session.poll(log=True)
    if not stopped(r,session.capacities) or not close_enough(r.status.mpos,plan.start,.001):
        raise ValueError("Stopped position changed or probe input active")
    probe_feed,retract_feed=FEED,RETRACT_FEED
    if scan_plan is None:
        if approach:
            raise ValueError("Guarded approach requires a scan plan")
        checked=plan_probe(envelope,r.status.mpos,round(plan.start[2]-plan.target[2],6),plan.thickness_mm)
    else:
        from pcb_studio.domain.autolevel import ScanPlan
        if (not isinstance(scan_plan,ScanPlan) or plan.thickness_mm!=0
                or not close_enough(old,expected_g54,.001)
                or scan_plan.check_machine(envelope,old)):
            raise ValueError("Autolevel probe requires verified scan plan and unchanged G54")
        safe=old[2]+scan_plan.z_safe
        if approach:
            first=tuple(v+off for v,off in zip(scan_plan.first_xy,old[:2]))
            if (not close_enough(r.status.mpos[:2],first)
                    or not .002<r.status.mpos[2]-safe<=10
                    or abs(plan.target[2]-safe)>.001):
                raise ValueError("Guarded approach requires first XY, above safe Z by at most 10 mm")
        elif (abs(r.status.mpos[2]-safe)>.002
                or abs(plan.target[2]-(old[2]+scan_plan.z_min))>.001):
            raise ValueError("Scan probe does not match safe Z and search limit")
        if not any(abs(r.status.mpos[0]-(old[0]+x))<=TOLERANCE
                   for x in scan_plan.grid.x) or not any(
                   abs(r.status.mpos[1]-(old[1]+y))<=TOLERANCE for y in scan_plan.grid.y):
            raise ValueError("Probe is not at a planned grid point")
        probe_feed,retract_feed=scan_plan.probe_feed,scan_plan.retract_feed
        preview=preview_jog(envelope,r.status.mpos,"Z",plan.target[2]-r.status.mpos[2],
                            probe_feed,margin_mm=MARGIN)
        checked=ProbePlan(preview.start,preview.target,0.)
    if not close_enough(checked.target,plan.target,.001):
        raise ValueError("Probe plan changed")
    if r.status.wco is not None and not close_enough(r.status.wco,old,.002):
        raise ValueError("WCO differs from G54")
    abort()
    port=session.port
    def send(command):
        session.log("TX: "+command.decode().strip())
        if port.write(command)!=len(command):
            raise IOError("Incomplete probe cycle write")
    total=0
    descending=True
    def read(deadline):
        nonlocal total
        while session.clock()<deadline:
            abort()
            try:
                line=session.reader.line(min(deadline,session.clock()+.15))
            except TimeoutError:
                continue
            total+=len(line)+1
            if total>g.MAX_RESPONSE:
                raise ValueError("Excessive probe response")
            session.log("RX: "+line)
            if descending and line in ("ALARM:4","ALARM:5"):
                raise ProbeAlarm(line)
            if line.startswith(("ALARM:","error:","Grbl ")):
                raise ValueError("Probe interrupted: "+line)
            return line
        raise TimeoutError("Probe response timeout")
    def within(position,low,high):
        return (position is not None and close_enough(position[:2],checked.start[:2])
                and low-TOLERANCE<=position[2]<=high+TOLERANCE)
    def poll_segment(low,high,*,allow_run,allow_probe):
        abort()
        g._write(port,b"?")
        rr=parse_reading(read(session.clock()+2.))
        if (rr.status.state not in (("Idle","Run") if allow_run else ("Idle",))
            or not within(rr.status.mpos,low,high) or rr.rpm!=0
            or (rr.pins and (not allow_probe or set(rr.pins)!={"P"}))):
            raise ValueError("Unexpected state, position or input during probe")
        return rr
    try:
        # Absolute work-coordinate target; old G54 is verified, G92/TLO are zero.
        send(f"G38.3 G90 G21 Z{checked.target[2]-old[2]:.3f} F{probe_feed:g}\n".encode())
        deadline=session.clock()+max(12.,60*(checked.start[2]-checked.target[2])/probe_feed+8.)
        contact=None
        success=False
        while True:
            line=read(deadline)
            if line.startswith("[PRB:") and contact is None:
                contact,success=parse_probe_report(line)
            elif line=="ok" and contact is not None:
                break
            else:
                raise ValueError("Missing or unexpected probe contact response: "+line)
        descending=False
        if not success:
            # G38.3 reached the bounded endpoint without electrical contact.
            # Do not retry, retract, or alter G54. Confirm fresh position and readback.
            rr=poll_segment(checked.target[2],checked.start[2],allow_run=False,allow_probe=False)
            if not stopped(rr,session.capacities) or not close_enough(rr.status.mpos,checked.target):
                raise ValueError("No-contact endpoint not confirmed")
            actual,rows=offsets(session.query("$#"))
            if actual!=old or {k:v for k,v in rows.items() if k!="PRB"}!={k:v for k,v in old_rows.items() if k!="PRB"}:
                raise ValueError("Offsets changed during unsuccessful probe")
            reported,flag=parse_probe_report("[PRB:"+rows.get("PRB","")+"]")
            if flag or not close_enough(reported,contact,.002):
                raise ValueError("No-contact report readback mismatch")
            final=session.poll(log=True)
            if not stopped(final,session.capacities) or not close_enough(final.status.mpos,checked.target):
                raise ValueError("No-contact final position not confirmed")
            session.log("Guarded approach reached safe Z without contact." if approach else
                        "No contact within selected travel; G54 unchanged; operator reposition required.")
            return NoContact(final,final.status.mpos)
        if not within(contact,checked.target[2],checked.start[2]):
            raise ValueError("Probe contact outside requested segment")
        surface=contact[2]-checked.thickness_mm
        if not envelope.minimum_machine_xyz[2]<=surface<=envelope.maximum_machine_xyz[2]:
            raise ValueError("Calculated surface outside nominal machine envelope")
        rr=poll_segment(checked.target[2],checked.start[2],allow_run=False,allow_probe=True)
        if (not close_enough(rr.status.mpos,contact) or rr.feed!=0
            or (rr.planner_free,rr.rx_free)!=session.capacities):
            raise ValueError("Contact position or stopped buffers not confirmed")
        # Return only to the same authorized Z start, at low feed. No XY movement.
        abort()
        send(f"G53 G90 G21 G1 Z{checked.start[2]:.3f} F{retract_feed:g}\n".encode())
        if read(session.clock()+2.)!="ok":
            raise ValueError("Retract not acknowledged")
        deadline=session.clock()+max(10.,60*(checked.start[2]-checked.target[2])/retract_feed+8.)
        while session.clock()<deadline:
            rr=poll_segment(min(contact[2],rr.status.mpos[2]),checked.start[2],
                            allow_run=True,allow_probe=True)
            if rr.status.state=="Idle":
                if not stopped(rr,session.capacities) or not close_enough(rr.status.mpos,checked.start):
                    raise ValueError("Retract target or released probe not confirmed")
                break
            session.settle(.05)
        else:
            raise TimeoutError("Retract deadline exceeded")
        abort()
        # G53 is non-modal, G90/G21 are unchanged. G1/F30 remain modal.
        actual,rows=offsets(session.query("$#"))
        if actual!=old or {k:v for k,v in rows.items() if k!="PRB"}!={k:v for k,v in old_rows.items() if k!="PRB"}:
            raise ValueError("Offsets changed during probe")
        if not close_enough(parse_contact("[PRB:"+rows.get("PRB","")+"]"),contact,.002):
            raise ValueError("Probe report readback mismatch")
        final=session.poll(log=True)
        if not stopped(final,session.capacities) or not close_enough(final.status.mpos,checked.start):
            raise ValueError("Final stopped position not confirmed")
        return ProbeResult(final,contact,surface,checked.thickness_mm,old)
    except ProbeAlarm as exc:
        # Explicit firmware alarm, not a lost USB transport. Invalidate reference.
        session._notice(str(exc))
        session.log("Probe alarm; no automatic reset, retry, retract or offset write.")
        raise
    except Exception:
        # Never attempt a blind retract after a failure. USB abort is best effort.
        try:
            session.log("TX: Ctrl+X (best effort; physical stop not confirmed)")
            if port.write(b"\x18")!=1:
                raise IOError("Incomplete reset write")
        except Exception as exc:
            session.log("Abort delivery failed: "+str(exc))
        session.log("Probe result invalid. Verify physical stop; no retry or offset write.")
        session.close()
        raise
