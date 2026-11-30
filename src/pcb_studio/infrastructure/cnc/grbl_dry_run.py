"""First supervised physical dry-run backend. No UI execution entry point yet.

Exclusive existing QuerySession owner only. No spindle, Z moves, offset writes,
rapid motion, arbitrary G-code, automatic approach, resume or retry.
"""
from dataclasses import dataclass
from math import hypot
from pcb_studio.infrastructure.cnc.dry_run_plan import DryRunPlan
from pcb_studio.infrastructure.cnc.dry_run_preflight import check_live_preflight,require
from pcb_studio.infrastructure.cnc.grbl_jog import stopped,close_enough,TOLERANCE
from pcb_studio.infrastructure.cnc.grbl_work_zero import offsets
from pcb_studio.infrastructure.cnc.grbl_monitor import parse_reading
from pcb_studio.infrastructure.cnc import grbl_inspector as g
from pcb_studio.domain.motion_timing import segment_timing

@dataclass(frozen=True)
class DryRunResult:
    reading: object
    completed: int
    total: int

def run_dry_xy(session,envelope,plan,*,authorized,abort_requested,progress=None):
    require(authorized is True and isinstance(plan,DryRunPlan),"Explicit dry-run authorization required")
    def abort():
        if abort_requested():
            raise ValueError("Dry run cancelled; no automatic resume")
    abort()
    pre=check_live_preflight(session,envelope,plan.request)
    abort()
    r=pre.reading
    caps=pre.capacities
    z=r.status.mpos[2]
    # Use the verified live offset, within the preflight tolerance.
    offset=tuple(a-b for a,b in zip(pre.start_machine,plan.request.start))
    port=session.port
    moved=False
    completed=0
    def validate(raw,start,target):
        reading=parse_reading(raw)
        p=reading.status.mpos
        require(reading.status.state in ("Idle","Run") and not reading.pins
                and reading.rpm==0 and p is not None,"Unexpected dry-run state, spindle or input")
        require(abs(p[2]-z)<=.002,"Z changed during XY-only dry run")
        require(reading.status.wco is None or close_enough(reading.status.wco,offset,.001),"WCO changed")
        for v,a,b in zip(p[:2],start[:2],target[:2]):
            require(min(a,b)-TOLERANCE<=v<=max(a,b)+TOLERANCE,"Position outside requested XY segment")
        dx,dy=target[0]-start[0],target[1]-start[1]
        length=hypot(dx,dy)
        if length>TOLERANCE:
            require(abs((p[0]-start[0])*dy-(p[1]-start[1])*dx)/length<=TOLERANCE,
                    "Position deviates from XY segment")
        return reading
    try:
        for xy in plan.points:
            abort()
            start=r.status.mpos
            target=(xy[0]+offset[0],xy[1]+offset[1],z)
            require(stopped(r,caps),"Previous movement not confirmed stopped")
            # G53 is nonmodal, machine-coordinate XY only, with bounded feed.
            command=f"G53 G90 G21 G1 X{target[0]:.6f} Y{target[1]:.6f} F{plan.feed:.6f}\n".encode("ascii")
            require(len(command)<=caps[1],"Dry-run command exceeds reported RX capacity")
            deadline=session.clock()+max(10.,segment_timing(envelope.profile,start,target,plan.feed).stop_to_stop_seconds+8.)
            total=0
            def line(until):
                nonlocal total
                while session.clock()<until:
                    abort()
                    try:
                        value=session.reader.line(min(until,session.clock()+.15))
                    except TimeoutError:
                        continue
                    total+=len(value)+1
                    require(total<=g.MAX_RESPONSE,"Excessive dry-run response")
                    return value
                raise TimeoutError("Dry-run response timeout")
            moved=True  # A partial or failed write can still cause motion.
            session.log("TX: "+command.decode().strip())
            if port.write(command)!=len(command):
                raise IOError("Incomplete dry-run write")
            ack_until=min(deadline,session.clock()+2.)
            while True:
                value=line(ack_until)
                if value=="ok":
                    break
                if value.startswith("<"):
                    validate(value,start,target)
                else:
                    raise ValueError("Dry-run command rejected: "+value)
            while session.clock()<deadline:
                abort()
                g._write(port,b"?")
                value=line(min(deadline,session.clock()+2.))
                r=validate(value,start,target)
                if r.status.state=="Idle":
                    require(stopped(r,caps) and close_enough(r.status.mpos,target),
                            "Dry-run endpoint or empty buffers not confirmed")
                    break
                session.settle(.05)
            else:
                raise TimeoutError("Dry-run motion deadline exceeded")
            session.latest=r
            completed+=1
            if progress:
                progress(completed,len(plan.points),r)
            abort()
        actual,_=offsets(session.query("$#"))
        require(close_enough(actual,offset,.001),"Final G54 differs")
        modal=session.query("$G")
        require(len(modal)==1 and {"G54","G21","G90","G94","M5","M9"}.issubset(modal[0][4:-1].split()),
                "Final modal state differs")
        final=session.poll(log=True)
        require(stopped(final,caps) and close_enough(final.status.mpos,r.status.mpos,.002)
                and abs(final.status.mpos[2]-z)<=.002,"Final stopped position not confirmed")
        abort()
        return DryRunResult(final,completed,len(plan.points))
    except Exception:
        if moved:
            # Best effort only: a lost link cannot guarantee physical stop.
            for data in (b"!",b"\x18"):
                try:
                    if port.write(data)!=len(data):
                        raise IOError("Incomplete abort write")
                except Exception as exc:
                    session.log("Abort delivery failed: "+str(exc))
            session.log("Dry run interrupted; physical stop not guaranteed. Verify machine and home again.")
            session.close()
        raise
