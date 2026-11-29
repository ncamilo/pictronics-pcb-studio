"""Display-only LOD and viewport selection for indexed isolation lines."""
from dataclasses import dataclass
from math import isfinite,sqrt
import numpy as np
from pcb_studio.presentation.render_buffers import (PathBuffer,LOD_TOLERANCES,
    PIXEL_TOLERANCE,MIN_STAGE_VERTICES,path_bounds,visible_indices)


@dataclass(frozen=True)
class Level:
    pos: np.ndarray
    edges: np.ndarray
    bounds: np.ndarray
    edge_offsets: np.ndarray

    @classmethod
    def from_buffer(cls,buffer):
        starts=np.arange(len(buffer.vertices)-1,dtype=np.uint32)
        keep=np.ones(len(starts),dtype=bool)
        keep[buffer.offsets[1:-1]-1]=False
        starts=starts[keep]
        offsets=buffer.offsets-np.arange(len(buffer.offsets))
        return cls(buffer.vertices.astype(np.float32),np.column_stack((starts,starts+1)),
                   path_bounds(buffer),offsets)

    def select(self,view):
        selected=visible_indices(self.bounds,view)
        if len(selected)==len(self.bounds):
            edges=self.edges
        elif len(selected):
            edges=np.concatenate([self.edges[self.edge_offsets[i]:self.edge_offsets[i+1]]
                                  for i in selected],axis=0)
        else:
            edges=self.edges[:0]
        return tuple(map(int,selected)),edges


def camera_view(rect,size,pixel_ratio):
    """Aspect=1 PanZoomCamera: expand requested rect to viewbox aspect.

    Return padded local-coordinate bounds and physical pixel scale.
    Use the same uniform scale as VisPy, including letterbox expansion.
    """
    x,y,w,h=map(float,rect)
    sw,sh=map(float,size)
    if not all(isfinite(v) for v in (x,y,w,h,sw,sh,pixel_ratio)) or min(w,h,sw,sh,pixel_ratio)<=0:
        return None
    scale=min(sw/w,sh/h)
    vw,vh=sw/scale,sh/scale
    cx,cy=x+w/2,y+h/2
    pad=8/scale
    return (cx-vw/2-pad,cy-vh/2-pad,cx+vw/2+pad,cy+vh/2+pad),scale*pixel_ratio


def level_from_arrays(pos,edges):
    if (pos.dtype!=np.float32 or pos.ndim!=2 or pos.shape[1]!=2 or len(pos)<2
            or not np.isfinite(pos).all() or edges.dtype!=np.uint32
            or edges.ndim!=2 or edges.shape[1]!=2 or not len(edges)):
        raise ValueError("Invalid isolation arrays")
    starts=edges[:,0]
    if (starts[0]!=0 or starts[-1]!=len(pos)-2
            or not np.all(edges[:,1]==starts+1)):
        raise ValueError("Invalid isolation path connectivity")
    delta=np.diff(starts)
    if np.any((delta!=1)&(delta!=2)):
        raise ValueError("Invalid isolation path connectivity")
    breaks=starts[np.flatnonzero(delta==2)].astype(np.int64)+2
    offsets=np.concatenate(([0],breaks,[len(pos)]))
    if np.any(np.diff(offsets)<2):
        raise ValueError("Invalid isolation path connectivity")
    # Reuse the validated scene arrays directly. Bounds have the same
    # exact float32-origin values as before, represented in float64.
    bounds=path_bounds(PathBuffer(pos,offsets)).astype(np.float64)
    bounds.setflags(write=False)
    edge_offsets=offsets-np.arange(len(offsets))
    edge_offsets.setflags(write=False)
    return Level(pos,edges,bounds,edge_offsets),offsets


class IsolationLOD:
    def __init__(self,pos,edges,*,extra_budget=262144):
        level,offsets=level_from_arrays(pos,edges)
        self.levels={0.:level}
        if len(pos)>=MIN_STAGE_VERTICES and extra_budget>0:
            # Float64 is needed only while calculating new reduced levels.
            # A warm cache or zero budget avoids this conversion entirely.
            buffer=PathBuffer.from_paths(tuple(pos[a:b] for a,b in zip(offsets[:-1],offsets[1:])))
            # Coarse levels first. Bound extra geometry, not just the input.
            for t in reversed(LOD_TOLERANCES):
                simplified=buffer.simplified(t)
                n=len(simplified.vertices)
                if n<len(pos) and n<=extra_budget:
                    self.levels[t]=Level.from_buffer(simplified)
                    extra_budget-=n

    def choose(self,scale,coordinate_error):
        # Float32 snapshot error is per axis; include its Euclidean bound.
        # No simplification if the pixel budget is exhausted. At extreme
        # zoom the full snapshot still has its original float32 precision.
        budget=PIXEL_TOLERANCE/scale-sqrt(2)*coordinate_error
        return max((t for t in self.levels if t<=budget),default=0.)


class IsolationVisual:
    def __init__(self,visual,lod):
        self.visual=visual
        self.lod=lod
        self.key=None
        self.uploaded_tolerance=None
        self.stats={}

    def update(self,view,scale,error):
        t=self.lod.choose(scale,error)
        level=self.lod.levels[t]
        selected,edges=level.select(view)
        key=(t,selected)
        if key!=self.key:
            if len(edges):
                if self.uploaded_tolerance!=t:
                    self.visual.set_data(pos=level.pos,connect=edges)
                    self.uploaded_tolerance=t
                else:
                    self.visual.set_data(connect=edges)
            self.visual.visible=bool(len(edges))
            self.key=key
        # Indices reference the chosen level's persistent vertex buffer.
        self.stats=dict(tolerance_mm=t,total_paths=len(level.bounds),
                        visible_paths=len(selected),buffer_vertices=len(level.pos),
                        submitted_segments=len(edges),
                        full_segments=len(self.lod.levels[0.].edges))
