"""Explicit planar work coordinates, independent of machine offsets."""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class WorkFrame:
    origin: tuple[float,float]=(0.0,0.0)
    mirror: str="none"

    def __post_init__(self):
        if (type(self.origin) is not tuple or len(self.origin)!=2
                or any(type(v) not in (float,int) or not isfinite(v) for v in self.origin)
                or self.mirror not in ("none","x","y")):
            raise ValueError("Invalid work frame")

    @property
    def signs(self):
        return (-1 if self.mirror=="x" else 1,-1 if self.mirror=="y" else 1)

    def to_work(self,xy):
        return tuple(s*(v-o) for s,v,o in zip(self.signs,xy,self.origin))

    def to_board(self,xy):
        return tuple(o+s*v for s,v,o in zip(self.signs,xy,self.origin))

    def xyz(self,p):
        return (*self.to_work(p[:2]),p[2])

    def bounds(self,bounds):
        a=self.to_work(bounds[:2])
        b=self.to_work(bounds[2:])
        return (min(a[0],b[0]),min(a[1],b[1]),max(a[0],b[0]),max(a[1],b[1]))


def corner_frame(bounds,mirror="none"):
    """Corner giving nonnegative XY within these bounds after reflection."""
    xmin,ymin,xmax,ymax=bounds
    return WorkFrame((xmax if mirror=="x" else xmin,
                      ymax if mirror=="y" else ymin),mirror)


def reference_points(bounds):
    """Exact bounding-box corners and center, in the source frame."""
    a,b,c,d=bounds
    return ((a,b),(a,d),(c,b),(c,d),((a+c)/2,(b+d)/2))


def snap_reference(xy, candidates, tolerance):
    from math import dist
    if not isfinite(tolerance) or tolerance<=0:
        raise ValueError("Invalid snap tolerance")
    # Preserve the exact candidate, not a rounded mouse position.
    nearest=min(candidates,key=lambda p:dist(p,xy),default=None)
    return nearest if nearest is not None and dist(nearest,xy)<=tolerance else xy


@dataclass(frozen=True)
class DoubleSideRegistration:
    """Nominal symmetric fixture, in source and shared stock work XY."""
    top: WorkFrame
    bottom: WorkFrame
    mirror: str
    axis_mm: float
    pin_centers_source: tuple[tuple[float,float],tuple[float,float]]
    pin_diameter_mm: float
    clearance_mm: float

    @property
    def pin_centers_work(self):
        return tuple(self.top.to_work(p) for p in self.pin_centers_source)


def plan_double_side_registration(board_bounds,stock_bounds,mirror,*,pin_diameter_mm,clearance_mm):
    """Plan two fixed pins on the stock centerline outside the board bounds.

    Mirror x reverses X (physical flip about a Y-parallel axis).
    Mirror y reverses Y (physical flip about an X-parallel axis).
    Both faces share the lower-left fixture zero. This is nominal geometry
    only: no holes are added to the source project and no NC is generated.
    """
    def checked(bounds):
        if (len(bounds)!=4 or not all(isfinite(v) for v in bounds)
                or bounds[0]>=bounds[2] or bounds[1]>=bounds[3]):
            raise ValueError("Invalid registration bounds")
        return tuple(bounds)
    b=checked(board_bounds)
    s=checked(stock_bounds)
    if mirror not in ("x","y"):
        raise ValueError("Select one physical flip axis")
    if (not isfinite(pin_diameter_mm) or pin_diameter_mm<=0
            or not isfinite(clearance_mm) or clearance_mm<0):
        raise ValueError("Invalid pin diameter or clearance")
    if not (s[0]<=b[0] and s[1]<=b[1] and b[2]<=s[2] and b[3]<=s[3]):
        raise ValueError("Board must fit inside stock")
    # Pin radius plus clearance to both board and stock edge.
    needed=pin_diameter_mm+2*clearance_mm
    k=0 if mirror=="x" else 1
    j=1-k
    if (s[k+2]-s[k]<needed or b[j]-s[j]<needed
            or s[j+2]-b[j+2]<needed):
        raise ValueError("Insufficient stock margin for two registration pins")
    axis=s[k]+(s[k+2]-s[k])/2
    pins=[]
    for along in (s[j]+(b[j]-s[j])/2,b[j+2]+(s[j+2]-b[j+2])/2):
        pins.append((axis,along) if k==0 else (along,axis))
    return DoubleSideRegistration(corner_frame(s),corner_frame(s,mirror),mirror,
                                  axis,tuple(pins),pin_diameter_mm,clearance_mm)
