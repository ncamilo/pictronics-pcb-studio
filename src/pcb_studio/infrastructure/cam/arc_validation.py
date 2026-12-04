"""Research-only certification of quantized XY arc candidates and tool envelope.

The modeled arc is the circle from rounded start and incremental I/J,
ending at the angle of rounded XY, followed by a tiny endpoint correction
if the rounded radii differ. This is NOT a controller execution model.
No NC is emitted. Rejected candidates retain all original linear edges.
"""
from dataclasses import dataclass
from math import atan2, hypot, isfinite, pi, ulp
from time import perf_counter

from shapely.geometry import LineString, box
from shapely.prepared import prep
from shapely.strtree import STRtree
from pcb_studio.domain.work_frame import WorkFrame
from pcb_studio.infrastructure.cam.arc_study import arc_bound, fit_spans, _settings
from pcb_studio.infrastructure.cam.geometry_comparison import geometry_from_copper, geometry_from_outline
from pcb_studio.infrastructure.cam.isolation_preview import _polygonal

MAX_RADIUS_MISMATCH_MM=0.000002
MAX_WORD_MM=1_000_000


@dataclass(frozen=True)
class ArcCheck:
    reason: str
    error_mm: float | None = None
    radius_mismatch_mm: float | None = None
    clockwise: bool | None = None


def _rounded(x):
    if not isfinite(x) or abs(x)>MAX_WORD_MM:
        raise ValueError("Outside preview numeric range")
    return float(f"{x:.6f}")


def _angle(a,b):
    return atan2(a[0]*b[1]-a[1]*b[0],a[0]*b[0]+a[1]*b[1])


def _sub(a,b):
    return a[0]-b[0],a[1]-b[1]


def quantized_bound(path,span,frame,tolerance=0.001):
    """Bound ideal candidate + rounded start/end/center perturbations.

    Match the arc angles by linear interpolation of their unwrapped endpoint
    angles. Triangle inequality bounds center, radius and angular shifts.
    The end snap is included explicitly; controller behavior remains unknown.
    """
    _settings(tolerance)
    if span.center is None or not isinstance(frame,WorkFrame):
        return ArcCheck("invalid_candidate")
    base=arc_bound(path,span.first,span.last,span.center,span.clockwise,tolerance)
    if base is None:
        return ArcCheck("invalid_candidate")
    a=frame.to_work(path[span.first])
    b=frame.to_work(path[span.last])
    c=frame.to_work(span.center)
    try:
        qa=tuple(map(_rounded,a))
        qb=tuple(map(_rounded,b))
        ij=tuple(map(_rounded,_sub(c,a)))
    except ValueError:
        return ArcCheck("numeric_range")
    qc=(qa[0]+ij[0],qa[1]+ij[1])
    v0,v1=_sub(a,c),_sub(b,c)
    q0,q1=_sub(qa,qc),_sub(qb,qc)
    r=hypot(*v0)
    qr=hypot(*q0)
    end_r=hypot(*q1)
    mismatch=abs(qr-end_r)
    cw=span.clockwise != (frame.mirror!="none")
    if not qr or not end_r or mismatch>MAX_RADIUS_MISMATCH_MM:
        return ArcCheck("radius_mismatch",radius_mismatch_mm=mismatch,clockwise=cw)
    sign=-1 if cw else 1
    ideal=sign*_angle(v0,v1)
    actual=sign*_angle(q0,q1)
    d0,d1=_angle(v0,q0),_angle(v1,q1)
    if not (0<ideal<=pi/2+1e-12 and 0<actual<=pi/2+1e-4):
        return ArcCheck("rounded_direction",radius_mismatch_mm=mismatch,clockwise=cw)
    if abs(actual-ideal-sign*(d1-d0))>1e-9:
        return ArcCheck("rounded_direction",radius_mismatch_mm=mismatch,clockwise=cw)
    guard=64*max(ulp(x) for x in (*a,*b,*c,*qa,*qb,*qc,r,qr))
    bound=(base+hypot(*_sub(c,qc))+abs(qr-r)+
           r*max(abs(d0),abs(d1))+mismatch+guard)
    if bound>tolerance:
        return ArcCheck("rounded_tolerance",bound,mismatch,cw)
    return ArcCheck("accepted",bound,mismatch,cw)


BOUNDARY_CHUNK_EDGES=64
INDEX_MIN_VERTICES=256


class _BoundaryDistance:
    """Index complete ring segments, including holes and chunk seams.

    For large boundaries, use exact GEOS distance on nearby line chunks
    rather than a full scan of the polygon boundary for every arc.
    Small boundaries retain the original distance operation.
    """
    def __init__(self,polygon):
        self.boundary=polygon.boundary
        rings=(polygon.exterior,*polygon.interiors)
        self.tree=None
        if sum(len(r.coords) for r in rings)>=INDEX_MIN_VERTICES:
            chunks=[]
            for ring in rings:
                coords=list(ring.coords)
                for start in range(0,len(coords)-1,BOUNDARY_CHUNK_EDGES):
                    chunks.append(LineString(coords[start:start+BOUNDARY_CHUNK_EDGES+1]))
            self.tree=STRtree(chunks)

    def within(self,line,margin,envelope):
        if self.tree is None:
            return line.distance(self.boundary)<=margin
        # Expanded bounding box is only a candidate filter; use the same
        # GEOS distance comparison as the reference for every nearby chunk.
        return any(line.distance(self.tree.geometries[int(i)])<=margin
                   for i in self.tree.query(envelope))


