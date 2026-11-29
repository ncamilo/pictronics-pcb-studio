"""Single-worker supervised Autolevel backend.

Not wired to the GUI yet. No port opening, arbitrary commands, or G54 writes.
Operator must position at the first grid point and safe Z before authorization.
No-contact stops the scan at the verified endpoint without retry or blind retract.
"""
from dataclasses import dataclass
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

def scan_autolevel(session,envelope,plan,*,authorized,abort_requested,progress=None):
    """Run a bounded grid from an explicitly verified first position.
    A single session worker must exclusively own the port throughout the scan.
    Caller invalidates homing on exceptions or reset; no automatic resume.
    """
    if authorized is not True or session.port is None or not isinstance(plan,ScanPlan):
        raise ValueError("Explicit supervised scan authorization required")
    if parse_grbl_settings(session.settings)!=envelope.profile:
        raise ValueError("Verified homing profile required")
    def abort():
        if abort_requested():
            raise ValueError("Autolevel cancelled; no automatic resume")
    def fresh(expected=None):
        r=session.poll(log=True)
        if not stopped(r,session.capacities):
            raise ValueError("Autolevel requires stopped controller, released inputs and empty buffers")
        if expected is not None and not close_enough(r.status.mpos,expected,.001):
            raise ValueError("Machine position changed unexpectedly")
        if r.status.wco is not None and not close_enough(r.status.wco,old,.001):
            raise ValueError("Work offset changed")
        return r
    abort()
    modal=session.query("$G")
    if len(modal)!=1 or not {"G54","G21","G90","G94","M5"}.issubset(modal[0][4:-1].split()):
        raise ValueError("Autolevel requires G54, G21, G90, G94, spindle off")
    old,_=offsets(session.query("$#"))
    failures=plan.check_machine(envelope,old)
    if failures:
        raise ValueError("; ".join(failures))
    if not 0<plan.max_probe_travel<=10 or not 1<=plan.probe_feed<=20:
        raise ValueError("Initial scan backend: descent <=10 mm, probe feed 1 to 20 mm/min")
    if any(b-a<=2*TOLERANCE for axis in (plan.grid.x,plan.grid.y) for a,b in zip(axis,axis[1:])):
        raise ValueError("Grid spacing must exceed twice the position confirmation tolerance")
    safe=old[2]+plan.z_safe
    low=old[2]+plan.z_min
    r=fresh()
    first=(*[a+b for a,b in zip(plan.first_xy,old[:2])],safe)
    if not close_enough(r.status.mpos[:2],first[:2]) or abs(r.status.mpos[2]-safe)>.002:
        raise ValueError("Position tool at exact first XY and safe work Z before scan")
    samples=[]
    for row,column in plan.scan_indices():
        abort()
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
                             abort_requested=abort_requested,scan_travel=True)
            if abs(r.status.mpos[2]-safe)>.002:
                raise ValueError("Z changed during XY travel")
        if not close_enough(r.status.mpos[:2],target[:2]):
            raise ValueError("Planned point not reached")
        abort()
        current=r.status.mpos
        probe=ProbePlan(current,(*current[:2],low),0.)
        result=supervised_probe(session,envelope,probe,authorized=True,
                                abort_requested=abort_requested,scan_plan=plan,expected_g54=old)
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
    return ScanOutcome(tuple(samples),plan.grid,old,r,"complete")
