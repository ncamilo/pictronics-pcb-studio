"""Bounded NumPy workspace for independent offline NC verification.

Float64 transformations match WorkFrame; exact six-decimal formatting
remains scalar for equality and rare collapsed-edge candidates. No
writer/cache metadata is used and the circular certificate is unchanged.
"""
import numpy as np
from pcb_studio.infrastructure.cam.gcode_preview import _number

MAX_PATH_VERTICES=262144
MIN_PATH_VERTICES=32
QUANTUM=0.000001


def coordinates(path,frame):
    xy=np.asarray(path,dtype=np.float64)
    if xy.shape!=(len(path),2):
        raise ValueError("Expected finite XY coordinates")
    with np.errstate(over="ignore",invalid="ignore"):
        work=(xy-np.asarray(frame.origin,dtype=np.float64))*np.asarray(frame.signs)
    if not (np.isfinite(xy).all() and np.isfinite(work).all() and
            (np.abs(xy)<=1_000_000).all() and (np.abs(work)<=1_000_000).all()):
        raise ValueError("Value outside offline preview numeric range")
    return xy,work


def preflight(path,frame):
    """Bounded batches, preserving scalar validation for nonstandard inputs."""
    edges=0
    previous=None
    for start in range(0,len(path),MAX_PATH_VERTICES):
        block=path[start:start+MAX_PATH_VERTICES]
        # Retain the existing scalar contract for unusual numeric types.
        if not all(type(p) is tuple and len(p)==2 and
                   type(p[0]) in (float,int) and type(p[1]) in (float,int) for p in block):
            return None
        xy,_=coordinates(block,frame)
        if previous is not None:
            edges+=int(previous!=block[0])
        edges+=int(np.count_nonzero(np.any(xy[1:]!=xy[:-1],axis=1)))
        previous=block[-1]
    return edges


class PathReadback:
    def __init__(self,path,frame):
        xy,self.work=coordinates(path,frame)
        # Filter using the same one-quantum guard as scalar _collapsed;
        # only exact serialized matches are counted. Signed zeros compare equal.
        diff=np.abs(xy[1:]-xy[:-1])
        possible=np.flatnonzero(np.all(diff<=QUANTUM,axis=1)&np.any(diff!=0,axis=1))
        counts=np.zeros(len(path),dtype=np.int64)
        for i in possible:
            a,b=path[int(i)],path[int(i)+1]
            if tuple(float(_number(v)) for v in a)==tuple(float(_number(v)) for v in b):
                counts[int(i)+1]=1
        self.prefix=np.cumsum(counts)

    def endpoints(self,first,last,x,y):
        window=self.work[first:last+1]
        mask=(np.abs(window[:,0]-x)<=QUANTUM)&(np.abs(window[:,1]-y)<=QUANTUM)
        return (first+int(i) for i in np.flatnonzero(mask))

    def span_summary(self,first,last,error):
        window=self.work[first:last+1]
        return (tuple(map(float,window.min(axis=0)-error)),
                tuple(map(float,window.max(axis=0)+error)),
                int(self.prefix[last]-self.prefix[first]))


def readback_workspace(path,frame):
    if MIN_PATH_VERTICES<=len(path)<=MAX_PATH_VERTICES:
        return PathReadback(path,frame)
    return None
