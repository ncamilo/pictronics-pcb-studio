"""Single-worker supervised Autolevel backend.

No port opening, arbitrary commands, or G54 writes.
Optional initial upward lift, guarded descent and in-grid positioning require explicit scan authorization.
No-contact stops the scan at the verified endpoint without retry or blind retract.
"""
from dataclasses import dataclass
from math import ceil
from pcb_studio.domain.autolevel import ScanPlan,HeightMap
from pcb_studio.domain.jog_preview import preview_jog
from pcb_studio.domain.machine_profile import parse_grbl_settings
from pcb_studio.infrastructure.cnc.grbl_jog import stopped,close_enough,supervised_jog,MARGIN,TOLERANCE
from pcb_studio.infrastructure.cnc.grbl_probe import ProbePlan,ProbeResult,NoContact,supervised_probe
from pcb_studio.infrastructure.cnc.grbl_work_zero import offsets

@dataclass(frozen=True)
class ScanSample:
    row: int
    column: int
    contact_machine: tuple[float,float,float]
    height: float

@dataclass(frozen=True)
class ScanOutcome:
    samples: tuple[ScanSample,...]
    grid: object
    g54: tuple[float,float,float]
    reading: object
    reason: str

    @property
    def complete(self):
        return self.reason=="complete" and len(self.samples)==self.grid.count

    def height_map(self):
        if not self.complete:
            raise ValueError("Incomplete scan cannot become a compensation map")
        hm=HeightMap(self.grid)
        for s in self.samples:
            hm.set_sample(s.row,s.column,s.height)
        return hm

