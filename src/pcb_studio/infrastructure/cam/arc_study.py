"""Research only: fit bounded XY arc spans to existing CAM polylines.

No NC output, no manufacturing authorization, no geometry mutation.
Tolerance bounds the distance between the *continuous* original chords
and ideal circular arc, not just vertex radial error. This does not certify
tool sweeps, controller interpolation or rounded I/J coordinates.
"""
from dataclasses import dataclass
from math import atan2, hypot, isfinite, pi, ulp
from time import perf_counter

from pcb_studio.domain.pcb import validate_xy

MIN_EDGES=4
MAX_EDGES=256
MAX_RADIUS_MM=10_000.0
MAX_SWEEP=pi/2
MIN_SWEEP=0.02


@dataclass(frozen=True)
class Span:
    first: int
    last: int
    center: tuple[float,float] | None = None
    clockwise: bool | None = None


def _settings(tolerance):
    if not isfinite(tolerance) or not 0 < tolerance <= 0.01:
        raise ValueError("Research tolerance must be in (0, 0.01] mm")


def _center(a,b,c):
    # Circumcenter calculated in the local frame of the first point.
    x,y=b[0]-a[0],b[1]-a[1]
    u,v=c[0]-a[0],c[1]-a[1]
    cross=x*v-y*u
    scale=hypot(x,y)*hypot(u,v)
    if not scale or abs(cross)<=1e-10*scale:
        return None
    den=2*cross
    q=x*x+y*y
    r=u*u+v*v
    result=(a[0]+(v*q-y*r)/den,a[1]+(x*r-u*q)/den)
    return result if all(isfinite(z) for z in result) else None


def arc_bound(path,first,last,center,clockwise,tolerance):
    """Conservative continuous radial bound with monotonic angle coverage.

    Every chord has radial extrema at its endpoints or its closest point
    to the center. With a strictly monotone angular progression of at
    most 90 degrees, radial projection pairs the entire polyline and
    entire arc, bounding distance in both directions. Numerical guard
    reserves several ULPs. None means no certificate.
    """
    if type(clockwise) is not bool or not (0<=first<last<len(path)):
        return None
    if last-first<MIN_EDGES or last-first>MAX_EDGES:
        return None
    cx,cy=center
    if not all(isfinite(z) for z in center):
        return None
    x,y=path[first][0]-cx,path[first][1]-cy
    radius=hypot(x,y)
    if not 0<radius<=MAX_RADIUS_MM:
        return None
    guard=32*max(ulp(cx),ulp(cy),ulp(radius),ulp(path[first][0]),ulp(path[first][1]))
    if guard>=tolerance:
        return None
    sweep=0.0
    worst=0.0
    previous_radius=radius
    sign=-1 if clockwise else 1
    for i in range(first+1,last+1):
        u,v=path[i][0]-cx,path[i][1]-cy
        angle=sign*atan2(x*v-y*u,x*u+y*v)
        if not 0<angle<=MAX_SWEEP:
            return None
        sweep+=angle
        if sweep>MAX_SWEEP+1e-12:
            return None
        dx,dy=u-x,v-y
        d2=dx*dx+dy*dy
        if not d2:
            return None
        t=max(0.0,min(1.0,-(x*dx+y*dy)/d2))
        low=hypot(x+t*dx,y+t*dy)
        next_radius=hypot(u,v)
        high=max(previous_radius,next_radius)
        worst=max(worst,abs(low-radius),abs(high-radius))
        if worst+guard>tolerance:
            return None
        x,y=u,v
        previous_radius=next_radius
    # Endpoints must belong to the same ideal circle, not just be near it.
    if abs(previous_radius-radius)>guard or sweep<MIN_SWEEP:
        return None
    return worst+guard


