"""Explicit, one-shot supervised GRBL homing in an existing USB session.

Not a safety interlock. No generic motion commands, unlock or firmware writes.
GRBL 1.1 may ignore '?' during homing; wait for the final line response.
"""
from pcb_studio.domain.machine_profile import parse_grbl_settings
from pcb_studio.infrastructure.cnc import grbl_inspector as g

HOMING_TIMEOUT=180.


def supervised_home(session,*,authorized,abort_requested,timeout=HOMING_TIMEOUT):
    if authorized is not True or session.port is None:
        raise ValueError("Explicit supervised homing authorization required")
    if not 0<timeout<=600:
        raise ValueError("Invalid homing deadline")
    def check_abort():
        if abort_requested():
            raise ValueError("Homing cancelled")
    def ready():
        check_abort()
        r=session.poll(log=True)
        if r.status.state not in ("Alarm","Idle") or r.pins or r.rpm!=0 or r.feed!=0:
            raise ValueError("Homing requires stopped controller and no reported active inputs")
        return r
    ready()
    build=session.query("$I")
    if not any(row.startswith("[VER:1.1") for row in build) or not session.capacities:
        raise ValueError("GRBL 1.1 with reported capacities required")
    check_abort()
    session.query("$$")
    profile=parse_grbl_settings(session.settings)
    if not profile.homing or not profile.hard_limits or profile.laser_mode:
        raise ValueError("Homing and hard limits must be enabled; laser mode must be off")
    check_abort()
    modal=session.query("$G")
    if len(modal)!=1 or "M5" not in modal[0][4:-1].split():
        raise ValueError("Spindle-off modal state required")
    check_abort()
    startup=session.query("$N")
    if len(startup)!=2 or set(startup)!={"$N0=","$N1="}:
        raise ValueError("Nonempty or unknown startup blocks; homing not sent")
    r=ready()
    if (r.planner_free,r.rx_free)!=session.capacities:
        raise ValueError("Expected both controller buffers to be empty")
    check_abort()
    port=session.port
    started=False
    try:
        session.log("TX: $H (supervised physical homing)")
        started=True  # even a partial write leaves outcome uncertain
        if port.write(b"$H\n")!=3:
            raise IOError("Incomplete homing write")
        deadline=session.clock()+timeout
        total=0
        while session.clock()<deadline:
            check_abort()
            try:
                line=session.reader.line(min(deadline,session.clock()+.2))
            except TimeoutError:
                continue
            session.log("RX: "+line)
            total+=len(line)+1
            if total>g.MAX_RESPONSE:
                raise ValueError("Excessive homing response")
            if line=="ok":
                check_abort()
                result=session.poll(log=True)
                if result.status.state!="Idle" or result.status.mpos is None or result.pins:
                    raise ValueError("Homing acknowledgement without clean Idle machine position")
                return result
            if line.startswith(("ALARM:","error:","Grbl ")):
                raise ValueError("Homing failed: "+line)
            if line.startswith("<"):
                if g.parse_status(line).state not in ("Home","Idle"):
                    raise ValueError("Unexpected state during homing")
            elif line not in (">:ok","") and not line.startswith("[MSG:"):
                raise ValueError("Unexpected homing reply: "+line)
        raise TimeoutError("Homing deadline exceeded")
    except Exception:
        if started:
            # Dedicated abort only, never sent through the ordinary query API.
            # The transport may have failed; delivery and physical stop are NOT assured.
            try:
                session.log("TX: Ctrl+X (best-effort homing abort; stop not confirmed)")
                if port.write(b"\x18")!=1:
                    raise IOError("Incomplete reset write")
            except Exception as exc:
                session.log("Abort delivery failed: "+str(exc))
            session.log("Position unknown. Use physical emergency stop if needed; do not resume.")
        session.close()
        raise
