"""Nominal linear-segment timing with axis rate and acceleration limits."""
from dataclasses import dataclass
from math import dist, sqrt, isfinite
from pcb_studio.domain.machine_profile import MachineProfile,xyz,finite


@dataclass(frozen=True)
class SegmentTiming:
    cruise_seconds: float
    stop_to_stop_seconds: float
    feed_limited: bool


def segment_timing(profile,start,end,feed_mm_min=None):
    """Scalar motion along a straight line, projected onto active axes.

    None feed means nominal rapid. Otherwise use the programmed feed capped
    by each axis. Stop-to-stop is an illustrative full stop per segment model,
    not GRBL look-ahead or a guaranteed upper bound for real machining.
    """
    if not isinstance(profile,MachineProfile):
        raise ValueError("Machine profile required")
    xyz(start)
    xyz(end)
    if feed_mm_min is not None and (not finite(feed_mm_min) or feed_mm_min<=0):
        raise ValueError("Positive programmed feed required")
    length=dist(start,end)
    if not length:
        return SegmentTiming(0.,0.,False)
    direction=tuple(abs(b-a)/length for a,b in zip(start,end))
    v=min(axis.max_rate_mm_min/60/u for axis,u in zip(profile.axes,direction) if u>0)
    a=min(axis.acceleration_mm_s2/u for axis,u in zip(profile.axes,direction) if u>0)
    capped=feed_mm_min is not None and feed_mm_min/60>v
    if feed_mm_min is not None:
        v=min(v,feed_mm_min/60)
    cruise=length/v
    # Compare sqrt(L/a) and v/a rather than squaring extreme velocities.
    ramp=sqrt(length/a)
    full=v/a
    seconds=2*ramp if ramp<=full else cruise+full
    if not isfinite(seconds) or not isfinite(cruise):
        raise ValueError("Unrepresentable nominal segment timing")
    return SegmentTiming(cruise,seconds,capped)


@dataclass(frozen=True)
class MotionTiming:
    segments: int
    cruise_seconds: float
    stop_to_stop_seconds: float
    feed_limited_segments: int


def estimate_simulation_timing(simulation,profile):
    """No partial total: every verified stage must retain its movements."""
    if not simulation.stages:
        raise ValueError("No verified NC stages")
    if any(stage.moves is None for stage in simulation.stages):
        raise ValueError("Timing unavailable: some stages exceed animation memory budget")
    rows=[]
    for stage in simulation.stages:
        start=stage.initial
        cruise=stop=0.
        limited=0
        if len(stage.moves)!=stage.count:
            raise ValueError("Simulation movement count mismatch")
        for move in stage.moves:
            if move.kind in ("plunge","cut_xy"):
                if move.feed_mm_min is None:
                    raise ValueError("Missing verified programmed feed")
                feed=move.feed_mm_min
            elif move.kind in ("rapid_xy","retract"):
                feed=None
            else:
                raise ValueError("Unsupported simulation movement")
            t=segment_timing(profile,start,move.end,feed)
            cruise+=t.cruise_seconds
            stop+=t.stop_to_stop_seconds
            limited+=t.feed_limited
            start=move.end
        rows.append(MotionTiming(stage.count,cruise,stop,limited))
    return MotionTiming(sum(r.segments for r in rows),sum(r.cruise_seconds for r in rows),
                        sum(r.stop_to_stop_seconds for r in rows),sum(r.feed_limited_segments for r in rows))
