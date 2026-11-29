"""Offline rectangular height map in work coordinates (mm).
No serial transport, motion authorization, extrapolation or G-code generation.
"""
from dataclasses import dataclass
from bisect import bisect_right
from math import ceil,isfinite,dist

MAX_POINTS=2500
MIN_SPACING=.1

def number(value):
    if type(value) not in (float,int) or not isfinite(value):
        raise ValueError("Finite numeric value required")
    return float(value)

@dataclass(frozen=True)
class Grid:
    x: tuple[float,...]
    y: tuple[float,...]

    def __post_init__(self):
        for axis in (self.x,self.y):
            if not isinstance(axis,tuple) or not 2<=len(axis)<=MAX_POINTS:
                raise ValueError("At least two coordinates per axis required")
            for v in axis:
                if abs(number(v))>10000:
                    raise ValueError("Coordinate outside offline planning range")
            if any(b<=a for a,b in zip(axis,axis[1:])):
                raise ValueError("Grid coordinates must increase")
        if self.count>MAX_POINTS:
            raise ValueError("Grid exceeds 2500 points")

    @property
    def count(self):
        return len(self.x)*len(self.y)

    def scan_indices(self):
        """Serpentine order; indices are (row Y, column X)."""
        for row in range(len(self.y)):
            columns=range(len(self.x)) if row%2==0 else range(len(self.x)-1,-1,-1)
            for column in columns:
                yield row,column

    def scan_points(self):
        return tuple((self.x[c],self.y[r]) for r,c in self.scan_indices())

def plan_grid(xmin,xmax,ymin,ymax,max_spacing):
    xmin,xmax,ymin,ymax,s=map(number,(xmin,xmax,ymin,ymax,max_spacing))
    if not MIN_SPACING<=s<=10000 or xmax<=xmin or ymax<=ymin:
        raise ValueError("Increasing bounds and spacing >= 0.1 mm required")
    if max(abs(v) for v in (xmin,xmax,ymin,ymax))>10000:
        raise ValueError("Coordinate outside offline planning range")
    nx,ny=ceil((xmax-xmin)/s)+1,ceil((ymax-ymin)/s)+1
    return plan_grid_counts(xmin,xmax,ymin,ymax,nx,ny)

def plan_grid_counts(xmin,xmax,ymin,ymax,nx,ny):
    xmin,xmax,ymin,ymax=map(number,(xmin,xmax,ymin,ymax))
    if xmax<=xmin or ymax<=ymin:
        raise ValueError("Increasing bounds required")
    if type(nx) is not int or type(ny) is not int or min(nx,ny)<2 or nx*ny>MAX_POINTS:
        raise ValueError("Grid requires at least 2 points per axis and at most 2500 total")
    def axis(lo,hi,n):
        return tuple(lo+(hi-lo)*i/(n-1) for i in range(n-1))+(hi,)
    return Grid(axis(xmin,xmax,nx),axis(ymin,ymax,ny))

class HeightMap:
    """Samples are signed Z heights relative to existing work zero.
    Missing samples stay missing; no assumed zero or re-centering.
    """
    def __init__(self,grid):
        if not isinstance(grid,Grid):
            raise ValueError("Grid required")
        self.grid=grid
        self.samples={}
        self.reference=None

    def set_sample(self,row,column,height):
        if type(row) is not int or type(column) is not int or not (
                0<=row<len(self.grid.y) and 0<=column<len(self.grid.x)):
            raise ValueError("Sample outside grid")
        key=(row,column)
        if height is not None:
            height=number(height)
        self.reference=None
        if height is None:
            self.samples.pop(key,None)
        else:
            self.samples[key]=number(height)

    @property
    def complete(self):
        return len(self.samples)==self.grid.count

    def stats(self):
        if not self.samples:
            return None
        lo,hi=min(self.samples.values()),max(self.samples.values())
        return lo,hi,hi-lo

    def interpolate(self,x,y):
        x,y=number(x),number(y)
        if not self.complete:
            raise ValueError("Complete all samples before interpolation")
        def cell(axis,v):
            if not axis[0]<=v<=axis[-1]:
                raise ValueError("Point outside measured grid; no extrapolation")
            i=min(bisect_right(axis,v)-1,len(axis)-2)
            return i,(v-axis[i])/(axis[i+1]-axis[i])
        c,u=cell(self.grid.x,x)
        r,v=cell(self.grid.y,y)
        z00,z10=self.samples[r,c],self.samples[r,c+1]
        z01,z11=self.samples[r+1,c],self.samples[r+1,c+1]
        return (1-v)*((1-u)*z00+u*z10)+v*((1-u)*z01+u*z11)

    def set_zero(self,x,y):
        """Map-only normalization, never an offset write."""
        value=self.interpolate(x,y)
        self.reference=(float(x),float(y),value)
        return value

    def clear_zero(self):
        self.reference=None

    def correction(self,x,y):
        return self.interpolate(x,y)-(0. if self.reference is None else self.reference[2])

    def compensated_z(self,x,y,programmed_z):
        return number(programmed_z)+self.correction(x,y)

@dataclass(frozen=True)
class ScanStep:
    """An offline action, not executable G-code or motion permission."""
    kind: str
    target: tuple[float,float,float]
    feed_mm_min: float
    sample: tuple[int,int] | None = None


