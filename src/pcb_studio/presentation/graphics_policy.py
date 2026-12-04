"""Conservative session-only renderer selection; no CAM geometry changes."""
from dataclasses import dataclass
from math import isfinite
import json
import re

AUTO_MIN_VERTICES=100_000
AUTO_MAX_CAPTURE_SECONDS=0.05
SOFTWARE_RENDERERS=("llvmpipe","softpipe","swrast","software","swiftshader",
                    "basic render","gdi generic","lavapipe","microsoft basic")


@dataclass(frozen=True)
class Capabilities:
    version: str
    renderer: str
    vendor: str
    capture_seconds: float

    @property
    def supported(self):
        m=re.match(r"^(\d+)\.(\d+)",self.version)
        return bool(m and tuple(map(int,m.groups()))>=(3,3) and self.renderer.strip()
                    and self.vendor.strip() and isfinite(self.capture_seconds)
                    and 0<self.capture_seconds<=10)

    @property
    def software(self):
        return any(s in self.renderer.lower() for s in SOFTWARE_RENDERERS)


def parse_probe(output):
    lines=[line.removeprefix("GRAPHICS PROBE ") for line in output.splitlines()
           if line.startswith("GRAPHICS PROBE ")]
    if len(lines)!=1:
        raise ValueError("No unique graphics probe result")
    data=json.loads(lines[0])
    if not isinstance(data,dict) or any(type(data.get(k)) is not str
                                       for k in ("version","renderer","vendor")):
        raise ValueError("Invalid graphics probe identification")
    if type(data.get("capture_seconds")) not in (int,float):
        raise ValueError("Invalid graphics probe timing")
    caps=Capabilities(data["version"],data["renderer"],data["vendor"],data["capture_seconds"])
    if not caps.supported:
        raise ValueError("Unsupported desktop OpenGL context")
    return caps


def select_renderer(mode,vertices,caps=None):
    """Returns (cpu/gpu/probe, reason). Manual GPU allows software GL."""
    if mode=="cpu":
        return "cpu","CPU selected"
    if mode not in ("auto","gpu"):
        raise ValueError("Unknown graphics mode")
    if mode=="auto" and vertices<AUTO_MIN_VERTICES:
        return "cpu","Small CAM: CPU preferred"
    if caps is None:
        return "probe","Checking OpenGL in separate process"
    if not caps.supported:
        return "cpu","OpenGL probe did not pass"
    if mode=="auto" and caps.software:
        return "cpu","Software OpenGL detected"
    if mode=="auto" and caps.capture_seconds>AUTO_MAX_CAPTURE_SECONDS:
        return "cpu","OpenGL probe exceeds 50 ms"
    return "gpu",("Manual OpenGL" if mode=="gpu" else "Auto: OpenGL probe passed")
