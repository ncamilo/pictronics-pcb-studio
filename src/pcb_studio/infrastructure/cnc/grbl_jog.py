"""Supervised, single-increment GRBL 1.1 jog. Never a physical safety interlock."""
from dataclasses import dataclass
from pcb_studio.domain.machine_profile import MachineEnvelope,parse_grbl_settings
from pcb_studio.domain.jog_preview import preview_jog
from pcb_studio.infrastructure.cnc import grbl_inspector as g
from pcb_studio.infrastructure.cnc.grbl_monitor import parse_reading

INCREMENTS=(.1,.5,1.,5.,10.)
MARGIN=1.
TOLERANCE=.025

def close_enough(a,b,tolerance=TOLERANCE):
    return a is not None and b is not None and all(abs(x-y)<=tolerance for x,y in zip(a,b))

def envelope_from_home(settings,position):
    """Only accept the standard negative-coordinate convention confirmed by home."""
    p=parse_grbl_settings(settings)
    if not p.homing or not p.hard_limits or p.laser_mode or dict(p.settings).get(13)!=0:
        raise ValueError("Jog requires homing, hard limits, milling mode and mm status reports")
    expected=tuple(-a.travel_mm+p.homing_pull_off_mm if p.homing_direction_mask&(1<<i)
                   else -p.homing_pull_off_mm for i,a in enumerate(p.axes))
    if not close_enough(position,expected):
        raise ValueError("Homing position does not match the standard negative machine envelope")
    return MachineEnvelope(p,tuple(-v for v in p.travel_mm))

def make_preview(envelope,start,axis,delta):
    if axis not in "XYZ" or len(axis)!=1 or type(delta) not in (float,int) or abs(delta) not in INCREMENTS:
        raise ValueError("Only a single axis and 0.1, 0.5, 1, 5 or 10 mm increments are allowed")
    feed=(120. if axis=="Z" else 300.) if abs(delta)>=5 else (30. if axis=="Z" else 60.)
    feed=min(feed,envelope.profile.axes["XYZ".index(axis)].max_rate_mm_min)
    return preview_jog(envelope,start,axis,delta,feed,margin_mm=MARGIN)

def stopped(r,capacities):
    return (r.status.state=="Idle" and r.status.mpos is not None and not r.pins
            and r.rpm==0 and r.feed==0 and capacities is not None
            and (r.planner_free,r.rx_free)==capacities)

def supervised_jog(session,envelope,preview,*,authorized,abort_requested,scan_travel=False):
    """Requires a session-specific home envelope and explicitly confirmed preview.
    The worker owns the serial port. ACK alone never means movement completed.
    """
    if authorized is not True or session.port is None:
        raise ValueError("Explicit supervised jog authorization required")
    def abort():
        if abort_requested():
            raise ValueError("Jog cancelled; position not confirmed")
    abort()
    if envelope_from_home(session.settings,tuple(
            -a.travel_mm+envelope.profile.homing_pull_off_mm
            if envelope.profile.homing_direction_mask&(1<<i) else -envelope.profile.homing_pull_off_mm
            for i,a in enumerate(envelope.profile.axes)))!=envelope:
        raise ValueError("Session settings differ from homing profile")
    modal=session.query("$G")
    if len(modal)!=1 or "M5" not in modal[0][4:-1].split():
        raise ValueError("Spindle-off modal state required")
    r=session.poll(log=True)
    if not stopped(r,session.capacities) or not close_enough(r.status.mpos,preview.start,.001):
        raise ValueError("Stopped machine position or buffer state changed; jog not sent")
    k="XYZ".index(preview.axis)
    delta=round(preview.target[k]-preview.start[k],6)
    if scan_travel is True:
        if preview.axis not in ("X","Y") and not (preview.axis=="Z" and delta>0):
            raise ValueError("Scan travel permits XY or upward Z only")
        checked=preview_jog(envelope,r.status.mpos,preview.axis,delta,preview.feed_mm_min,margin_mm=MARGIN)
    else:
        checked=make_preview(envelope,r.status.mpos,preview.axis,delta)
    if not close_enough(checked.target,preview.target,.001):
        raise ValueError("Jog target changed; jog not sent")
    abort()
    command=f"$J=G91 G21 {checked.axis}{delta:.3f} F{checked.feed_mm_min:g}\n".encode("ascii")
    port=session.port
    try:
        session.log("TX: "+command.decode().strip())
        if port.write(command)!=len(command):
            raise IOError("Incomplete jog write")
        deadline=session.clock()+max(10.,abs(delta)*60./checked.feed_mm_min+8.)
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
                if total>g.MAX_RESPONSE:
                    raise ValueError("Excessive jog response")
                session.log("RX: "+value)
                return value
            raise TimeoutError("Jog response timeout")
        def status(value):
            rr=parse_reading(value)
            if rr.status.state not in ("Idle","Jog") or rr.pins or (rr.rpm is not None and rr.rpm!=0):
                raise ValueError("Unexpected state or input during jog")
            if rr.status.mpos is None:
                raise ValueError("Missing machine position during jog")
            for x,a,b in zip(rr.status.mpos,checked.start,checked.target):
                if x<min(a,b)-TOLERANCE or x>max(a,b)+TOLERANCE:
                    raise ValueError("Reported position outside requested jog segment")
            return rr
        while True:
            value=line(min(deadline,session.clock()+2.))
            if value=="ok":
                break
            if value.startswith("<"):
                status(value)
            else:
                raise ValueError("Jog rejected or interrupted: "+value)
        while session.clock()<deadline:
            abort()
            g._write(port,b"?")
            until=min(deadline,session.clock()+2.)
            value=line(until)
            if not value.startswith("<"):
                raise ValueError("Unexpected jog status response: "+value)
            rr=status(value)
            if rr.status.state=="Idle":
                if not stopped(rr,session.capacities) or not close_enough(rr.status.mpos,checked.target):
                    raise ValueError("Jog ended without confirmed target and empty buffers")
                abort()
                session.latest=rr
                return rr
            session.settle(.05)
        raise TimeoutError("Jog completion deadline exceeded")
    except Exception:
        # Best-effort only; a lost link cannot guarantee a physical stop.
        # Reset also invalidates reference and prevents a late queued jog.
        for data,label in ((b"\x85","Jog Cancel"),(b"\x18","Ctrl+X")):
            try:
                session.log("TX: "+label+" (best effort; stop not confirmed)")
                if port.write(data)!=len(data):
                    raise IOError("Incomplete abort write")
            except Exception as exc:
                session.log("Abort delivery failed: "+str(exc))
        session.log("Reference invalidated. Verify physical stop; use emergency stop if necessary.")
        session.close()
        raise
