"""Read-only preflight for a future constant-clearance dry run.

The portable request describes bounds, not executable movements or approval.
It cannot establish that the board, tool, fixture or map remain unchanged.
No physical command other than the existing whitelisted read queries.
"""
from dataclasses import dataclass,asdict
from hashlib import sha256
import json
from pathlib import Path
import re
from pcb_studio.domain.machine_profile import parse_grbl_settings,MachineEnvelope,xyz,finite,check_work_bounds
from pcb_studio.infrastructure.cam.autolevel_simulation import Simulation
from pcb_studio.infrastructure.cnc.grbl_jog import stopped,close_enough,MARGIN
from pcb_studio.infrastructure.cnc.grbl_work_zero import offsets

FORMAT="pictronics-dry-run-preflight"
MAX_BYTES=65536
TOL=.001
HEX=re.compile(r"[0-9a-f]{64}")

def require(ok,message):
    if not ok:
        raise ValueError(message)

@dataclass(frozen=True)
class PreflightRequest:
    source_sha256: str
    map_sha256: str
    settings: str
    lower: tuple
    g54: tuple
    start: tuple
    bounds: tuple
    surface_max: float
    synthetic: bool=False

    def __post_init__(self):
        require(type(self.synthetic) is bool,"Invalid request provenance")
        require(all(isinstance(v,str) and HEX.fullmatch(v) for v in (self.source_sha256,self.map_sha256)),
                "Invalid source or map fingerprint")
        profile=parse_grbl_settings(self.settings)
        env=MachineEnvelope(profile,xyz(self.lower))
        xyz(self.g54)
        xyz(self.start)
        require(type(self.bounds) is tuple and len(self.bounds)==6 and all(finite(v) for v in self.bounds),
                "Invalid work bounds")
        lo,hi=self.bounds[:3],self.bounds[3:]
        require(all(a<=x<=b for a,x,b in zip(lo,self.start,hi)) and lo[2]==hi[2]==self.start[2],
                "Dry-run bounds must be at one clearance Z")
        require(finite(self.surface_max) and self.start[2]>max(0.,self.surface_max),
                "Dry-run clearance must exceed the recorded surface")
        require_margin(env,self.bounds,self.g54)

def require_margin(envelope,bounds,g54):
    report=check_work_bounds(envelope,bounds,g54)
    require(report.within_envelope,"Dry-run work bounds outside nominal envelope")
    lo,hi=report.machine_bounds[:3],report.machine_bounds[3:]
    require(all(a>=mn+MARGIN and b<=mx-MARGIN for a,b,mn,mx in
                zip(lo,hi,envelope.minimum_machine_xyz,envelope.maximum_machine_xyz)),
            "Dry-run bounds violate 1 mm nominal margin")
    return report.machine_bounds

def make_request(review,snapshot,simulation,envelope):
    require(isinstance(simulation,Simulation) and simulation.limit_report.within_envelope
            and bool(simulation.moves),"Within-envelope simulation required")
    # Recompute with the exact supplied inputs; do not trust stale GUI state.
    from pcb_studio.infrastructure.cam.autolevel_simulation import simulate_review
    require(simulate_review(review,snapshot,envelope)==simulation,"Simulation inputs changed")
    pos=simulation.initial
    lo=list(pos)
    hi=list(pos)
    for move in simulation.moves:
        for i in (0,1):
            lo[i]=min(lo[i],move.end[i])
            hi[i]=max(hi[i],move.end[i])
    payload=json.dumps(snapshot.to_dict(),sort_keys=True,allow_nan=False,separators=(",",":"))
    settings="\n".join(f"${k}={v:.15g}" for k,v in envelope.profile.settings)
    return PreflightRequest(review.preview.source_sha256,sha256(payload.encode("utf-8")).hexdigest(),
        settings,envelope.minimum_machine_xyz,snapshot.g54,pos,tuple(lo+hi),max(snapshot.heights),synthetic=snapshot.synthetic)

def save_request(path,request):
    require(isinstance(request,PreflightRequest),"Preflight request required")
    data=json.dumps({"format":FORMAT,"version":1,**asdict(request)},allow_nan=False,indent=2)
    require(len(data.encode("utf-8"))<=MAX_BYTES,"Request too large")
    with Path(path).open("x",encoding="utf-8",newline="\n") as stream:
        stream.write(data+"\n")

def load_request(path):
    with Path(path).open("rb") as stream:
        raw=stream.read(MAX_BYTES+1)
    require(len(raw)<=MAX_BYTES,"Request too large")
    def unique(pairs):
        obj={}
        for k,v in pairs:
            require(k not in obj,"Duplicate request field")
            obj[k]=v
        return obj
    try:
        d=json.loads(raw,object_pairs_hook=unique)
        require(type(d) is dict and d.get("format")==FORMAT and type(d.get("version")) is int
                and d["version"]==1,"Unsupported preflight request")
        d.pop("format")
        d.pop("version")
        for k in ("lower","g54","start","bounds"):
            require(type(d[k]) is list,"Expected coordinate array")
            d[k]=tuple(d[k])
        return PreflightRequest(**d)
    except (KeyError,TypeError,OverflowError,RecursionError) as exc:
        raise ValueError("Malformed preflight request") from exc

@dataclass(frozen=True)
class PreflightReport:
    reading: object
    start_machine: tuple
    actual_machine: tuple
    bounds_machine: tuple
    capacities: tuple

def check_live_preflight(session,envelope,request):
    """Check current USB session without any motion or persistent writes."""
    require(isinstance(request,PreflightRequest) and isinstance(envelope,MachineEnvelope)
            and session.port is not None,"Current verified home and preflight request required")
    require(not request.synthetic,"Synthetic demo is offline only; no physical execution")
    expected=parse_grbl_settings(request.settings)
    require(expected==envelope.profile and request.lower==envelope.minimum_machine_xyz,
            "Saved machine profile differs from verified homing profile")
    caps=session.capacities
    require(caps is not None and parse_grbl_settings(session.settings)==expected,"Session settings not verified")
    before=session.poll(log=True)
    require(stopped(before,caps),"Controller must be Idle, stopped, with inputs released and empty buffers")
    session.query("$$")
    require(parse_grbl_settings(session.settings)==expected,"Fresh GRBL settings changed")
    session.query("$I")
    require(session.capacities==caps,"Reported buffer capacities changed")
    modal=session.query("$G")
    require(len(modal)==1 and modal[0].startswith("[GC:") and modal[0].endswith("]"),
            "Invalid modal report")
    words=set(modal[0][4:-1].split())
    require({"G54","G17","G21","G90","G94","M5","M9"}.issubset(words),
            "Requires G54 G17 G21 G90 G94 M5 M9")
    actual,_=offsets(session.query("$#"))
    require(close_enough(actual,request.g54,TOL),"G54 differs from acquisition")
    final=session.poll(log=True)
    require(stopped(final,caps),"Final controller state not stopped or buffers not empty")
    require(close_enough(final.status.mpos,before.status.mpos,TOL),"Position changed during preflight")
    for r in (before,final):
        require(r.status.wco is None or close_enough(r.status.wco,actual,TOL),"WCO differs from G54")
    target=tuple(a+b for a,b in zip(request.start,actual))
    pos=final.status.mpos
    require(close_enough(pos[:2],target[:2],.025) and abs(pos[2]-target[2])<=.002,
            f"Position tool manually at required work start {request.start} (no automatic approach)")
    bounds=require_margin(envelope,request.bounds,actual)
    return PreflightReport(final,target,pos,bounds,caps)
