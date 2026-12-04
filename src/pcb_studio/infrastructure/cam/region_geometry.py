"""Decode straight Gerber region cut-ins without snapping or general repair."""
from collections import Counter
from math import isclose,isfinite
from shapely.geometry import Polygon
from pcb_studio.ports.pcb_import import PCBImportError


def region_polygon(outline):
    # Gerber may represent a hole as a closed contour reached by a
    # zero-width, exactly retraced cut-in. A raw OGC ring is then invalid.
    pts=tuple((float(x),float(y)) for x,y in outline)
    raw=Polygon(pts)
    if raw.is_valid and not raw.is_empty and raw.area>0:
        return raw
    def reject(reason):
        raise PCBImportError("Invalid Gerber region: "+reason)
    if len(pts)<4 or not all(isfinite(v) for p in pts for v in p):
        reject("nonfinite or incomplete contour")
    if pts[0]!=pts[-1]:
        pts=pts+(pts[0],)
    counts=Counter((a,b) for a,b in zip(pts,pts[1:]) if a!=b)
    if any(n!=1 for n in counts.values()):
        reject("repeated directed edge")
    bridges={(a,b) for a,b in counts if (b,a) in counts}
    if not bridges:
        reject("not an exactly retraced cut-in")
    # Remove only exact opposite directed pairs, which contribute zero
    # signed area. Remaining edges must form disjoint directed rings.
    succ={}
    incoming=set()
    for a,b in counts:
        if (a,b) in bridges:
            continue
        if a in succ or b in incoming:
            reject("ambiguous ring connectivity")
        succ[a]=b
        incoming.add(b)
    if not succ or set(succ)!=incoming:
        reject("open residual contour")
    loops=[]
    unused=set(succ)
    # Deterministic order: follow the original vertex order.
    for start in pts:
        if start not in unused:
            continue
        ring=[start]
        v=start
        while v in unused:
            unused.remove(v)
            v=succ[v]
            ring.append(v)
        if v!=start or len(ring)<4:
            reject("unclosed or degenerate residual ring")
        poly=Polygon(ring)
        if not poly.is_valid or poly.area<=0:
            reject("self-intersecting residual ring")
        loops.append((ring,poly))
    # A single region with cut-ins must have one enclosing ring and
    # strictly interior, non-touching holes. Reject islands and crossings.
    outer,shape=max(loops,key=lambda item:item[1].area)
    holes=[]
    for ring,p in loops:
        if ring is outer:
            continue
        if not shape.contains(p) or not shape.boundary.disjoint(p.boundary):
            reject("cut-in ring is not strictly inside exterior")
        if p.exterior.is_ccw==shape.exterior.is_ccw:
            reject("cut-in hole has inconsistent winding")
        holes.append(ring)
    result=Polygon(outer,holes)
    if not holes or not result.is_valid or result.area<=0:
        reject("invalid exterior or overlapping holes")
    if not isclose(result.area,raw.area,rel_tol=1e-10,abs_tol=1e-9):
        reject("cut-in area mismatch")
    return result
