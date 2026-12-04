"""Renderer-only float64 path buffers and bounded levels of detail.

Canonical CAM geometry, measurements and NC never read these buffers.
Offsets delimit independent polylines; singletons are drill markers.
Simplification uses GEOS Douglas-Peucker, in source millimetres.
"""
from dataclasses import dataclass
from math import isfinite
import numpy as np
from shapely.geometry import LineString
from shapely.errors import GEOSException

LOD_TOLERANCES=(0.001,0.004,0.016,0.064)
PIXEL_TOLERANCE=0.25
MIN_STAGE_VERTICES=8192
MAX_STAGE_VERTICES=2_000_000


@dataclass(frozen=True)
class PathBuffer:
    vertices: np.ndarray
    offsets: np.ndarray

    @classmethod
    def from_paths(cls,paths):
        lengths=[len(p) for p in paths]
        if any(n<1 for n in lengths):
            raise ValueError("Empty render path")
        offsets=np.empty(len(lengths)+1,dtype=np.int64)
        offsets[0]=0
        np.cumsum(lengths,out=offsets[1:])
        vertices=np.empty((int(offsets[-1]),2),dtype=np.float64)
        for i,path in enumerate(paths):
            vertices[offsets[i]:offsets[i+1]]=path
        if not np.isfinite(vertices).all():
            raise ValueError("Nonfinite render coordinates")
        vertices.setflags(write=False)
        offsets.setflags(write=False)
        return cls(vertices,offsets)

    def paths(self):
        for a,b in zip(self.offsets[:-1],self.offsets[1:]):
            yield self.vertices[a:b]

    @property
    def nbytes(self):
        return self.vertices.nbytes+self.offsets.nbytes

    def simplified(self,tolerance):
        if not isfinite(tolerance) or tolerance<=0:
            raise ValueError("Invalid visual tolerance")
        paths=[]
        for path in self.paths():
            if len(path)<=2:
                paths.append(path)
                continue
            closed=np.array_equal(path[0],path[-1])
            try:
                result=LineString(path).simplify(tolerance,preserve_topology=False)
                if result.geom_type!="LineString" or result.is_empty:
                    paths.append(path)
                    continue
                coords=np.asarray(result.coords,dtype=np.float64)
            except GEOSException:
                paths.append(path)
                continue
            # Preserve endpoint positions, open/closed state, and all path
            # boundaries. A tiny closed ring must not become a point or line.
            if (len(coords)<2 or not np.array_equal(coords[0],path[0])
                    or not np.array_equal(coords[-1],path[-1])
                    or (closed and (len(coords)<4 or len(np.unique(coords[:-1],axis=0))<3))):
                paths.append(path)
            else:
                paths.append(coords)
        return PathBuffer.from_paths(paths)


def choose_tolerance(scale,device_pixel_ratio=1.0):
    effective=scale*device_pixel_ratio
    if not isfinite(effective) or effective<=0:
        return 0.0
    return next((t for t in reversed(LOD_TOLERANCES)
                 if t*effective<=PIXEL_TOLERANCE),0.0)


def path_bounds(buffer):
    """Canonical per-path bounding boxes in original order, including markers."""
    if len(buffer.offsets)==1:
        bounds=np.empty((0,4),dtype=np.float64)
    else:
        starts=buffer.offsets[:-1]
        bounds=np.concatenate((np.minimum.reduceat(buffer.vertices,starts,axis=0),
                               np.maximum.reduceat(buffer.vertices,starts,axis=0)),axis=1)
    bounds.setflags(write=False)
    return bounds


def visible_indices(bounds,view):
    """Inclusive overlap: never discard a line crossing the viewport."""
    xmin,ymin,xmax,ymax=view
    return np.flatnonzero((bounds[:,2]>=xmin)&(bounds[:,0]<=xmax)&
                          (bounds[:,3]>=ymin)&(bounds[:,1]<=ymax))
