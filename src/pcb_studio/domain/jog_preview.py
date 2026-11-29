"""Pure nominal incremental Jog preview; no serial, commands or motion permission."""
from dataclasses import dataclass
from pcb_studio.domain.machine_profile import MachineEnvelope, finite, xyz


@dataclass(frozen=True)
class JogPreview:
    axis: str
    start: tuple[float,float,float]
    target: tuple[float,float,float]
    feed_mm_min: float


def preview_jog(envelope,start,axis,delta_mm,feed_mm_min,*,margin_mm):
    """Check one straight axis segment inside an explicitly supplied envelope.

    Neither homing nor a coordinate readout proves physical clearance. This
    function does not establish an envelope, infer an origin or authorize motion.
    """
    if not isinstance(envelope,MachineEnvelope):
        raise ValueError("Explicit nominal machine envelope required")
    xyz(start)
    if axis not in ("X","Y","Z"):
        raise ValueError("Single XYZ axis required")
    if not finite(delta_mm) or delta_mm==0:
        raise ValueError("Nonzero finite increment required")
    if not finite(margin_mm) or margin_mm<=0:
        raise ValueError("Positive nominal margin required")
    k="XYZ".index(axis)
    if (not finite(feed_mm_min) or feed_mm_min<=0
            or feed_mm_min>envelope.profile.axes[k].max_rate_mm_min):
        raise ValueError("Feed exceeds axis rate or is invalid")
    target=list(start)
    target[k]+=delta_mm
    target=xyz(tuple(target))
    for a,x,y,lo,hi in zip("XYZ",start,target,envelope.minimum_machine_xyz,
                          envelope.maximum_machine_xyz):
        if min(x,y)<lo+margin_mm or max(x,y)>hi-margin_mm:
            raise ValueError(f"{a} segment outside nominal envelope with margin")
    return JogPreview(axis,start,target,feed_mm_min)