def scan_autolevel(session,envelope,plan,*,authorized,abort_requested,progress=None,
                   allow_positioning=False,expected_g54=None,expected_start=None):
    """Run a bounded grid from an explicitly verified first position.
    A single session worker must exclusively own the port throughout the scan.
    Caller invalidates homing on exceptions or reset; no automatic resume.
    """
    if authorized is not True or session.port is None or not isinstance(plan,ScanPlan):
        raise ValueError("Explicit supervised scan authorization required")
    if parse_grbl_settings(session.settings)!=envelope.profile:
        raise ValueError("Verified homing profile required")
    scan_deadline=session.clock()+plan.effective_scan_timeout_s
    point_deadline=None
    point_number=0

    def abort():
        if abort_requested():
            raise ValueError("Autolevel cancelled; no automatic resume")
        now=session.clock()
        if now>=scan_deadline:
            raise ValueError("Autolevel total timeout exceeded; no automatic resume")
        if point_deadline is not None and now>=point_deadline:
            raise ValueError(f"Autolevel point {point_number} timeout exceeded; no automatic resume")
    def fresh(expected=None):
        abort()
        r=session.poll(log=True)
        abort()
        if not stopped(r,session.capacities):
            raise ValueError("Autolevel requires stopped controller, released inputs and empty buffers")
        if expected is not None and not close_enough(r.status.mpos,expected,.001):
            raise ValueError("Machine position changed unexpectedly")
        if r.status.wco is not None and not close_enough(r.status.wco,old,.001):
            raise ValueError("Work offset changed")
        return r
    abort()
    modal=session.query("$G")
    abort()
    if len(modal)!=1 or not {"G54","G21","G90","G94","M5"}.issubset(modal[0][4:-1].split()):
        raise ValueError("Autolevel requires G54, G21, G90, G94, spindle off")
    old,_=offsets(session.query("$#"))
    abort()
    if expected_g54 is not None and not close_enough(old,expected_g54,.001):
        raise ValueError("G54 changed since scan confirmation")
    failures=plan.check_machine(envelope,old)
    if failures:
        raise ValueError("; ".join(failures))
    if not 0<plan.max_probe_travel<=10 or not 1<=plan.probe_feed<=20:
        raise ValueError("Initial scan backend: descent <=10 mm, probe feed 1 to 20 mm/min")
    if any(b-a<=2*TOLERANCE for axis in (plan.grid.x,plan.grid.y) for a,b in zip(axis,axis[1:])):
        raise ValueError("Grid spacing must exceed twice the position confirmation tolerance")
    safe=old[2]+plan.z_safe
    low=old[2]+plan.z_min
    r=fresh(expected_start)
    first=(*[a+b for a,b in zip(plan.first_xy,old[:2])],safe)
    if allow_positioning is True:
        pos=r.status.mpos
        if any(not lo+off-TOLERANCE<=v<=hi+off+TOLERANCE for v,lo,hi,off in zip(
                pos[:2],(plan.grid.x[0],plan.grid.y[0]),(plan.grid.x[-1],plan.grid.y[-1]),old[:2])):
            raise ValueError("Position tool inside selected grid before scan")
        if pos[2]>safe+10:
            raise ValueError("Tool is more than 10 mm above safe Z; jog closer before scan")
        if pos[2]<low:
            raise ValueError("Initial tool position below search limit")
        if safe-pos[2]>.002:
            abort()
            lift=preview_jog(envelope,pos,"Z",round(safe-pos[2],3),plan.retract_feed,margin_mm=MARGIN)
            r=supervised_jog(session,envelope,lift,authorized=True,
                             abort_requested=abort,scan_travel=True)
        if r.status.mpos[2]>safe+.002:
            # Move at the already higher clearance height to the first grid XY,
            # then approach safe Z using G38.3 rather than a blind rapid descent.
            high=r.status.mpos[2]
            if not plan.scan_timeout_s:
                scan_deadline+=ceil(60*((high-safe)/plan.probe_feed+
                                        (high-safe)/plan.retract_feed)+30)
            for i,axis in enumerate("XY"):
                abort()
                delta=round(first[i]-r.status.mpos[i],3)
                if abs(delta)<=TOLERANCE:
                    continue
                move=preview_jog(envelope,r.status.mpos,axis,delta,plan.xy_feed,margin_mm=MARGIN)
                r=supervised_jog(session,envelope,move,authorized=True,
                                 abort_requested=abort,scan_travel=True)
                if abs(r.status.mpos[2]-high)>.002:
                    raise ValueError("Height changed during initial XY positioning")
            if not close_enough(r.status.mpos[:2],first[:2]):
                raise ValueError("First XY not confirmed for guarded approach")
            approach=ProbePlan(r.status.mpos,(*r.status.mpos[:2],safe),0.)
            result=supervised_probe(session,envelope,approach,authorized=True,
                        abort_requested=abort,scan_plan=plan,expected_g54=old,approach=True)
            abort()
            if not isinstance(result,NoContact):
                raise ValueError("Contact above safe Z; scan stopped. Increase clearance and verify PCB zero")
            r=result.reading
            if not stopped(r,session.capacities) or not close_enough(r.status.mpos[:2],first[:2]):
                raise ValueError("Guarded approach endpoint not confirmed")
        if abs(r.status.mpos[2]-safe)>.002:
            raise ValueError("Initial safe Z not confirmed")
    elif not close_enough(r.status.mpos[:2],first[:2]) or abs(r.status.mpos[2]-safe)>.002:
        raise ValueError("Position tool at exact first XY and safe work Z before scan")
    samples=[]
    for row,column in plan.scan_indices():
        abort()
        point_number=len(samples)+1
        point_deadline=session.clock()+plan.effective_point_timeout_s
        r=fresh(r.status.mpos)
        target=(old[0]+plan.grid.x[column],old[1]+plan.grid.y[row],safe)
        if abs(r.status.mpos[2]-safe)>.002:
            raise ValueError("Safe Z not confirmed before XY travel")
        # Serpentine neighbors differ in only one nominal axis. Any correction
        # of a small positioning error is done at the same safe height.
        for i,axis in enumerate("XY"):
            abort()
            delta=round(target[i]-r.status.mpos[i],3)
            if abs(delta)<=TOLERANCE:
                continue
            preview=preview_jog(envelope,r.status.mpos,axis,delta,plan.xy_feed,margin_mm=MARGIN)
            r=supervised_jog(session,envelope,preview,authorized=True,
                             abort_requested=abort,scan_travel=True)
            if abs(r.status.mpos[2]-safe)>.002:
                raise ValueError("Z changed during XY travel")
        if not close_enough(r.status.mpos[:2],target[:2]):
            raise ValueError("Planned point not reached")
        abort()
        current=r.status.mpos
        probe=ProbePlan(current,(*current[:2],low),0.)
        result=supervised_probe(session,envelope,probe,authorized=True,
                                abort_requested=abort,scan_plan=plan,expected_g54=old)
        abort()
        if isinstance(result,NoContact):
            return ScanOutcome(tuple(samples),plan.grid,old,result.reading,"no contact")
        if (not isinstance(result,ProbeResult) or result.thickness_mm!=0
                or not close_enough(result.g54_before,old,.001)
                or not close_enough(result.contact[:2],target[:2])
                or not low<=result.contact[2]<=safe
                or not stopped(result.reading,session.capacities)
                or not close_enough(result.reading.status.mpos[:2],target[:2])
                or abs(result.reading.status.mpos[2]-safe)>.002):
            raise ValueError("Probe sample or safe retract not confirmed")
        r=result.reading
        sample=ScanSample(row,column,result.contact,result.contact[2]-old[2])
        samples.append(sample)
        if progress is not None:
            progress(sample,len(samples),plan.grid.count,r)
        abort()
        point_deadline=None
    # Match bCNC's return to the first point at verified safe Z.
    # Keep the last point deadline cleared; the total deadline still applies.
    for i,axis in enumerate("XY"):
        abort()
        delta=round(first[i]-r.status.mpos[i],3)
        if abs(delta)<=TOLERANCE:
            continue
        move=preview_jog(envelope,r.status.mpos,axis,delta,plan.xy_feed,margin_mm=MARGIN)
        r=supervised_jog(session,envelope,move,authorized=True,
                         abort_requested=abort,scan_travel=True)
        if abs(r.status.mpos[2]-safe)>.002:
            raise ValueError("Safe Z changed during final return")
    r=fresh(r.status.mpos)
    if not close_enough(r.status.mpos,first):
        raise ValueError("Final first-point return not confirmed")
    return ScanOutcome(tuple(samples),plan.grid,old,r,"complete")


