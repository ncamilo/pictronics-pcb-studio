"""Offline GRBL settings snapshots and explicit nominal machine envelopes.

No controller access, no inference of machine origin from homing direction.
All checks concern the modeled tool-tip path, never machine authorization.
"""
from dataclasses import dataclass
from math import isfinite
import re

AXES="XYZ"
MASUTER_PRO_NOMINAL_TRAVEL_MM=(400.,400.,60.)
_REQUIRED=(20,21,22,23,24,25,26,27,30,31,32,
           100,101,102,110,111,112,120,121,122,130,131,132)
_SETTING=re.compile(r"\$(\d{1,3})=(-?(?:\d+(?:\.\d*)?|\.\d+))")


def finite(value):
    return type(value) in (int,float) and isfinite(value) and abs(value)<=1e9


def xyz(value):
    if type(value) is not tuple or len(value)!=3 or not all(finite(v) for v in value):
        raise ValueError("Expected three finite XYZ coordinates")
    return value


@dataclass(frozen=True)
class AxisProfile:
    steps_per_mm: float
    max_rate_mm_min: float
    acceleration_mm_s2: float
    travel_mm: float

    def __post_init__(self):
        if not all(finite(v) and v>0 for v in (
                self.steps_per_mm,self.max_rate_mm_min,self.acceleration_mm_s2,self.travel_mm)):
            raise ValueError("Axis parameters must be finite and positive")


@dataclass(frozen=True)
class MachineProfile:
    name: str
    axes: tuple[AxisProfile,AxisProfile,AxisProfile]
    soft_limits: bool
    hard_limits: bool
    homing: bool
    homing_direction_mask: int
    homing_feed_mm_min: float
    homing_seek_mm_min: float
    homing_debounce_ms: int
    homing_pull_off_mm: float
    spindle_max_rpm: float
    spindle_min_rpm: float
    laser_mode: bool
    settings: tuple[tuple[int,float],...]

    @property
    def travel_mm(self):
        return tuple(a.travel_mm for a in self.axes)

    @property
    def max_rates_mm_min(self):
        return tuple(a.max_rate_mm_min for a in self.axes)


def parse_grbl_settings(text,name="Custom GRBL"):
    """Parse copied standard $$ response; never issue commands."""
    if not isinstance(text,str) or len(text)>65536:
        raise ValueError("Invalid GRBL settings snapshot size")
    if not isinstance(name,str) or not name.strip() or len(name)>100:
        raise ValueError("Explicit machine name required")
    values={}
    for line in text.splitlines():
        line=line.strip()
        if line in ("","$$","ok"):
            continue
        match=_SETTING.fullmatch(line)
        if match is None:
            raise ValueError("Expected plain GRBL $number=value settings")
        key=int(match[1])
        value=float(match[2])
        if key in values or not finite(value):
            raise ValueError(f"Duplicate or invalid setting ${key}")
        values[key]=value
    missing=[f"${k}" for k in _REQUIRED if k not in values]
    if missing:
        raise ValueError("Missing settings: "+", ".join(missing))
    for key in (20,21,22,32):
        if values[key] not in (0,1):
            raise ValueError(f"Invalid boolean setting ${key}")
    if values[23] not in range(8) or values[26]!=int(values[26]) or not 0<=values[26]<=65535:
        raise ValueError("Invalid homing mask or debounce")
    if any(values[k]<=0 for k in (24,25,27,30)) or not 0<=values[31]<=values[30]:
        raise ValueError("Invalid homing or spindle range")
    if values[20] and not values[22]:
        raise ValueError("GRBL soft limits require homing")
    axes=tuple(AxisProfile(*(values[base+i] for base in (100,110,120,130))) for i in range(3))
    if values[27]>=min(a.travel_mm for a in axes):
        raise ValueError("Homing pull-off exceeds axis travel")
    return MachineProfile(name.strip(),axes,bool(values[20]),bool(values[21]),bool(values[22]),
                          int(values[23]),values[24],values[25],int(values[26]),values[27],
                          values[30],values[31],bool(values[32]),tuple(sorted(values.items())))


@dataclass(frozen=True)
class MachineEnvelope:
    """Explicit nominal lower machine coordinates plus positive travel.

    Work coordinates already reflect the PCB face. MPos = WPos + WCO.
    No additional reflection or homing-direction inference is applied.
    """
    profile: MachineProfile
    minimum_machine_xyz: tuple[float,float,float]

    def __post_init__(self):
        if not isinstance(self.profile,MachineProfile):
            raise ValueError("Machine profile required")
        xyz(self.minimum_machine_xyz)
        xyz(self.maximum_machine_xyz)

    @property
    def maximum_machine_xyz(self):
        return tuple(a+b for a,b in zip(self.minimum_machine_xyz,self.profile.travel_mm))


@dataclass(frozen=True)
class LimitReport:
    stage: str
    face: str
    machine_bounds: tuple[float,float,float,float,float,float]
    violations: tuple[str,...]

    @property
    def within_envelope(self):
        return not self.violations


def check_work_bounds(envelope,bounds,wco,*,stage="",face=""):
    if not isinstance(envelope,MachineEnvelope):
        raise ValueError("Explicit machine envelope required")
    xyz(wco)
    if type(bounds) is not tuple or len(bounds)!=6 or not all(finite(v) for v in bounds):
        raise ValueError("Invalid work bounds")
    low,high=bounds[:3],bounds[3:]
    if any(a>b for a,b in zip(low,high)):
        raise ValueError("Reversed work bounds")
    lo=xyz(tuple(a+b for a,b in zip(low,wco)))
    hi=xyz(tuple(a+b for a,b in zip(high,wco)))
    failures=[]
    for axis,a,b,mn,mx in zip(AXES,lo,hi,envelope.minimum_machine_xyz,envelope.maximum_machine_xyz):
        if a<mn:
            failures.append(f"{axis} minimum {a:.6f} < {mn:.6f} mm")
        if b>mx:
            failures.append(f"{axis} maximum {b:.6f} > {mx:.6f} mm")
    return LimitReport(stage,face,lo+hi,tuple(failures))


def check_double_simulation(simulation,envelope,*,top_wco,bottom_wco):
    """Use verified stage bounds, including stages omitted from animation."""
    xyz(top_wco)
    xyz(bottom_wco)
    reports=[]
    for stage in simulation.stages:
        if stage.phase=="top_isolation":
            face,wco="top",top_wco
        elif stage.phase in ("bottom_isolation","drilling","cutout"):
            face,wco="bottom",bottom_wco
        else:
            raise ValueError("Unexpected NC simulation phase")
        reports.append(check_work_bounds(envelope,stage.bounds,wco,stage=stage.file,face=face))
    if not reports:
        raise ValueError("No verified NC stages")
    return tuple(reports)
