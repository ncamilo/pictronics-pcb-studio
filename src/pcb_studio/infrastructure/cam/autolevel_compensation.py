"""Strict offline compensation of Studio linear stage NC.

Output is comment-only, not a runnable CNC program. No spindle, arcs, modal
shortcuts, offsets, machine envelope certification or physical authorization.
The raw height map and input NC must share the same work frame and setup.
"""
from dataclasses import dataclass
from math import ceil,hypot,isfinite
from hashlib import sha256
import re

from pcb_studio.domain.height_map_file import SavedMap
from pcb_studio.domain.autolevel import number

HEADER="(OFFLINE PREVIEW ONLY - DO NOT RUN ON CNC)"
FOOTER="(END OFFLINE PREVIEW)"
NUM=r"(-?[0-9]{1,7}\.[0-9]{6})"
PATTERNS={
    "xy":re.compile(r"G0 X"+NUM+r" Y"+NUM),
    "z":re.compile(r"G0 Z"+NUM),
    "plunge":re.compile(r"G1 Z"+NUM+r" F"+NUM),
    "cut":re.compile(r"G1 X"+NUM+r" Y"+NUM+r" F"+NUM),
}
MAX_SOURCE_BYTES=16*1024*1024
MAX_MOVES=200_000
MAX_SEGMENT_MM=1.
ERROR_MM=.001

@dataclass(frozen=True)
class CompensationPreview:
    text: str
    source_sha256: str
    source_moves: int
    output_moves: int
    cut_segments: int
    z_min: float
    z_max: float
    max_interpolation_error_mm: float

    @property
    def manufacturing_ready(self):
        return False

def require(condition,message):
    if not condition:
        raise ValueError(message)

def parse(kind,line):
    m=PATTERNS[kind].fullmatch(line)
    if not m:
        return None
    vals=tuple(float(v) for v in m.groups())
    require(all(isfinite(v) and abs(v)<=1_000_000 for v in vals),"NC numeric range")
    return vals

def _segments(h,a,b,depth):
    """Split at cell borders, then bound chord error within each bilinear cell.

    Along a straight XY line, a bilinear surface is quadratic in path
    parameter; its maximum deviation from the endpoint chord is at midpoint.
    Bound refers to the interpolated model before formatting, not real PCB error.
    """
    dx,dy=b[0]-a[0],b[1]-a[1]
    length=hypot(dx,dy)
    require(length>0,"Zero-length cutting move")
    breaks={0.,1.}
    for axis,origin,delta in ((h.grid.x,a[0],dx),(h.grid.y,a[1],dy)):
        if delta:
            breaks.update(t for v in axis[1:-1] if 0<(t:=(v-origin)/delta)<1)
    def point(t):
        if t==0:
            return a
        if t==1:
            return b
        return (a[0]+dx*t,a[1]+dy*t)
    def z(t):
        return depth+h.interpolate(*point(t))
    cuts=sorted(breaks)
    for left,right in zip(cuts,cuts[1:]):
        mid=(left+right)/2
        err=abs(z(mid)-(z(left)+z(right))/2)
        # On equal subintervals a quadratic chord error shrinks as 1/n².
        n=max(1,ceil(length*(right-left)/MAX_SEGMENT_MM),ceil((err/ERROR_MM)**.5))
        require(n<=MAX_MOVES,"Compensation subdivision limit")
        for k in range(1,n+1):
            t=right if k==n else left+(right-left)*k/n
            yield (*point(t),z(t)),err/(n*n)

def compensate_stage(source,snapshot):
    """Accept only explicit six-decimal Studio linear stage files."""
    require(isinstance(snapshot,SavedMap),"Complete saved map required")
    require(isinstance(source,str) and len(source)<=MAX_SOURCE_BYTES and source.isascii(),
            "Invalid or oversized ASCII NC")
    lines=source.splitlines()
    require(7<len(lines)<=MAX_MOVES+7 and lines[:4]==[HEADER,"G21","G90","G94"]
            and lines[-1]==FOOTER,"Expected Studio linear stage NC envelope (no arcs)")
    initial_z=parse("z",lines[4])
    pos=parse("xy",lines[5])
    require(initial_z is not None and pos is not None,"Missing explicit initial Z/XY")
    safe=initial_z[0]
    h=snapshot.height_map()
    require(safe>max(0.,max(h.samples.values())),"Original safe Z must exceed measured surface")
    h.interpolate(*pos)
    depth=None
    output=["COMPENSATED OFFLINE V1","G21","G90","G94"]
    source_moves=0
    cut_count=0
    max_error=0.
    zlo=zhi=safe
    def emit(line,z):
        nonlocal zlo,zhi
        require(len(output)<MAX_MOVES+4,"Compensated move limit exceeded")
        require(isfinite(z) and abs(z)<=1_000_000,"Compensated Z outside numeric range")
        zlo=min(zlo,z)
        zhi=max(zhi,z)
        output.append(line)
    emit(f"G0 Z{safe:.6f}",safe)
    emit(f"G0 X{pos[0]:.6f} Y{pos[1]:.6f}",safe)
    for line in lines[6:-1]:
        source_moves+=1
        xy=parse("xy",line)
        plunge=parse("plunge",line)
        cut=parse("cut",line)
        retract=parse("z",line)
        if xy is not None:
            require(depth is None,"Rapid XY below safe Z")
            h.interpolate(*xy)
            pos=xy
            emit(line,safe)
        elif plunge is not None:
            depth_new,feed=plunge
            require(depth is None and depth_new<0 and feed>0,"Invalid plunge")
            depth=depth_new
            z=depth+h.interpolate(*pos)
            require(z<safe,"Compensated plunge not below safe Z")
            emit(f"G1 Z{z:.6f} F{feed:.6f}",z)
        elif cut is not None:
            x,y,feed=cut
            require(depth is not None and feed>0,"Cut without plunge or invalid feed")
            h.interpolate(x,y)
            for (px,py,z),error in _segments(h,pos,(x,y),depth):
                require(z<safe,"Compensated cut not below safe Z")
                emit(f"G1 X{px:.6f} Y{py:.6f} Z{z:.6f} F{feed:.6f}",z)
                cut_count+=1
                max_error=max(max_error,error)
            pos=(x,y)
        elif retract is not None:
            require(depth is not None and retract==(safe,),"Invalid retract")
            emit(line,safe)
            depth=None
        else:
            raise ValueError(f"Unsupported NC word at line {source_moves+6}: {line[:80]}")
    require(depth is None and cut_count>0,"Incomplete linear cutting stage")
    output.append("END COMPENSATED OFFLINE")
    text="".join(";@autolevel "+line+"\n" for line in output)
    return CompensationPreview(text,sha256(source.encode("ascii")).hexdigest(),
        source_moves,len(output)-5,cut_count,zlo,zhi,max_error)
