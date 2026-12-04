"""Portable raw surface measurements. Loaded maps are offline data, not machine authorization."""
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from pcb_studio.domain.autolevel import Grid,HeightMap,ScanPlan,number

FORMAT="pictronics-height-map"
MAX_BYTES=1024*1024

@dataclass(frozen=True)
class SavedMap:
    plan: ScanPlan
    g54: tuple
    heights: tuple
    completed_at: str
    synthetic: bool=False

    def __post_init__(self):
        if type(self.synthetic) is not bool:
            raise ValueError("Invalid map provenance")
        if not isinstance(self.plan,ScanPlan):
            raise ValueError("Scan plan required")
        if len(self.g54)!=3 or any(abs(number(v))>10000 for v in self.g54):
            raise ValueError("Invalid G54")
        if len(self.heights)!=self.plan.grid.count:
            raise ValueError("Complete map required")
        for z in self.heights:
            if not self.plan.z_min<=number(z)<=self.plan.z_safe:
                raise ValueError("Height outside recorded probe window")
        dt=datetime.fromisoformat(self.completed_at)
        if dt.utcoffset() is None:
            raise ValueError("Timestamp must include timezone")

    def height_map(self):
        h=HeightMap(self.plan.grid)
        for i,z in enumerate(self.heights):
            r,c=divmod(i,len(h.grid.x))
            h.set_sample(r,c,z)
        return h

    def to_dict(self):
        p=self.plan
        return {"format":FORMAT,"version":1,"units":"mm","method":"synthetic demo" if self.synthetic else "direct PCB contact",
                "completed_at":self.completed_at,"g54":list(self.g54),
                "x":list(p.grid.x),"y":list(p.grid.y),"heights":list(self.heights),
                "plan":{k:getattr(p,k) for k in ("z_min","z_safe","probe_feed","xy_feed",
                    "retract_feed","start_corner","point_timeout_s","scan_timeout_s")}}

def from_record(record):
    h=record.outcome.height_map()
    if h.grid!=record.plan.grid:
        raise ValueError("Mismatched recorded grid")
    return SavedMap(record.plan,record.outcome.g54,
        tuple(h.samples[r,c] for r in range(len(h.grid.y)) for c in range(len(h.grid.x))),
        record.completed_at)

def load_map(path):
    with Path(path).open("rb") as f:
        raw=f.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:
        raise ValueError("Height map file too large")
    def unique(pairs):
        result={}
        for k,v in pairs:
            if k in result:
                raise ValueError("Duplicate JSON key")
            result[k]=v
        return result
    try:
        obj=json.loads(raw,object_pairs_hook=unique)
        if type(obj) is not dict or obj["format"]!=FORMAT or type(obj["version"]) is not int or obj["version"]!=1 or obj["units"]!="mm" or obj["method"] not in ("direct PCB contact","synthetic demo"):
            raise ValueError("Unsupported height map format")
        if set(obj)!={"format","version","units","method","completed_at","g54","x","y","heights","plan"}:
            raise ValueError("Unexpected height map fields")
        for k in ("x","y","heights","g54"):
            if type(obj[k]) is not list:
                raise ValueError("Expected numeric arrays")
        grid=Grid(tuple(obj["x"]),tuple(obj["y"]))
        p=obj["plan"]
        if type(p) is not dict or set(p)!={"z_min","z_safe","probe_feed","xy_feed","retract_feed","start_corner","point_timeout_s","scan_timeout_s"}:
            raise ValueError("Invalid plan fields")
        return SavedMap(ScanPlan(grid,**p),tuple(obj["g54"]),tuple(obj["heights"]),obj["completed_at"],synthetic=obj["method"]=="synthetic demo")
    except (KeyError,TypeError,OverflowError,RecursionError) as exc:
        raise ValueError("Invalid height map file") from exc

def save_map(path,snapshot):
    if not isinstance(snapshot,SavedMap):
        raise ValueError("SavedMap required")
    path=Path(path)
    raw=json.dumps(snapshot.to_dict(),allow_nan=False,indent=2).encode("utf-8")
    if len(raw)>MAX_BYTES:
        raise ValueError("Height map file too large")
    tmp=None
    try:
        with NamedTemporaryFile(dir=path.parent,prefix=".height-map-",delete=False) as f:
            tmp=Path(f.name)
            f.write(raw)
        os.replace(tmp,path)
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink()
