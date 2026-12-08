"""Experimental direction-preserving isolation ordering; analysis only."""
from dataclasses import dataclass
from math import dist, isfinite, fsum
from functools import lru_cache
import numpy as np

# Bound quadratic work; larger passes retain their original order for now.
MAX_GROUP_PATHS=2048


@dataclass(frozen=True)
class ForwardOrder:
    indices: tuple[int,...]
    original_rapid_mm: float
    candidate_rapid_mm: float
    optimized_groups: int
    skipped_large_groups: int

    @property
    def manufacturing_ready(self):
        return False


def _xy(point):
    point=tuple(point)
    if len(point)!=2 or not all(isfinite(v) for v in point):
        raise ValueError("Expected finite XY")
    return point


def _travel(entries,exits,order,start,end=None):
    current=start
    lengths=[]
    for i in order:
        lengths.append(dist(current,entries[i]))
        current=exits[i]
    if end is not None:
        lengths.append(dist(current,end))
    value=fsum(lengths)
    if not isfinite(value):
        raise ValueError("Nonfinite rapid distance")
    return value


def _greedy(entries,exits,indices,start):
    positions=np.asarray([entries[i] for i in indices],dtype=np.float64)
    available=np.ones(len(indices),dtype=bool)
    current=start
    order=[]
    for _ in indices:
        with np.errstate(over="ignore",invalid="ignore"):
            distances=np.hypot(positions[:,0]-current[0],positions[:,1]-current[1])
        distances[~available]=np.inf
        j=int(np.argmin(distances))
        if not available[j] or not isfinite(float(distances[j])):
            return indices
        i=indices[j]
        order.append(i)
        available[j]=False
        current=exits[i]
    return tuple(order)


def _flatcam_closed(entries,indices,start):
    """Closed rings have identical endpoints, so FlatCAM cannot change the seam."""
    from pcb_studio.vendor.flatcam.path_order import order_points
    try:
        result=order_points([entries[i] for i in indices],start=start)
    except (ValueError,OverflowError,IndexError,ZeroDivisionError,FloatingPointError):
        return indices
    if sorted(result)!=list(range(len(indices))):
        return indices
    return tuple(indices[i] for i in result)


