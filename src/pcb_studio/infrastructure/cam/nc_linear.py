"""Exact collinear compaction on the serialized six-decimal XY grid.

A monotone sequence of nonzero collinear integer-grid edges has exactly
the same continuous locus as the replacement chord. This preserves the
rounded G1 reference, not an assertion about physical machine accuracy.
Bounded runs prevent unbounded lookahead. Reversals and collapsed edges
are never absorbed. No approximation tolerance is applied to lines.
"""
from pcb_studio.infrastructure.cam.gcode_preview import _number
from pcb_studio.infrastructure.cam.gcode_readback import GRAMMAR,_values

MAX_LINE_EDGES=256
LINE_WORD=dict(GRAMMAR)["cut_xy"]


def _grid(point):
    # Values are bounded to +/- 1e6 mm by _number. The scaled integers
    # are <= 1e12 and recover exactly from six-decimal serialization.
    return tuple(round(float(_number(v))*1_000_000) for v in point)


def _point(path,index,frame):
    return _grid(frame.to_work(path[index]))


def _delta(a,b):
    return b[0]-a[0],b[1]-a[1]


def _forward(a,b):
    return a[0]*b[1]==a[1]*b[0] and a[0]*b[0]+a[1]*b[1]>0


def linear_spans(path,first,last,frame):
    """Yield (source start, end) within an existing contiguous G1 run."""
    while first<last:
        if path[first]==path[first+1]:
            first+=1
            continue
        end=first+1
        a=_point(path,first,frame)
        p=_point(path,end,frame)
        direction=_delta(a,p)
        while end<min(last,first+MAX_LINE_EDGES) and direction!=(0,0):
            q=_point(path,end+1,frame)
            if not _forward(direction,_delta(p,q)):
                break
            end+=1
            p=q
        yield first,end
        first=end


def read_linear_end(raw,path,first,frame,feed):
    """Locate the disk endpoint and prove every skipped grid edge forward.

    Reconstruct from parsed endpoint rather than writer-selected spans.
    An exact next-point match consumes only that edge, including any
    source edge which collapses after rounding.
    """
    match=LINE_WORD.fullmatch(raw)
    if match is None:
        raise ValueError("Invalid linear word")
    x,y,f=_values(match)
    if f!=float(_number(feed)) or f<=0:
        raise ValueError("Linear feed mismatch")
    target=_grid((x,y))
    a=_point(path,first,frame)
    p=_point(path,first+1,frame)
    if p==target:
        return first+1
    direction=_delta(a,target)
    if not _forward(direction,_delta(a,p)):
        raise ValueError("Linear endpoint does not match a forward source span")
    for last in range(first+2,min(len(path)-1,first+MAX_LINE_EDGES)+1):
        q=_point(path,last,frame)
        if not _forward(direction,_delta(p,q)):
            break
        if q==target:
            return last
        p=q
    raise ValueError("Linear endpoint does not match a forward source span")