@dataclass(frozen=True)
class ScanPlan:
    """Offline geometry only. Z values are work coordinates, not travel distances."""
    grid: Grid
    z_min: float
    z_safe: float
    probe_feed: float
    xy_feed: float=1000.
    retract_feed: float=300.
    start_corner: str="min-min"
    point_timeout_s: float=0.
    scan_timeout_s: float=0.

    def __post_init__(self):
        if not isinstance(self.grid,Grid):
            raise ValueError("Grid required")
        lo,hi,f,xy,up=map(number,(self.z_min,self.z_safe,self.probe_feed,self.xy_feed,self.retract_feed))
        if not -10000<=lo<hi<=10000 or not 0<f<=500:
            raise ValueError("Z min must be below safe Z; positive probe feed <= 500 required")
        if not 0<xy<=10000 or not 0<up<=10000:
            raise ValueError("Positive finite travel feeds required")
        if self.start_corner not in ("min-min","max-min","min-max","max-max"):
            raise ValueError("Select one of the four exact grid corners")
        for timeout in (self.point_timeout_s,self.scan_timeout_s):
            if not 0<=number(timeout)<=864000:
                raise ValueError("Timeout must be 0 (automatic) or positive seconds, up to 10 days")

    def scan_indices(self):
        """Start at the selected corner, keeping table indices unchanged."""
        reverse_x=self.start_corner.startswith("max")
        reverse_y=self.start_corner.endswith("max")
        for r,c in self.grid.scan_indices():
            yield (len(self.grid.y)-1-r if reverse_y else r,
                   len(self.grid.x)-1-c if reverse_x else c)

    def scan_points(self):
        return tuple((self.grid.x[c],self.grid.y[r]) for r,c in self.scan_indices())

    @property
    def first_xy(self):
        return self.scan_points()[0]

    @property
    def max_probe_travel(self):
        return self.z_safe-self.z_min

    def perimeter(self):
        a,b=self.grid.x[0],self.grid.x[-1]
        c,d=self.grid.y[0],self.grid.y[-1]
        corners=((a,c),(b,c),(b,d),(a,d))
        i=corners.index(self.first_xy)
        ordered=corners[i:]+corners[:i]+(corners[i],)
        return tuple((x,y,self.z_safe) for x,y in ordered)

    def nominal_xy_mm(self):
        points=self.scan_points()
        return sum(dist(a,b) for a,b in zip(points,points[1:]))

    def preview_steps(self):
        """Conditional path after initial safe-Z positioning.
        Each retract requires confirmed contact; no automatic continuation
        is authorized by this preview. XY targets are all at safe Z.
        """
        for r,c in self.scan_indices():
            x,y=self.grid.x[c],self.grid.y[r]
            yield ScanStep("travel_xy",(x,y,self.z_safe),self.xy_feed)
            yield ScanStep("probe_z",(x,y,self.z_min),self.probe_feed,(r,c))
            yield ScanStep("retract_if_contact",(x,y,self.z_safe),self.retract_feed)

    def full_depth_seconds(self):
        """Constant-speed budget if every probe traversed the full depth and returned.
        Excludes initial positioning, acceleration, communication, early contact and faults.
        Not a runtime guarantee.
        """
        return 60*(self.nominal_xy_mm()/self.xy_feed+
                   self.grid.count*self.max_probe_travel*(1/self.probe_feed+1/self.retract_feed))

    @property
    def effective_point_timeout_s(self):
        # Include worst in-grid positioning, full Z descent/retract and
        # protocol/acceleration allowance. A user can explicitly choose less.
        xy=(self.grid.x[-1]-self.grid.x[0])+(self.grid.y[-1]-self.grid.y[0])
        return self.point_timeout_s or ceil(60*(xy/self.xy_feed+
            self.max_probe_travel*(1/self.probe_feed+1/self.retract_feed))+30)

    @property
    def effective_scan_timeout_s(self):
        return self.scan_timeout_s or (self.grid.count*self.effective_point_timeout_s+
                ceil(60*self.max_probe_travel/self.retract_feed)+30)

    def check_machine(self,envelope,wco):
        """Pure preflight against explicit nominal machine bounds and axis rates.
        WCO must come from a verified work offset in a future live session.
        Does not certify clamp clearance or authorize movement.
        """
        from pcb_studio.domain.machine_profile import check_work_bounds
        bounds=(self.grid.x[0],self.grid.y[0],self.z_min,
                self.grid.x[-1],self.grid.y[-1],self.z_safe)
        report=check_work_bounds(envelope,bounds,wco,stage="Autolevel",face="current")
        failures=list(report.violations)
        for axis,lo,hi,mn,mx in zip("XYZ",report.machine_bounds[:3],report.machine_bounds[3:],
                                  envelope.minimum_machine_xyz,envelope.maximum_machine_xyz):
            if lo<mn+1 or hi>mx-1:
                failures.append(f"{axis} violates nominal 1 mm motion margin")
        x,y,z=envelope.profile.max_rates_mm_min
        if self.xy_feed>min(x,y):
            failures.append("XY feed exceeds axis rate")
        if max(self.probe_feed,self.retract_feed)>z:
            failures.append("Z feed exceeds axis rate")
        return tuple(failures)


