"""Bounded XY-only dry-run plan; JSON contains coordinates, never G-code."""
from dataclasses import dataclass,replace,asdict
from math import ceil,hypot
from hashlib import sha256
import json
from pathlib import Path
from pcb_studio.domain.machine_profile import finite,parse_grbl_settings
from pcb_studio.infrastructure.cnc.dry_run_preflight import PreflightRequest,make_request,require

FORMAT="pictronics-xy-dry-run"
MAX_BYTES=512*1024
MAX_POINTS=2000
MAX_SEGMENT=20.
MAX_DISTANCE=2000.
MIN_CLEARANCE=1.
MAX_FEED=300.

@dataclass(frozen=True)
class DryRunPlan:
    request: PreflightRequest
    points: tuple

    def __post_init__(self):
        r=self.request
        require(isinstance(r,PreflightRequest),"Preflight request required")
        require(r.start[2]>=max(0.,r.surface_max)+MIN_CLEARANCE-1e-9,
                "At least 1 mm modeled clearance required")
        require(type(self.points) is tuple and 1<=len(self.points)<=MAX_POINTS,"Dry-run point budget")
        pos=r.start[:2]
        lo=list(pos)
        hi=list(pos)
        distance=0.
        for xy in self.points:
            require(type(xy) is tuple and len(xy)==2 and all(finite(v) and v==round(v,6) for v in xy),
                    "Expected finite six-decimal XY coordinates")
            length=hypot(xy[0]-pos[0],xy[1]-pos[1])
            require(0<length<=MAX_SEGMENT+2e-6,"Invalid XY segment length")
            distance+=length
            for i,v in enumerate(xy):
                lo[i]=min(lo[i],v)
                hi[i]=max(hi[i],v)
            pos=xy
        require(distance<=MAX_DISTANCE,"Dry-run distance budget")
        require((*lo,r.start[2],*hi,r.start[2])==r.bounds,"Dry-run bounds mismatch")

    @property
    def feed(self):
        return min(MAX_FEED,*parse_grbl_settings(self.request.settings).max_rates_mm_min[:2])

    @property
    def distance(self):
        pts=(self.request.start[:2],*self.points)
        return sum(hypot(b[0]-a[0],b[1]-a[1]) for a,b in zip(pts,pts[1:]))

def build_plan(review,snapshot,simulation,envelope):
    require(len(simulation.moves)<=MAX_POINTS*4,"Use a smaller CAM stage for the first dry run")
    request=make_request(review,snapshot,simulation,envelope)
    z=ceil(max(request.start[2],max(0.,request.surface_max)+MIN_CLEARANCE)*1000)/1000
    start=(*request.start[:2],z)
    pos=start[:2]
    points=[]
    for m in simulation.moves:
        target=tuple(round(v,6) for v in m.end[:2])
        if target==pos:
            continue
        n=ceil(hypot(target[0]-pos[0],target[1]-pos[1])/MAX_SEGMENT)
        require(len(points)+n<=MAX_POINTS,"Use a smaller CAM stage for the first dry run")
        for k in range(1,n+1):
            p=target if k==n else tuple(round(a+(b-a)*k/n,6) for a,b in zip(pos,target))
            if p!=(points[-1] if points else start[:2]):
                points.append(p)
        pos=target
    lo=tuple(min(v[i] for v in (start[:2],*points)) for i in range(2))
    hi=tuple(max(v[i] for v in (start[:2],*points)) for i in range(2))
    r=replace(request,start=start,bounds=(*lo,z,*hi,z))
    return DryRunPlan(r,tuple(points))

def _payload(plan):
    return {"format":FORMAT,"version":1,"request":asdict(plan.request),"points":plan.points}

def _digest(payload):
    return sha256(json.dumps(payload,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")).hexdigest()

def save_plan(path,plan):
    require(isinstance(plan,DryRunPlan),"Dry-run plan required")
    payload=_payload(plan)
    data=json.dumps({**payload,"sha256":_digest(payload)},allow_nan=False,indent=2)+"\n"
    require(len(data.encode("utf-8"))<=MAX_BYTES,"Dry-run file too large")
    with Path(path).open("x",encoding="utf-8",newline="\n") as f:
        f.write(data)

def load_plan(path):
    with Path(path).open("rb") as f:
        raw=f.read(MAX_BYTES+1)
    require(len(raw)<=MAX_BYTES,"Dry-run file too large")
    def unique(pairs):
        result={}
        for k,v in pairs:
            require(k not in result,"Duplicate dry-run field")
            result[k]=v
        return result
    try:
        data=json.loads(raw,object_pairs_hook=unique)
        require(type(data) is dict and set(data)=={"format","version","request","points","sha256"}
                and data["format"]==FORMAT and type(data["version"]) is int and data["version"]==1,
                "Unsupported dry-run file")
        digest=data.pop("sha256")
        require(digest==_digest(data),"Dry-run checksum mismatch")
        r=data["request"]
        require(type(r) is dict,"Invalid request")
        for k in ("lower","g54","start","bounds"):
            require(type(r[k]) is list,"Expected coordinate array")
            r[k]=tuple(r[k])
        require(type(data["points"]) is list and all(type(p) is list for p in data["points"]),
                "Invalid point array")
        return DryRunPlan(PreflightRequest(**r),tuple(tuple(p) for p in data["points"]))
    except (KeyError,TypeError,OverflowError,RecursionError) as exc:
        raise ValueError("Malformed dry-run file") from exc