def _flatcam_projected(entries,exits,indices,start):
    """Use the vendor endpoint optimizer as a permutation proposal only.

    Its orientation bits are deliberately discarded. The caller evaluates
    the resulting sequence using the original directed entry/exit pairs.
    This avoids building Shapely lines or copying all interior vertices.
    """
    from pcb_studio.vendor.flatcam.path_order import walk_nearest,improve_order
    endpoints=np.asarray([p for i in indices for p in (entries[i],exits[i])],
                         dtype=np.float64)
    try:
        visits=walk_nearest(endpoints,start)
        if sorted(e//2 for e in visits)!=list(range(len(indices))) or any(
                e<0 or e>=2*len(indices) for e in visits):
            return indices
        visits=improve_order(endpoints,visits,start)
    except (ValueError,OverflowError,IndexError,ZeroDivisionError,FloatingPointError):
        return indices
    if sorted(e//2 for e in visits)!=list(range(len(indices))) or any(
            e<0 or e>=2*len(indices) for e in visits):
        return indices
    return tuple(indices[e//2] for e in visits)


def _relocate(entries,exits,order,start,end,*,sweeps=2):
    """Bounded single-path Or-opt without ever reversing an individual path.

    Evaluate every insertion gap after removal using directed endpoint
    distances. Accept only an improvement of the exact complete group cost.
    At most two deterministic sweeps by default, O(n^2) candidate work
    per sweep and O(n) scratch space.
    """
    if len(order)<3:
        return order
    order=list(order)
    before=_travel(entries,exits,order,start,end)
    for _ in range(sweeps):
        changed=False
        for item in tuple(order):
            i=order.index(item)
            remaining=order[:i]+order[i+1:]
            left=np.asarray([start]+[exits[j] for j in remaining],dtype=np.float64)
            right=np.asarray([entries[j] for j in remaining]+[end if end is not None else exits[item]],dtype=np.float64)
            def lengths(a,b):
                return np.hypot(a[...,0]-b[...,0],a[...,1]-b[...,1])
            with np.errstate(over="ignore",invalid="ignore"):
                delta=lengths(left,np.asarray(entries[item]))+lengths(np.asarray(exits[item]),right)-lengths(left,right)
                if end is None:
                    delta[-1]=lengths(left[-1],np.asarray(entries[item]))
            delta[~np.isfinite(delta)]=np.inf
            j=int(np.argmin(delta))
            if j==i or not isfinite(float(delta[j])):
                continue
            candidate=remaining[:j]+[item]+remaining[j:]
            after=_travel(entries,exits,candidate,start,end)
            if after+1e-9<before:
                order,before=candidate,after
                changed=True
        if not changed:
            break
    return tuple(order)


def plan_forward_order(paths,pass_indices,*,start=(0.,0.),end=None,method="hybrid"):
    """Propose index permutations within consecutive pass groups only.

    Never change path coordinates, ring seam, direction, pass order, tool
    order or selection metadata. Include the link to the next fixed group
    in each acceptance decision. End is an optional fixed downstream anchor.
    Methods: greedy (previous prototype), flatcam (closed groups only),
    hybrid (best candidate plus fixed-direction relocation, with full-route
    comparison across multiple passes). Projected adds a mixed-group vendor
    permutation proposal, discards all orientation bits, and compares exact
    directed travel against greedy and closed-only candidates. The existing
    hybrid and reference methods are unchanged. Adaptive uses projected
    candidates, then one directed relocation sweep for mixed/open groups only,
    retaining the complete projected route if refinement is worse. Candidate
    reuse is local to this call; no motion/NC/persistent-cache integration;
    rapid XY distance only, no Z or timing.
    """
    if method not in ("greedy","flatcam","hybrid","projected","adaptive"):
        raise ValueError("Unknown forward ordering method")
    start=_xy(start)
    end=None if end is None else _xy(end)
    paths=tuple(paths)
    passes=tuple(pass_indices)
    if len(paths)!=len(passes):
        raise ValueError("One pass index per path required")
    if any(type(p) is not int or p<0 for p in passes) or any(a>b for a,b in zip(passes,passes[1:])):
        raise ValueError("Expected nondecreasing pass indices")
    entries=[]
    exits=[]
    for path in paths:
        if len(path)<2:
            raise ValueError("Expected isolation path")
        # All vertices must remain finite; inspect but never alter geometry.
        for point in path:
            _xy(point)
        entries.append(_xy(path[0]))
        exits.append(_xy(path[-1]))
    original=tuple(range(len(paths)))
    before=_travel(entries,exits,original,start,end)

    @lru_cache(maxsize=64)
    def proposal(kind,indices,current):
        # Identical group and starting point imply the same deterministic
        # candidate. Reuse it across full-route comparisons in this call.
        if kind=="greedy":
            return _greedy(entries,exits,indices,current)
        if kind=="closed":
            return _flatcam_closed(entries,indices,current)
        return _flatcam_projected(entries,exits,indices,current)

    def route(strategy):
        ordered=[]
        current=start
        changed=skipped=0
        lo=0
        while lo<len(paths):
            hi=lo+1
            while hi<len(paths) and passes[hi]==passes[lo]:
                hi+=1
            baseline=tuple(range(lo,hi))
            selected=baseline
            anchor=entries[hi] if hi<len(paths) else end
            if len(baseline)>MAX_GROUP_PATHS:
                skipped+=1
            elif len(baseline)>1:
                choices=[baseline]
                closed=all(entries[i]==exits[i] for i in baseline)
                if strategy in ("greedy","hybrid","projected","adaptive"):
                    choices.append(proposal("greedy",baseline,current))
                if closed and strategy in ("flatcam","hybrid","projected","adaptive"):
                    choices.append(proposal("closed",baseline,current))
                elif not closed and strategy in ("projected","adaptive"):
                    choices.append(proposal("projected",baseline,current))
                selected=min(choices,key=lambda order:_travel(entries,exits,order,current,anchor))
                if strategy=="hybrid":
                    selected=_relocate(entries,exits,selected,current,anchor)
                elif strategy=="adaptive" and not closed:
                    selected=_relocate(entries,exits,selected,current,anchor,sweeps=1)
                if selected!=baseline:
                    changed+=1
            ordered.extend(selected)
            current=exits[selected[-1]]
            lo=hi
        result=tuple(ordered)
        after=_travel(entries,exits,result,start,end)
        # Final whole-route guard against rounding or unexpected interactions.
        if after>before:
            result,after,changed=original,before,0
        return ForwardOrder(result,before,after,changed,skipped)

    result=route(method)
    # Different pass endings can influence downstream costs. Compare full
    # routes, not just per-pass improvements, before choosing the hybrid.
    if method in ("hybrid","projected","adaptive") and len(set(passes))>1:
        references=[result,route("greedy"),route("flatcam")]
        if method=="adaptive":
            references.append(route("projected"))
        result=min(references,key=lambda report:report.candidate_rapid_mm)
    proposal.cache_clear()
    return result


def analyze_isolation_order(preview,*,start=(0.,0.),method="hybrid"):
    """One independent rapid-distance report per isolation tool stage."""
    return tuple(plan_forward_order(tuple(r.coordinates for r in stage.rings),
                                   tuple(r.pass_index for r in stage.rings),start=start,method=method)
                 for stage in preview.stages)
