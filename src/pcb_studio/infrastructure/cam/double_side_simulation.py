"""Strict offline readback and bounded animation data for exported double-face NC."""
from dataclasses import dataclass, asdict
from math import dist, isfinite
from pathlib import Path
import json

from pcb_studio.domain.depth import DepthSetup
from pcb_studio.domain.tools import ProcessSettings
from pcb_studio.infrastructure.cam.double_side_nc import face_jobs, _digest
from pcb_studio.infrastructure.cam.nc_stream import verify_stream_stage, MAX_LINE
from pcb_studio.infrastructure.cam.gcode_readback import GRAMMAR, _values, EPS
from pcb_studio.infrastructure.cam.nc_stage_preview import HEADER, FOOTER
from pcb_studio.infrastructure.cam.motion_preview import stage_paths, estimate_motion_budget
from pcb_studio.infrastructure.cam.nc_stream import MAX_STREAM_EVENTS

MAX_ANIMATION_MOVES=150000
MAX_MANIFEST_BYTES=8*1024*1024


@dataclass(frozen=True)
class SimMove:
    kind: str
    end: tuple[float,float,float]
    feed_mm_min: float | None = None


@dataclass(frozen=True)
class SimStage:
    phase: str
    operation: str
    file: str
    initial: tuple[float,float,float]
    moves: tuple[SimMove,...] | None
    count: int
    cutting_seconds: float
    rapid_xy_mm: float
    rapid_z_mm: float
    bounds: tuple[float,float,float,float,float,float]

    def nominal_seconds(self,rapid_xy,rapid_z):
        if not all(isfinite(v) and v>0 for v in (rapid_xy,rapid_z)):
            raise ValueError("Positive nominal rapid rates required")
        return self.cutting_seconds+60*(self.rapid_xy_mm/rapid_xy+self.rapid_z_mm/rapid_z)


@dataclass(frozen=True)
class DoubleSimulation:
    stages: tuple[SimStage,...]
    phases: tuple[str,...]

    def nominal_seconds(self,rapid_xy,rapid_z):
        return sum(s.nominal_seconds(rapid_xy,rapid_z) for s in self.stages)


def require(ok,message):
    if not ok:
        raise ValueError(message)


def _scan(stream,phase,operation,name,keep,stock_bounds):
    def line():
        raw=stream.readline(MAX_LINE+1)
        require(raw and len(raw)<=MAX_LINE and raw.endswith("\n"),"Invalid NC line")
        return raw.rstrip("\r\n")
    for expected in (HEADER,"G21","G90","G94"):
        require(line()==expected,"Invalid NC envelope")
    z=GRAMMAR[3][1].fullmatch(line())
    xy=GRAMMAR[0][1].fullmatch(line())
    require(z is not None and xy is not None,"Missing initial position")
    safe,=_values(z)
    initial=(*_values(xy),safe)
    pos=initial
    low=list(pos)
    high=list(pos)
    moves=[] if keep else None
    feed_seconds=rapid_xy=rapid_z=0.
    count=0
    while True:
        raw=line()
        if raw==FOOTER:
            break
        for kind,pattern in GRAMMAR:
            m=pattern.fullmatch(raw)
            if m is None:
                continue
            values=_values(m)
            feed=None
            if kind=="rapid_xy":
                require(pos[2]==safe,"Rapid below safe Z")
                end=(*values,safe)
                rapid_xy+=dist(pos,end)
            elif kind=="retract":
                require(pos[2]<0 and values[0]==safe,"Invalid retract")
                end=(*pos[:2],safe)
                rapid_z+=dist(pos,end)
            elif kind=="plunge":
                z,feed=values
                require(pos[2]==safe and z<0 and feed>0,"Invalid plunge")
                end=(*pos[:2],z)
                feed_seconds+=60*dist(pos,end)/feed
            else:
                x,y,feed=values
                require(pos[2]<0 and feed>0,"Invalid cutting move")
                end=(x,y,pos[2])
                feed_seconds+=60*dist(pos,end)/feed
            for i,v in enumerate(end):
                low[i]=min(low[i],v)
                high[i]=max(high[i],v)
            if moves is not None:
                if len(moves)>=MAX_ANIMATION_MOVES:
                    moves=None
                else:
                    moves.append(SimMove(kind,end,feed))
            count+=1
            require(count<=MAX_STREAM_EVENTS,"Simulation movement limit exceeded")
            pos=end
            break
        else:
            raise ValueError("Unsupported NC command")
    require(pos[2]==safe and stream.read(1)=="","Invalid final position or envelope")
    a,b,c,d=stock_bounds
    require(a-EPS<=low[0] and b-EPS<=low[1] and high[0]<=c+EPS and high[1]<=d+EPS,
            "NC centerline outside nominal stock XY")
    return SimStage(phase,operation,name,initial,None if moves is None else tuple(moves),
                    count,feed_seconds,rapid_xy,rapid_z,tuple(low+high))


