"""Independent readback of compensated offline words against source XY and map."""
from dataclasses import dataclass,replace
from math import hypot
from hashlib import sha256
import re

from pcb_studio.infrastructure.cam.autolevel_compensation import (
    compensate_stage,parse,require,NUM,MAX_MOVES,MAX_SEGMENT_MM,ERROR_MM,HEADER,FOOTER)

TOL=0.000002
XYZ=re.compile(r"G1 X"+NUM+r" Y"+NUM+r" Z"+NUM+r" F"+NUM)
PROFILE_LIMIT=5000

@dataclass(frozen=True)
class ProfileSpan:
    distance_start: float
    distance_end: float
    original_z: float
    start_z: float
    end_z: float
    start_xy: tuple[float,float]
    end_xy: tuple[float,float]

@dataclass(frozen=True)
class Review:
    preview: object
    profile: tuple[ProfileSpan,...]
    cutting_distance_mm: float
    plotted_distance_mm: float
    max_depth_error_mm: float
    min_correction_mm: float
    max_correction_mm: float
    arc_count: int=0
    max_arc_xy_error_mm: float=0.
    original_moves: int=0

def verify_compensation(source,snapshot,preview):
    """Parse serialized result. Check source order, depth, endpoints, feed and clearance.
    Profile is bounded to the first 5000 cutting segments; validation covers all.
    """
    require(preview.source_sha256==sha256(source.encode("ascii")).hexdigest(),"Source hash mismatch")
    from pcb_studio.infrastructure.cam.autolevel_arcs import has_arc_modes,linearize_arcs
    if has_arc_modes(source):
        expanded=linearize_arcs(source,snapshot)
        normalized=replace(preview,source_sha256=sha256(expanded.source.encode("ascii")).hexdigest())
        result=verify_compensation(expanded.source,snapshot,normalized)
        return replace(result,preview=preview,arc_count=expanded.arcs,
                       max_arc_xy_error_mm=expanded.max_xy_error_mm,original_moves=expanded.original_moves)
    src=source.splitlines()
    require(src[:4]==[HEADER,"G21","G90","G94"] and src[-1]==FOOTER,"Source envelope")
    raw=preview.text.splitlines()
    prefix=";@autolevel "
    require(len(raw)<=MAX_MOVES+5 and all(l.startswith(prefix) for l in raw),"Invalid compensated envelope")
    words=[l[len(prefix):] for l in raw]
    require(words[:4]==["COMPENSATED OFFLINE V1","G21","G90","G94"] and
            words[-1]=="END COMPENSATED OFFLINE","Invalid compensated modes")
    it=iter(words[4:-1])
    def take():
        line=next(it,None)
        require(line is not None,"Missing compensated movement")
        return line
    require(take()==src[4] and take()==src[5],"Initial positioning changed")
    h=snapshot.height_map()
    safe=parse("z",src[4])[0]
    require(safe>max(0,max(h.samples.values())),"Unsafe original Z")
    pos=parse("xy",src[5])
    depth=None
    last_z=safe
    distance=0.
    err=0.
    corrections=[]
    profile=[]
    count=0
    output_count=2
    def surface(x,y):
        # A six-decimal serialized point may round just outside the grid.
        # Permit only rounding-sized deviation, never physical extrapolation.
        g=h.grid
        require(g.x[0]-TOL<=x<=g.x[-1]+TOL and g.y[0]-TOL<=y<=g.y[-1]+TOL,"Point outside measured grid")
        return h.interpolate(min(max(x,g.x[0]),g.x[-1]),min(max(y,g.y[0]),g.y[-1]))
    for line in src[6:-1]:
        xy=parse("xy",line)
        plunge=parse("plunge",line)
        cut=parse("cut",line)
        retract=parse("z",line)
        if xy is not None:
            require(depth is None and take()==line,"Rapid XY changed or below clearance")
            h.interpolate(*xy)
            pos=xy
            output_count+=1
        elif plunge is not None:
            require(depth is None and plunge[0]<0 and plunge[1]>0,"Invalid source plunge")
            depth,feed=plunge
            p=parse("plunge",take())
            require(p is not None and abs(p[1]-feed)<=TOL and p[0]<safe,"Invalid compensated plunge")
            expected=h.interpolate(*pos)
            require(abs(p[0]-depth-expected)<=TOL,"Plunge depth mismatch")
            last_z=p[0]
            corrections.append(last_z-depth)
            output_count+=1
        elif cut is not None:
            require(depth is not None and cut[2]>0,"Invalid source cut")
            x,y,feed=cut
            h.interpolate(x,y)
            dx,dy=x-pos[0],y-pos[1]
            length=hypot(dx,dy)
            require(length>0,"Zero-length source cut")
            start=pos
            progress=0.
            while True:
                m=XYZ.fullmatch(take())
                require(m is not None,"Expected compensated XYZ cut")
                px,py,z,f=map(float,m.groups())
                require(abs(f-feed)<=TOL and z<safe,"Cut feed or clearance changed")
                u=((px-start[0])*dx+(py-start[1])*dy)/(length*length)
                cross=abs((px-start[0])*dy-(py-start[1])*dx)/length
                end=hypot(px-x,py-y)<=TOL
                require(cross<=TOL and u>progress and u<=1+TOL/length,"Cut XY deviates from source segment")
                seg=hypot(px-pos[0],py-pos[1])
                require(0<seg<=MAX_SEGMENT_MM+TOL,"Invalid subdivision length")
                # Evaluate the actual serialized chord in every crossed cell.
                # Within a cell the error is quadratic; extrema are endpoints
                # or the derivative root, reconstructed from 3 evaluations.
                sx,sy=px-pos[0],py-pos[1]
                boundaries={0.,1.}
                for axis,origin,delta in ((h.grid.x,pos[0],sx),(h.grid.y,pos[1],sy)):
                    if delta:
                        boundaries.update(q for v in axis[1:-1] if 0<(q:=(v-origin)/delta)<1)
                def error(q):
                    return last_z+(z-last_z)*q-depth-surface(pos[0]+sx*q,pos[1]+sy*q)
                ts=sorted(boundaries)
                for a,b in zip(ts,ts[1:]):
                    e0,em,e1=error(a),error((a+b)/2),error(b)
                    qa=2*(e1+e0-2*em)
                    qb=e1-e0-qa
                    values=[abs(e0),abs(em),abs(e1)]
                    if qa and 0<(root:=-qb/(2*qa))<1:
                        values.append(abs(error(a+(b-a)*root)))
                    err=max(err,*values)
                require(err<=ERROR_MM+TOL,"Compensated chord exceeds model error limit")
                require(abs(z-depth-surface(px,py))<=TOL,"Cut endpoint depth mismatch")
                if len(profile)<PROFILE_LIMIT:
                    profile.append(ProfileSpan(distance,distance+seg,depth,last_z,z,pos,(px,py)))
                distance+=seg
                corrections.append(z-depth)
                last_z=z
                pos=(px,py)
                count+=1
                output_count+=1
                progress=u
                if end:
                    pos=(x,y)
                    break
        elif retract is not None:
            require(depth is not None and retract==(safe,) and take()==line,"Retract changed")
            depth=None
            last_z=safe
            output_count+=1
        else:
            raise ValueError("Unsupported source word")
    require(depth is None and count>0 and next(it,None) is None,"Extra or incomplete output")
    require(count==preview.cut_segments and output_count==preview.output_moves and
            preview.source_moves==len(src)-7,"Movement count mismatch")
    return Review(preview,tuple(profile),distance,profile[-1].distance_end,err,min(corrections),max(corrections),
                  original_moves=preview.source_moves+2)

def review_stage(source,snapshot):
    from pcb_studio.infrastructure.cam.autolevel_arcs import has_arc_modes,linearize_arcs
    if has_arc_modes(source):
        expanded=linearize_arcs(source,snapshot)
        p=compensate_stage(expanded.source,snapshot)
        result=verify_compensation(expanded.source,snapshot,p)
        return replace(result,preview=replace(p,source_sha256=sha256(source.encode("ascii")).hexdigest()),
                       arc_count=expanded.arcs,max_arc_xy_error_mm=expanded.max_xy_error_mm,
                       original_moves=expanded.original_moves)
    return verify_compensation(source,snapshot,compensate_stage(source,snapshot))