def repeatability(reference,current):
    """Compare complete raw measurements, never normalized maps."""
    if not reference.complete or not current.complete or reference.grid!=current.grid or reference.g54!=current.g54:
        raise ValueError("Repeatability requires complete matching grids and G54")
    a={(s.row,s.column):s.height for s in reference.samples}
    b={(s.row,s.column):s.height for s in current.samples}
    if a.keys()!=b.keys() or len(a)!=reference.grid.count:
        raise ValueError("Mismatched sample coordinates")
    delta=[b[k]-a[k] for k in a]
    return max(abs(v) for v in delta),(sum(v*v for v in delta)/len(delta))**.5,sum(delta)/len(delta)


@dataclass(frozen=True)
class ScanRecord:
    number: int
    completed_at: str
    plan: ScanPlan
    outcome: ScanOutcome
    reference_number: int

def scan_history_csv(records):
    """Raw, completed measurements in acquisition order, independent of map zero."""
    import csv
    from io import StringIO
    output=StringIO(newline="")
    writer=csv.writer(output,lineterminator="\n")
    writer.writerow(("scan","completed_at_utc","reference_scan","method","row","column",
        "planned_x_mm","planned_y_mm","machine_x_mm","machine_y_mm","machine_z_mm",
        "work_z_mm","g54_x_mm","g54_y_mm","g54_z_mm","z_min_mm","z_safe_mm",
        "probe_feed_mm_min","xy_feed_mm_min","retract_feed_mm_min","start_corner"))
    for record in records:
        p,o=record.plan,record.outcome
        if not o.complete or p.grid!=o.grid:
            raise ValueError("Only complete scans with matching grid can be exported")
        for s in o.samples:
            writer.writerow((record.number,record.completed_at,record.reference_number,"direct PCB contact",
                s.row,s.column,f"{p.grid.x[s.column]:.6f}",f"{p.grid.y[s.row]:.6f}",
                *(f"{v:.6f}" for v in s.contact_machine),f"{s.height:.6f}",
                *(f"{v:.6f}" for v in o.g54),p.z_min,p.z_safe,p.probe_feed,
                p.xy_feed,p.retract_feed,p.start_corner))
    return output.getvalue()
