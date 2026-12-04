"""Experimental direction-preserving isolation ordering; analysis only."""
from dataclasses import dataclass
from math import dist, isfinite, fsum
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


def plan_forward_order(paths,pass_indices,*,start=(0.,0.),end=None):
    """Propose index permutations within consecutive pass groups only.

    Never change path coordinates, ring seam, direction, pass order, tool
    order or selection metadata. Include the link to the next fixed group
    in each acceptance decision. End is an optional fixed downstream anchor.
    No motion/NC/cache integration; rapid XY distance only, no Z or timing.
    """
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
            candidate=_greedy(entries,exits,baseline,current)
            if _travel(entries,exits,candidate,current,anchor)<_travel(entries,exits,baseline,current,anchor):
                selected=candidate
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


def analyze_isolation_order(preview,*,start=(0.,0.)):
    """One independent rapid-distance report per isolation tool stage."""
    return tuple(plan_forward_order(tuple(r.coordinates for r in stage.rings),
                                   tuple(r.pass_index for r in stage.rings),start=start)
                 for stage in preview.stages)
