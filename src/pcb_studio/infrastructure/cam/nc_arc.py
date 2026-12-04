"""Experimental arc serialization and strict source-span readback.

Only XY isolation arcs in an offline preview. G17 and incremental I/J
are explicit. The rounded mathematical model is not controller validation.
"""
import re
from pcb_studio.infrastructure.cam.arc_study import fit_spans, _candidate_geometry, MIN_EDGES, MAX_EDGES, _settings
from pcb_studio.infrastructure.cam.arc_validation import (quantized_bound,SweepCheck,
    _rounded,geometry_from_copper,geometry_from_outline)
from pcb_studio.infrastructure.cam.gcode_readback import NUM, _values
from pcb_studio.infrastructure.cam.nc_linear import linear_spans

ARC_WORD=re.compile(r"G([23]) X"+NUM+r" Y"+NUM+r" I"+NUM+r" J"+NUM+r" F"+NUM)
ARC_MODES=("G17","G91.1")


def arc_context(job,project,tolerance):
    _settings(tolerance)
    layers=[p for p in project.copper if p.side==job.copper_side]
    if project.name!=job.project_name or len(layers)!=1 or project.outline is None:
        raise ValueError("Project/job geometry mismatch")
    return SweepCheck(geometry_from_copper(layers[0]),geometry_from_outline(project.outline)),tolerance


def _check(path,span,frame,radius,context):
    sweep,tolerance=context
    check=quantized_bound(path,span,frame,tolerance)
    if check.reason=="accepted" and sweep.reason(path,span,radius,check.error_mm)=="accepted":
        return check
    return None


def _words(path,span,frame,check):
    a=frame.to_work(path[span.first])
    b=frame.to_work(path[span.last])
    c=frame.to_work(span.center)
    return (2 if check.clockwise else 3,*map(_rounded,b),
            _rounded(c[0]-a[0]),_rounded(c[1]-a[1]))


def encode_path(path,frame,radius,context,feed,*,vectorized=True):
    """Yield text and number of covered nonduplicate source edges."""
    def lines(first,last):
        for a,b in linear_spans(path,first,last,frame):
            x,y=frame.to_work(path[b])
            yield f"G1 X{x:.6f} Y{y:.6f} F{feed}",b-a

    first=0
    for span in fit_spans(path,context[1],vectorized=vectorized):
        check=_check(path,span,frame,radius,context) if span.center is not None else None
        if check is not None:
            yield from lines(first,span.first)
            g,x,y,i,j=_words(path,span,frame,check)
            yield f"G{g} X{x:.6f} Y{y:.6f} I{i:.6f} J{j:.6f} F{feed}",span.last-span.first
            first=span.last
    yield from lines(first,len(path)-1)


def read_arc(raw,path,first,frame,radius,context,feed,*,workspace=None):
    """Parse disk words, independently locate the covered source span.

    Never trusts writer span metadata or its accepted command count. Each
    candidate must independently reproduce the parsed center, direction,
    endpoint and feed and pass rounded geometry and tool envelope checks.
    """
    match=ARC_WORD.fullmatch(raw)
    if match is None:
        raise ValueError("Invalid arc word")
    g=int(match[1])
    x,y,i,j,f=_values(re.fullmatch(NUM+r" "+NUM+r" "+NUM+r" "+NUM+r" "+NUM,
                                  " ".join(match.groups()[1:])))
    if f!=_rounded(feed) or f<=0:
        raise ValueError("Arc feed mismatch")
    found=[]
    low,high=first+MIN_EDGES,min(len(path)-1,first+MAX_EDGES)
    indices=(workspace.endpoints(low,high,x,y) if workspace is not None else range(low,high+1))
    for last in indices:
        px,py=frame.to_work(path[last])
        # Cheap conservative prefilter. A six-decimal match must be
        # within one grid quantum. Exact rounded equality remains required.
        if abs(px-x)>0.000001 or abs(py-y)>0.000001:
            continue
        if (_rounded(px),_rounded(py))!=(x,y):
            continue
        # Only reconstruct the candidate center here. _check performs the
        # full scalar arc_bound inside quantized_bound; doing it twice
        # does not improve the independent disk verification.
        span=_candidate_geometry(path,first,last)
        if span is None:
            continue
        check=_check(path,span,frame,radius,context)
        if check is not None and _words(path,span,frame,check)==(g,x,y,i,j):
            found.append((last,check))
    if len(found)!=1:
        raise ValueError("Arc does not uniquely match a certified source span")
    return found[0]
