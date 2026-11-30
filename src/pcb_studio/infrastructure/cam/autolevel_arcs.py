"""Offline tessellation of the Studio's explicit XY arc subset.

Same rounded-circle model as arc_validation: start radius, end angle and
tiny endpoint snap. No controller model, tool-envelope approval or streaming.
"""
from dataclasses import dataclass
from math import atan2,acos,ceil,cos,sin,hypot,pi,isfinite
import re
from pcb_studio.infrastructure.cam.autolevel_compensation import (
    NUM,HEADER,FOOTER,MAX_MOVES,MAX_SOURCE_BYTES,parse,require)

ARC_MODES=("G17","G91.1")
ARC=re.compile(r"G([23]) X"+NUM+r" Y"+NUM+r" I"+NUM+r" J"+NUM+r" F"+NUM)
XY_ERROR=.001
RADIUS_MISMATCH=.000002
ROUND_GUARD=.000001

@dataclass(frozen=True)
class Linearized:
    source: str
    arcs: int
    original_moves: int
    max_xy_error_mm: float

def has_arc_modes(source):
    return isinstance(source,str) and source.splitlines()[:6]==[HEADER,"G21","G90","G94",*ARC_MODES]

def linearize_arcs(source,snapshot):
    require(isinstance(source,str) and len(source)<=MAX_SOURCE_BYTES and source.isascii(),"Invalid or oversized NC")
    raw=source.splitlines()
    require(9<len(raw)<=MAX_MOVES+9 and raw[:6]==[HEADER,"G21","G90","G94",*ARC_MODES]
            and raw[-1]==FOOTER,"Expected explicit Studio XY arc envelope")
    pos=parse("xy",raw[7])
    safe=parse("z",raw[6])
    require(pos is not None and safe is not None,"Missing initial position")
    output=[*raw[:4],*raw[6:8]]
    h=snapshot.height_map()
    cutting=False
    count=0
    max_error=0.
    def append(line):
        require(len(output)<MAX_MOVES+6,"Arc expansion exceeds move limit")
        output.append(line)
    for line in raw[8:-1]:
        match=ARC.fullmatch(line)
        if match:
            require(cutting,"Arc without plunge")
            g=int(match[1])
            x,y,i,j,feed=map(float,match.groups()[1:])
            require(all(isfinite(v) and abs(v)<=1_000_000 for v in (x,y,i,j,feed)) and feed>0,
                    "Invalid arc numeric words")
            center=(pos[0]+i,pos[1]+j)
            v0=(pos[0]-center[0],pos[1]-center[1])
            v1=(x-center[0],y-center[1])
            radius=hypot(*v0)
            end_radius=hypot(*v1)
            mismatch=abs(radius-end_radius)
            require(radius>0 and end_radius>0 and mismatch<=RADIUS_MISMATCH,
                    "Arc radius mismatch")
            sign=-1 if g==2 else 1
            sweep=sign*atan2(v0[0]*v1[1]-v0[1]*v1[0],v0[0]*v1[0]+v0[1]*v1[1])
            require(0<sweep<=pi/2+1e-4,"Only Studio arcs up to 90 degrees are supported")
            angle=atan2(v0[1],v0[0])
            def circle(t):
                return (center[0]+radius*cos(angle+sign*t),center[1]+radius*sin(angle+sign*t))
            # All coordinate extrema, not merely the chord endpoints, must be in the grid.
            h.interpolate(*pos)
            h.interpolate(x,y)
            h.interpolate(*circle(sweep))
            for k in range(-4,5):
                t=sign*(k*pi/2-angle)
                if 0<t<sweep:
                    h.interpolate(*circle(t))
            budget=XY_ERROR-mismatch-ROUND_GUARD
            # Stable sagitta expression; cap angle by the Studio sweep.
            from math import asin,sqrt
            step=4*asin(sqrt(min(1.,budget/(2*radius))))
            n=max(1,ceil(sweep/step),ceil(radius*sweep))
            require(n<=MAX_MOVES,"Arc subdivision limit")
            previous=pos
            last_t=0.
            last_radial=abs(hypot(previous[0]-center[0],previous[1]-center[1])-radius)
            for k in range(1,n+1):
                ideal=(x,y) if k==n else circle(sweep*k/n)
                word=f"G1 X{ideal[0]:.6f} Y{ideal[1]:.6f} F{feed:.6f}"
                px,py,f=parse("cut",word)
                h.interpolate(px,py)
                vx,vy=px-center[0],py-center[1]
                # Read back the actual formatted endpoint, independently measuring
                # its radius and angle rather than trusting the subdivision count.
                t=sign*atan2(v0[0]*vy-v0[1]*vx,v0[0]*vx+v0[1]*vy)
                radial=abs(hypot(vx,vy)-radius)
                require(t>last_t and t<=sweep+1e-8 and (px,py)!=previous and f==feed,
                        "Rounded arc chord direction or endpoint invalid")
                bound=2*radius*sin((t-last_t)/4)**2+max(radial,last_radial)
                require(bound<=XY_ERROR,"Rounded arc chord exceeds XY tolerance")
                max_error=max(max_error,bound)
                append(word)
                previous=(px,py)
                last_t=t
                last_radial=radial
            require(previous==(x,y) and abs(last_t-sweep)<=1e-8,"Arc endpoint changed")
            pos=(x,y)
            count+=1
            continue
        xy=parse("xy",line)
        cut=parse("cut",line)
        plunge=parse("plunge",line)
        retract=parse("z",line)
        if xy is not None:
            require(not cutting,"Rapid XY during cut")
            pos=xy
        elif cut is not None:
            require(cutting,"Cut without plunge")
            pos=cut[:2]
        elif plunge is not None:
            require(not cutting and plunge[0]<0 and plunge[1]>0,"Invalid plunge")
            cutting=True
        elif retract is not None:
            require(cutting and retract==safe,"Invalid retract")
            cutting=False
        else:
            raise ValueError("Unsupported Studio arc NC word: "+line[:80])
        append(line)
    require(not cutting,"Incomplete arc stage")
    output.append(FOOTER)
    text="\n".join(output)+"\n"
    require(len(text)<=MAX_SOURCE_BYTES,"Expanded NC exceeds offline byte limit")
    return Linearized(text,count,len(raw)-7,max_error)
