"""Explicit G54 work-zero update. No movement or arbitrary G-code.
Verify persistent write by reading parameters again; never retry on uncertainty.
"""
from dataclasses import dataclass
from math import isfinite
from pcb_studio.domain.machine_profile import parse_grbl_settings
from pcb_studio.infrastructure.cnc.grbl_jog import stopped,close_enough

AXES=("X","Y","Z","XY","XYZ")
TOL=.002

@dataclass(frozen=True)
class ZeroResult:
    reading: object
    g54: tuple[float,float,float]
    wpos: tuple[float,float,float]

def offsets(rows):
    values={}
    for row in rows:
        if not row.startswith("[") or not row.endswith("]"):
            raise ValueError("Malformed offset response")
        key,sep,raw=row[1:-1].partition(":")
        if not sep or key in values:
            raise ValueError("Duplicate or invalid offset field")
        values[key]=raw
    def coords(key,n):
        if key not in values:
            raise ValueError("Missing "+key)
        v=tuple(float(s) for s in values[key].split(","))
        if len(v)!=n or not all(isfinite(x) and abs(x)<=1e6 for x in v):
            raise ValueError("Invalid "+key+" offset")
        return v
    for key in ("G54","G55","G56","G57","G58","G59","G92"):
        coords(key,3)
    if coords("G92",3)!=(0.,0.,0.) or coords("TLO",1)!=(0.,):
        raise ValueError("G92 and tool length offset must both be zero; no automatic clearing")
    return coords("G54",3),values

def set_work_zero(session,envelope,axes,expected_position,*,authorized,probe_result=None):
    if authorized is not True or session.port is None or axes not in AXES:
        raise ValueError("Explicit authorized G54 zero operation required")
    if parse_grbl_settings(session.settings)!=envelope.profile or dict(envelope.profile.settings).get(13)!=0:
        raise ValueError("Verified mm homing profile required")
    modal=session.query("$G")
    if len(modal)!=1:
        raise ValueError("Expected one modal report")
    words=set(modal[0][4:-1].split())
    if not {"G54","G21","G90","M5"}.issubset(words):
        raise ValueError("Requires active G54, millimeters, absolute mode and spindle off")
    old,old_rows=offsets(session.query("$#"))
    reading=session.poll(log=True)
    pos=reading.status.mpos
    if not stopped(reading,session.capacities) or not close_enough(pos,expected_position,.001):
        raise ValueError("Stopped machine position changed; zero not written")
    if any(x<lo or x>hi for x,lo,hi in zip(pos,envelope.minimum_machine_xyz,envelope.maximum_machine_xyz)):
        raise ValueError("Position outside nominal envelope")
    if reading.status.wco is not None and not close_enough(reading.status.wco,old,TOL):
        raise ValueError("Reported WCO differs from G54")
    if probe_result is None:
        expected=tuple(pos[i] if a in axes else old[i] for i,a in enumerate("XYZ"))
        command=("G10 L20 P1 "+" ".join(a+"0" for a in axes)+"\n").encode("ascii")
    else:
        from pcb_studio.infrastructure.cnc.grbl_probe import ProbeResult,parse_contact
        if axes!="Z" or not isinstance(probe_result,ProbeResult):
            raise ValueError("Successful probe result required")
        if not close_enough(pos,probe_result.reading.status.mpos,.001) or not close_enough(old,probe_result.g54_before,TOL):
            raise ValueError("Probe result stale: position or G54 changed")
        if not close_enough(parse_contact("[PRB:"+old_rows.get("PRB","")+"]"),probe_result.contact,TOL):
            raise ValueError("Probe readback changed; measure again")
        thickness=probe_result.thickness_mm
        surface=probe_result.surface_z
        if (not isfinite(thickness) or not 0<=thickness<=25 or not isfinite(surface)
            or abs(surface-(probe_result.contact[2]-thickness))>TOL
            or not envelope.minimum_machine_xyz[2]<=surface<=envelope.maximum_machine_xyz[2]):
            raise ValueError("Invalid compensated surface")
        target_z=float(f"{surface:.3f}")
        expected=(old[0],old[1],target_z)
        command=f"G10 L2 P1 Z{target_z:.3f}\n".encode("ascii")
    try:
        session.log("TX: "+command.decode().strip()+" (persistent G54 update; no motion)")
        if session.port.write(command)!=len(command):
            raise IOError("Incomplete G54 write")
        reply=session.reader.line(session.clock()+3.)
        session.log("RX: "+reply)
        if reply!="ok":
            raise ValueError("G54 write not acknowledged: "+reply)
        actual,rows=offsets(session.query("$#"))
        if not close_enough(actual,expected,TOL):
            raise ValueError("G54 readback differs from requested zero")
        if {k:v for k,v in rows.items() if k!="G54"}!={k:v for k,v in old_rows.items() if k!="G54"}:
            raise ValueError("Other reported coordinate parameters changed")
        final=session.poll(log=True)
        if not stopped(final,session.capacities) or not close_enough(final.status.mpos,pos,.001):
            raise ValueError("Machine position or state changed during zero update")
        if final.status.wco is not None and not close_enough(final.status.wco,actual,TOL):
            raise ValueError("Final WCO does not agree with verified G54")
        return ZeroResult(final,actual,tuple(x-y for x,y in zip(final.status.mpos,actual)))
    except Exception:
        session.log("G54 outcome uncertain. Read parameters before another operation; no automatic retry.")
        session.close()
        raise


def apply_probe_zero(session,envelope,result,*,authorized):
    from pcb_studio.infrastructure.cnc.grbl_probe import ProbeResult
    if not isinstance(result,ProbeResult):
        raise ValueError("Successful probe result required")
    return set_work_zero(session,envelope,"Z",result.reading.status.mpos,
                         authorized=authorized,probe_result=result)
