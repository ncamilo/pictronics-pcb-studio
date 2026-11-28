"""Float64 proposal accelerator; never an NC geometry certificate.

Only long candidate spans use array screening. Near any decision boundary,
defer to the authoritative scalar arc_bound. The final selected span and
every rounded NC command still receive the scalar certificate.
"""
from math import hypot, isfinite, pi, ulp
import numpy as np

MIN_VECTOR_EDGES=64
MAX_PATH_VERTICES=262144
ANGLE_MARGIN=1e-11


class ArcProposalWorkspace:
    def __init__(self,path):
        self.points=np.asarray(path,dtype=np.float64)

    def fits(self,path,first,last,center,clockwise,tolerance):
        if last-first<MIN_VECTOR_EDGES:
            return None
        cx,cy=center
        x,y=path[first][0]-cx,path[first][1]-cy
        radius=hypot(x,y)
        if not 0<radius<=10000:
            return False
        guard=32*max(ulp(cx),ulp(cy),ulp(radius),ulp(path[first][0]),ulp(path[first][1]))
        if guard>=tolerance:
            return False
        if abs(hypot(path[last][0]-cx,path[last][1]-cy)-radius)>guard:
            return False
        # Scalar fallback near numerical thresholds. Use the larger
        # coordinate/radius ULP scale for the proposal uncertainty band.
        margin=max(1e-12,128*max(ulp(cx),ulp(cy),ulp(radius),
                                ulp(path[first][0]),ulp(path[first][1])))
        with np.errstate(over="ignore",invalid="ignore",divide="ignore",under="ignore"):
            v=self.points[first:last+1]-np.asarray(center,dtype=np.float64)
            a,b=v[:-1],v[1:]
            cross=a[:,0]*b[:,1]-a[:,1]*b[:,0]
            dot=a[:,0]*b[:,0]+a[:,1]*b[:,1]
            angle=(-1 if clockwise else 1)*np.arctan2(cross,dot)
            if not np.isfinite(angle).all():
                return None
            amin,amax=float(angle.min()),float(angle.max())
            sweep=float(angle.sum())
            if amin < -ANGLE_MARGIN or amax > pi/2+ANGLE_MARGIN:
                return False
            if (amin<=ANGLE_MARGIN or amax>=pi/2-ANGLE_MARGIN or
                    abs(sweep-(pi/2+1e-12))<=ANGLE_MARGIN or abs(sweep-0.02)<=ANGLE_MARGIN):
                return None
            if sweep>pi/2+1e-12 or sweep<0.02:
                return False
            delta=b-a
            d2=delta[:,0]**2+delta[:,1]**2
            if (d2<=0).any() or not np.isfinite(d2).all():
                return None
            t=np.clip(-(a[:,0]*delta[:,0]+a[:,1]*delta[:,1])/d2,0,1)
            closest=a+t[:,None]*delta
            low=np.hypot(closest[:,0],closest[:,1])
            radii=np.hypot(v[:,0],v[:,1])
            high=np.maximum(radii[:-1],radii[1:])
            worst=float(np.maximum(np.abs(low-radius),np.abs(high-radius)).max())+guard
        if not isfinite(worst) or abs(worst-tolerance)<=margin:
            return None
        return worst<tolerance


def proposal_workspace(path):
    if not MIN_VECTOR_EDGES+1<=len(path)<=MAX_PATH_VERTICES:
        return None
    # Keep unusual or very large coordinates on the reference path.
    if not all(type(p) is tuple and all(type(v) in (int,float) and abs(v)<=1_000_000
                                         for v in p) for p in path):
        return None
    return ArcProposalWorkspace(path)
