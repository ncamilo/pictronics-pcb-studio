"""Opt-in exact residual parallel primitives for fixed-mode planning.

GEOS overlays and component ordering are identical to the serial reference.
A batch owns disjoint candidate component sets; the caller owns the index,
commit and executor lifetime. Not enabled by default.
"""
from math import fsum,isclose,isfinite
from shapely import prepare
from shapely.geometry import LineString

MAX_BATCH_PATHS=32
MAX_BATCH_INPUT_VERTICES=100_000


def batches(paths,size):
    """Bound pending input complexity; a single long path is always allowed."""
    batch=[]
    count=0
    for path in paths:
        if batch and (len(batch)>=size or count+len(path)>MAX_BATCH_INPUT_VERTICES):
            yield tuple(batch)
            batch=[]
            count=0
        batch.append(path)
        count+=len(path)
    if batch:
        yield tuple(batch)


def independent_clusters(index_sets):
    """Connected components of the conservative sweep/component graph."""
    parent=list(range(len(index_sets)))
    def root(i):
        while parent[i]!=i:
            parent[i]=parent[parent[i]]
            i=parent[i]
        return i
    owners={}
    for i,indices in enumerate(index_sets):
        for index in indices:
            if index in owners:
                a,b=root(i),root(owners[index])
                if a!=b:
                    parent[max(a,b)]=min(a,b)
            else:
                owners[index]=i
    groups={}
    for i in range(len(index_sets)):
        groups.setdefault(root(i),[]).append(i)
    return tuple(tuple(group) for group in groups.values())


def _cluster(parts,sweeps,index_sets,group):
    """Private component states; no writes to the parent residual or index."""
    local={index:parts[index] for j in group for index in index_sets[j]}
    gains=[]
    for j in group:
        swept=sweeps[j]
        indices=index_sets[j]
        if indices:
            prepare(swept)
        affected=[]
        for i in indices:
            before=local[i]
            if before.is_empty or swept.disjoint(before):
                continue
            gain=before.intersection(swept).area
            affected.append((i,gain))
        gains.append((j,fsum(gain for _,gain in affected)))
        for i,gain in affected:
            before=local[i]
            after=before.difference(swept)
            if (not after.is_valid or not isfinite(after.area) or not isfinite(gain)
                    or not isclose(after.area+gain,before.area,rel_tol=1e-9,abs_tol=1e-10)):
                raise ValueError("Invalid residual area partition")
            local[i]=after
    return gains,local



def apply_batch(residual,batch,radius,executor):
    """Return (length, gain) in original path order after successful commit.

    Each cluster owns all candidate components for its sweeps; no parallel
    update of a common component. A single-component target takes the same
    serial calculation path. No critical-probe or adaptive selection here.
    """
    lines=tuple(LineString(path) for path in batch)
    lengths=tuple(line.length for line in lines)
    sweeps=tuple(line.buffer(radius,quad_segs=64) for line in lines)
    sets=tuple(tuple(sorted(map(int,residual.tree.query(swept)))) if residual.tree is not None
               else (0,) for swept in sweeps)
    groups=independent_clusters(sets)
    if not groups:
        return ()
    if len(groups)>1:
        futures=[executor.submit(_cluster,residual.parts,sweeps,sets,group)
                 for group in groups]
        completed=[future.result() for future in futures]
    else:
        completed=[_cluster(residual.parts,sweeps,sets,groups[0])]
    ordered=[None]*len(batch)
    for measured,_ in completed:
        for j,gain in measured:
            ordered[j]=gain
    if any(gain is None for gain in ordered):
        raise AssertionError("Missing residual gain")
    # Publish only after every worker succeeds and every result is present.
    for _,updated in completed:
        for index,part in updated.items():
            residual.parts[index]=part
    return tuple(zip(lengths,ordered))


def fixed_pass_results(residual,paths,radius,executor):
    """Bound geometry retention; yield exactly one result per original path."""
    for batch in batches(paths,MAX_BATCH_PATHS):
        yield from apply_batch(residual,batch,radius,executor)