def _candidate_geometry(path,first,last):
    center=_center(path[first],path[(first+last)//2],path[last])
    if center is None:
        return None
    a,b=path[first],path[first+1]
    cross=(a[0]-center[0])*(b[1]-center[1])-(a[1]-center[1])*(b[0]-center[0])
    cw=cross<0
    return Span(first,last,center,cw)


def _candidate(path,first,last,tolerance,workspace=None):
    span=_candidate_geometry(path,first,last)
    if span is None:
        return None
    decision=(workspace.fits(path,first,last,span.center,span.clockwise,tolerance)
              if workspace is not None else None)
    if decision is None:
        decision=arc_bound(path,first,last,span.center,span.clockwise,tolerance) is not None
    return span if decision else None


def _best_span(path,first,limit,tolerance,workspace=None):
    best=None
    size=MIN_EDGES
    while size<=limit:
        candidate=_candidate(path,first,first+size,tolerance,workspace)
        if candidate is None:
            break
        best=candidate
        if size==limit:
            break
        size=min(size*2,limit)
    return best


def fit_spans(path,tolerance=0.001,*,vectorized=True):
    """Greedy, deterministic, bounded-window proposal. Preserve endpoints.

    Unfittable edges remain individual lines; no path joining, smoothing
    across separate paths, or deletion of duplicate source vertices.
    """
    _settings(tolerance)
    if len(path)<2:
        raise ValueError("Expected at least two path vertices")
    for p in path:
        validate_xy(p)
    workspace=None
    if vectorized:
        try:
            from pcb_studio.infrastructure.cam.arc_vector import proposal_workspace
        except ImportError:
            pass
        else:
            workspace=proposal_workspace(path)
    i=0
    end=len(path)-1
    while i<end:
        limit=min(end-i,MAX_EDGES)
        best=_best_span(path,i,limit,tolerance,workspace)
        if (workspace is not None and best is not None and best.last-i>=64 and
                arc_bound(path,i,best.last,best.center,best.clockwise,tolerance) is None):
            # A proposal can never bypass the scalar certificate.
            best=_best_span(path,i,limit,tolerance)
        if best is None:
            best=Span(i,i+1)
        yield best
        i=best.last


def verify_spans(path,spans,tolerance=0.001):
    """Check exact source coverage and re-certify proposed arcs.

    The verifier does not call the fitting routine. Returns aggregate
    counts and the largest certified continuous geometric deviation.
    """
    _settings(tolerance)
    if len(path)<2:
        raise ValueError("Expected at least two path vertices")
    cursor=lines=arcs=0
    max_error=0.0
    for span in spans:
        if span.first!=cursor or not cursor<span.last<len(path):
            raise ValueError("Noncontiguous arc study spans")
        if span.center is None:
            if span.last!=cursor+1 or span.clockwise is not None:
                raise ValueError("Invalid line span")
            lines+=1
        else:
            bound=arc_bound(path,cursor,span.last,span.center,span.clockwise,tolerance)
            if bound is None:
                raise ValueError("Arc failed continuous deviation certificate")
            max_error=max(max_error,bound)
            arcs+=1
        cursor=span.last
    if cursor!=len(path)-1:
        raise ValueError("Incomplete source coverage")
    return dict(source_edges=cursor,lines=lines,arcs=arcs,
                proposed_commands=lines+arcs,max_error_mm=max_error)


def study_isolation(job,tolerance=0.001,progress=None):
    """Metrics only. Do not modify CAM or enable arc NC export."""
    _settings(tolerance)
    start=perf_counter()
    rows={}
    paths=sum(len(s.rings) for s in job.isolation.stages)
    done=0
    for stage_index,stage in enumerate(job.isolation.stages):
        for ring in stage.rings:
            path=ring.coordinates
            result=verify_spans(path,fit_spans(path,tolerance),tolerance)
            key=(stage_index,ring.pass_index)
            row=rows.setdefault(key,dict(stage=stage_index,pass_number=ring.pass_index+1,
                paths=0,open_paths=0,source_edges=0,lines=0,arcs=0,proposed_commands=0,max_error_mm=0.0))
            row["paths"]+=1
            row["open_paths"]+=int(path[0]!=path[-1])
            for k in ("source_edges","lines","arcs","proposed_commands"):
                row[k]+=result[k]
            row["max_error_mm"]=max(row["max_error_mm"],result["max_error_mm"])
            done+=1
            if progress and (done%50==0 or done==paths):
                progress(f"Arc study: {done}/{paths} isolation paths analyzed")
    per_pass=list(rows.values())
    result={k:sum(row[k] for row in per_pass) for k in
            ("paths","open_paths","source_edges","lines","arcs","proposed_commands")}
    original=result["source_edges"]
    result.update(tolerance_mm=tolerance,seconds=perf_counter()-start,
                  reduction_fraction=1-result["proposed_commands"]/original if original else 0.0,
                  max_error_mm=max((row["max_error_mm"] for row in per_pass),default=0.0),
                  per_pass=per_pass,geometry_only=True,manufacturing_ready=False,
                  nc_exported=False,tool_sweep_validated=False,quantized_arcs_validated=False)
    return result
