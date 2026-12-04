"""Offline playback of readback-checked compensated XYZ movements."""
from dataclasses import dataclass
from bisect import bisect_right
from math import dist,isfinite
from pcb_studio.domain.machine_profile import MachineEnvelope,check_work_bounds
from pcb_studio.domain.motion_timing import segment_timing
from pcb_studio.infrastructure.cam.autolevel_review import Review,XYZ
from pcb_studio.infrastructure.cam.autolevel_compensation import parse,require,MAX_MOVES

@dataclass(frozen=True)
class Move:
    kind: str
    start: tuple
    end: tuple
    feed: float | None
    start_s: float
    end_s: float

@dataclass(frozen=True)
class Simulation:
    initial: tuple
    moves: tuple[Move,...]
    end_times: tuple[float,...]
    cruise_seconds: float
    stop_to_stop_seconds: float
    max_requested_rates: tuple
    max_nominal_rates: tuple
    limited_moves: int
    limit_report: object

    def position(self,seconds):
        require(isfinite(seconds),"Finite playback time required")
        t=max(0.,min(seconds,self.cruise_seconds))
        if t==self.cruise_seconds:
            return self.moves[-1].end,self.moves[-1].kind,len(self.moves)
        i=min(bisect_right(self.end_times,t),len(self.moves)-1)
        m=self.moves[i]
        frac=(t-m.start_s)/(m.end_s-m.start_s) if m.end_s>m.start_s else 1.
        return tuple(a+(b-a)*frac for a,b in zip(m.start,m.end)),m.kind,i+1

def simulate_review(review,snapshot,envelope):
    """All modeled moves after initial positioning, no live controller.

    The first Z/XY positioning commands have unknown physical start and are
    excluded from timing/playback. The initial target is checked against limits.
    Cruise animation is idealized, with axis caps; acceleration is accounted
    for separately in the stop-to-stop estimate, not a GRBL planner emulation.
    """
    require(isinstance(review,Review) and isinstance(envelope,MachineEnvelope),"Verified review and explicit machine envelope required")
    raw=review.preview.text.splitlines()
    prefix=";@autolevel "
    require(7<len(raw)<=MAX_MOVES+5 and all(l.startswith(prefix) for l in raw),"Invalid offline preview")
    words=[l[len(prefix):] for l in raw]
    require(words[:4]==["COMPENSATED OFFLINE V1","G21","G90","G94"] and words[-1]=="END COMPENSATED OFFLINE","Invalid preview modes")
    safe=parse("z",words[4])
    xy=parse("xy",words[5])
    require(safe is not None and xy is not None,"Missing initial positioning")
    safe=safe[0]
    pos=initial=(*xy,safe)
    hm=snapshot.height_map()
    require(safe>max(0.,max(hm.samples.values())),"Unsafe Z clearance")
    hm.interpolate(*xy)
    lo,hi=list(pos),list(pos)
    moves=[]
    end_times=[]
    time=stop=0.
    requested=[0.,0.,0.]
    nominal=[0.,0.,0.]
    limited=0
    cutting=False
    cuts=0
    for line in words[6:-1]:
        xy=parse("xy",line)
        z=parse("z",line)
        plunge=parse("plunge",line)
        cut=XYZ.fullmatch(line)
        if xy is not None:
            require(not cutting and pos[2]==safe,"Rapid XY below clearance")
            end=(*xy,safe)
            feed,kind=None,"rapid XY"
        elif z is not None:
            require(cutting and z==(safe,),"Invalid retract")
            end=(*pos[:2],safe)
            feed,kind=None,"retract"
            cutting=False
        elif plunge is not None:
            require(not cutting and plunge[0]<safe and plunge[1]>0,"Invalid plunge")
            end=(*pos[:2],plunge[0])
            feed,kind=plunge[1],"plunge"
            cutting=True
        elif cut is not None:
            x,y,z,f=map(float,cut.groups())
            require(cutting and z<safe and f>0,"Invalid cut")
            end=(x,y,z)
            feed,kind=f,"cut"
            cuts+=1
        else:
            raise ValueError("Unsupported compensated word")
        # Serialized intermediate points may differ by a rounding quantum.
        grid=hm.grid
        require(grid.x[0]-2e-6<=end[0]<=grid.x[-1]+2e-6 and
                grid.y[0]-2e-6<=end[1]<=grid.y[-1]+2e-6,"Move outside measured grid")
        t=segment_timing(envelope.profile,pos,end,feed)
        length=dist(pos,end)
        if length:
            for i,(a,b) in enumerate(zip(pos,end)):
                if feed is not None:
                    requested[i]=max(requested[i],abs(b-a)/length*feed)
                nominal[i]=max(nominal[i],abs(b-a)*60/t.cruise_seconds)
        limited+=int(t.feed_limited)
        moves.append(Move(kind,pos,end,feed,time,time+t.cruise_seconds))
        time+=t.cruise_seconds
        stop+=t.stop_to_stop_seconds
        end_times.append(time)
        for i,v in enumerate(end):
            lo[i]=min(lo[i],v)
            hi[i]=max(hi[i],v)
        pos=end
    require(not cutting and len(moves)+2==review.preview.output_moves and cuts==review.preview.cut_segments
            and time>0,"Incomplete simulation")
    limits=check_work_bounds(envelope,tuple(lo+hi),snapshot.g54,stage="Compensated offline")
    return Simulation(initial,tuple(moves),tuple(end_times),time,stop,tuple(requested),tuple(nominal),limited,limits)