class SweepCheck:
    """Spatially indexed sufficient clearance test, not a buffer approximation.

    If the original continuous polyline is farther than tool radius plus
    the certified centerline deviation from copper and board boundaries,
    the entire nominal rounded-arc disk envelope is inside permitted space.
    Cases lacking this sufficient proof fall back to G1.
    """
    def __init__(self,copper,board):
        self.copper=_polygonal(copper)
        self.boards=_polygonal(board)
        if not board.covers(copper):
            raise ValueError("Copper outside board material")
        self.copper_tree=STRtree(self.copper)
        self.board_tree=STRtree(self.boards)
        self.boundaries=[_BoundaryDistance(p) for p in self.boards]
        self.copper_boundaries=[_BoundaryDistance(p) for p in self.copper]
        self.prepared_copper=[prep(p) for p in self.copper]
        self.prepared_boards=[prep(p) for p in self.boards]
        self.metrics=None

    def reason(self,path,span,radius,error):
        if self.metrics is None:
            return self._reason(path,span,radius,error)
        start=perf_counter()
        try:
            return self._reason(path,span,radius,error)
        finally:
            self.metrics["clearance_calls"]+=1
            self.metrics["clearance_seconds"]+=perf_counter()-start

    def _reason(self,path,span,radius,error):
        if not isfinite(radius) or radius<=0 or not isfinite(error) or error<0:
            raise ValueError("Invalid sweep parameters")
        line=LineString(path[span.first:span.last+1])
        x0,y0,x1,y1=line.bounds
        guard=1e-9+64*max(ulp(v) for v in (x0,y0,x1,y1,radius,error))
        margin=radius+error+guard
        envelope=box(x0-margin,y0-margin,x1+margin,y1+margin)
        for i in self.copper_tree.query(envelope):
            i=int(i)
            boundary=self.copper_boundaries[i]
            if boundary.tree is None:
                if line.distance(self.copper[i])<=margin:
                    return "copper_clearance"
            elif (self.prepared_copper[i].intersects(line) or
                  boundary.within(line,margin,envelope)):
                return "copper_clearance"
        for i in self.board_tree.query(line):
            i=int(i)
            if self.prepared_boards[i].covers(line) and not self.boundaries[i].within(line,margin,envelope):
                return "accepted"
        return "board_clearance"


def validate_arc_candidates(job,project,frame=WorkFrame(),tolerance=0.001,progress=None):
    """Count candidates with both rounded geometry and nominal sweep proof."""
    _settings(tolerance)
    started=perf_counter()
    layers=[layer for layer in project.copper if layer.side==job.copper_side]
    if len(layers)!=1 or project.outline is None or project.name!=job.project_name:
        raise ValueError("Project/job geometry mismatch")
    if any(d.code in ("isolation_pass_rejected","isolation_tool_rejected","no_isolation_paths")
           for d in job.diagnostics):
        raise ValueError("Incomplete isolation cannot be certified")
    sweep=SweepCheck(geometry_from_copper(layers[0]),geometry_from_outline(project.outline))
    rows={}
    total=sum(len(s.rings) for s in job.isolation.stages)
    done=0
    for si,stage in enumerate(job.isolation.stages):
        for ring in stage.rings:
            path=ring.coordinates
            row=rows.setdefault((si,ring.pass_index),dict(stage=si,pass_number=ring.pass_index+1,
                paths=0,source_edges=0,candidates=0,accepted_arcs=0,fallback_arcs=0,
                linear_edges=0,proposed_commands=0,max_error_mm=0.0,
                max_radius_mismatch_mm=0.0,reasons={}))
            row["paths"]+=1
            row["source_edges"]+=len(path)-1
            for span in fit_spans(path,tolerance):
                edges=span.last-span.first
                if span.center is None:
                    row["linear_edges"]+=edges
                    continue
                row["candidates"]+=1
                check=quantized_bound(path,span,frame,tolerance)
                reason=check.reason
                if reason=="accepted":
                    reason=sweep.reason(path,span,stage.tool.diameter_mm/2,check.error_mm)
                if reason=="accepted":
                    row["accepted_arcs"]+=1
                    row["max_error_mm"]=max(row["max_error_mm"],check.error_mm)
                    row["max_radius_mismatch_mm"]=max(row["max_radius_mismatch_mm"],check.radius_mismatch_mm)
                else:
                    row["fallback_arcs"]+=1
                    row["linear_edges"]+=edges
                    row["reasons"][reason]=row["reasons"].get(reason,0)+1
            row["proposed_commands"]=row["linear_edges"]+row["accepted_arcs"]
            done+=1
            if progress and (done%50==0 or done==total):
                progress(f"Arc envelope study: {done}/{total} paths checked")
    per_pass=list(rows.values())
    sums=("paths","source_edges","candidates","accepted_arcs","fallback_arcs",
          "linear_edges","proposed_commands")
    result={key:sum(row[key] for row in per_pass) for key in sums}
    reasons={}
    for row in per_pass:
        for reason,n in row["reasons"].items():
            reasons[reason]=reasons.get(reason,0)+n
    result.update(tolerance_mm=tolerance,seconds=perf_counter()-started,
                  max_error_mm=max((r["max_error_mm"] for r in per_pass),default=0.0),
                  max_radius_mismatch_mm=max((r["max_radius_mismatch_mm"] for r in per_pass),default=0.0),
                  reduction_fraction=1-result["proposed_commands"]/result["source_edges"] if result["source_edges"] else 0.0,
                  reasons=reasons,per_pass=per_pass,work_frame_mirror=frame.mirror,
                  nominal_tool_envelope_checked=True,rounded_model_checked=True,
                  controller_validated=False,nc_exported=False,manufacturing_ready=False)
    return result