def load_double_simulation(directory,job,*,progress=None):
    """Revalidate actual disk files against the active plan before simulating.

    Initial machine approach, acceleration, spindle, fixture changes and manual
    time are not modeled. Bounds are nominal centerline XY, not machine travel.
    """
    root=Path(directory).resolve()
    manifest_path=root/"manifest.json"
    require(manifest_path.stat().st_size<=MAX_MANIFEST_BYTES,"Manifest too large")
    manifest=json.loads(manifest_path.read_text(encoding="utf-8"))
    top,bottom=face_jobs(job)
    require(manifest.get("format")=="offline-double-sided-nc-preview"
            and type(manifest.get("schema_version")) is int and manifest["schema_version"]==1
            and manifest.get("manufacturing_ready") is False
            and manifest.get("controller_validated") is False
            and manifest.get("spindle_commands") is False
            and manifest.get("project")==job.project_name
            and manifest.get("registration")==json.loads(json.dumps(asdict(job.registration))),
            "Manifest does not match the active double-sided plan")
    setups=(DepthSetup(**manifest["top_setup"]),DepthSetup(**manifest["bottom_setup"]))
    require(setups[0].thickness_mm==setups[1].thickness_mm,"Inconsistent stock thickness")
    expected=[]
    for face,frame,setup in zip((top,bottom),(job.registration.top,job.registration.bottom),setups):
        for stage in face.stages:
            phase=("top_isolation" if face.copper_side=="top" else
                   "bottom_isolation" if stage.operation=="isolation" else
                   "drilling" if stage.operation in ("drill","mill_slot") else "cutout")
            expected.append((face,frame,setup,stage,phase))
    rows=manifest["stages"]
    require(isinstance(rows,list) and len(rows)==len(expected),"Stage count mismatch")
    names=set()
    prepared=[]
    budget=0
    for row,(face,frame,setup,stage,phase) in zip(rows,expected):
        name=row["file"]
        require(isinstance(name,str),"Invalid NC filename")
        parts=name.split("/")
        folder="02-top" if face.copper_side=="top" else "04-bottom"
        require(len(parts)==2 and parts[0]==folder and parts[1].endswith(".preview.nc")
                and "\\" not in name and ":" not in name and parts[1] not in (".","..")
                and name not in names,"Invalid or duplicate NC filename")
        path=root/name
        require(path.resolve().parent==root/folder and not path.is_symlink() and path.is_file(),
                "NC file outside export folder")
        names.add(name)
        require((row["phase"],row["face"],row["operation"],row["diameter_mm"])==
                (phase,face.copper_side,stage.operation,stage.diameter_mm),"NC stage identity mismatch")
        p=ProcessSettings(**row["settings"])
        from pcb_studio.domain.depth import validate_depth
        validate_depth(stage.operation,p.depth_mm,setup)
        require((p.feed_xy_mm_min is None)==(stage.operation=="drill"),"Invalid stage feed")
        from dataclasses import replace
        budget+=sum(estimate_motion_budget(replace(face,stages=(stage,)),(p,)))
        require(budget<=MAX_STREAM_EVENTS,"Simulation movement budget exceeded")
        prepared.append((row,face,frame,setup,stage,phase,path,p))
    expected_phases=[dict(name=p.name,face=p.face,work_frame=asdict(p.frame),
                          files=[r["file"] for r in rows if r["phase"]==p.name],
                          checkpoint={"registration":"01-registration.txt",
                                      "manual_flip":"03-manual-flip.txt"}.get(p.name)) for p in job.phases]
    require(manifest["phases"]==json.loads(json.dumps(expected_phases)),"Manifest phase sequence mismatch")
    result=[]
    remaining=MAX_ANIMATION_MOVES
    previous=None
    last_face=None
    xs,ys=zip(*job.stock.exterior)
    source_bounds=(min(xs),min(ys),max(xs),max(ys))
    for i,(row,face,frame,setup,stage,phase,path,p) in enumerate(prepared,1):
        if progress:
            progress(f"Verifying NC stage {i}/{len(prepared)}")
        require(_digest(path)==row["sha256"],"NC checksum mismatch")
        if last_face!=face.copper_side:
            previous=frame.origin
            last_face=face.copper_side
        with path.open("r",encoding="ascii",newline="") as stream:
            check,_=verify_stream_stage(stream,face,stage,p,setup,frame,previous)
            require(check["movements"]==row["movements"],"NC movement count mismatch")
            stream.seek(0)
            item=_scan(stream,phase,stage.operation,row["file"],check["movements"]<=remaining,
                       frame.bounds(source_bounds))
        require(item.count==check["movements"] and _digest(path)==row["sha256"],
                "NC changed during simulation readback")
        if item.moves is not None:
            remaining-=len(item.moves)
        result.append(item)
        previous=stage_paths(stage,face)[-1][-1]
    return DoubleSimulation(tuple(result),tuple(p.name for p in job.phases))
