"""Persistent GRBL session with read queries and separately confirmed reset/unlock.

All serial operations belong to one worker. No automatic unlock, reset or replay.
"""
from dataclasses import dataclass
from time import monotonic,sleep
import re
from math import isfinite
from pcb_studio.infrastructure.cnc import grbl_inspector as g

QUERIES=("?","$I","$$","$#","$G","$N")
_PREFIXES=tuple("["+x+":" for x in ("G54","G55","G56","G57","G58","G59","G28","G30","G92","TLO","PRB"))
_OPT=re.compile(r"\[OPT:([^,]*),(\d+),(\d+)\]")

@dataclass(frozen=True)
class Reading:
    status: g.Status
    planner_free: int | None
    rx_free: int | None
    feed: float | None
    rpm: float | None
    pins: str | None

def parse_reading(raw):
    status=g.parse_status(raw)
    fields={}
    for field in raw[1:-1].split("|")[1:]:
        key,sep,value=field.partition(":")
        if key in ("Bf","FS","F","Pn"):
            if not sep or key in fields:
                raise ValueError("Invalid or duplicate status field")
            fields[key]=value
    def pair(key,kind):
        if key not in fields:
            return None,None
        values=tuple(kind(v) for v in fields[key].split(","))
        if len(values)!=2 or not all(isfinite(v) and 0<=v<=1e9 for v in values):
            raise ValueError("Invalid "+key+" field")
        return values
    planner,rx=pair("Bf",int)
    feed,rpm=pair("FS",float)
    if "F" in fields:
        if "FS" in fields:
            raise ValueError("Ambiguous feed field")
        feed=float(fields["F"])
        if not isfinite(feed) or not 0<=feed<=1e9:
            raise ValueError("Invalid feed field")
    return Reading(status,planner,rx,feed,rpm,fields.get("Pn"))

@dataclass(frozen=True)
class CoordinateDisplay:
    mpos: tuple[float,float,float] | None
    wpos: tuple[float,float,float] | None
    wco: tuple[float,float,float] | None
    mpos_derived: bool
    wpos_derived: bool
    wco_cached: bool


class CoordinateTracker:
    """Display-only cache for intermittent WCO packets.

    Never use the reconstructed position or remembered offset as motion
    authorization. Reset on state changes, homing and session loss.
    """
    def __init__(self):
        self.reset()

    def reset(self):
        self.wco=None
        self.state=None

    def update(self,status):
        if status.state!=self.state:
            self.reset()
            self.state=status.state
        if status.wco is not None:
            self.wco=status.wco
        m,w=status.mpos,status.wpos
        md=wd=False
        if self.wco is not None:
            if m is None and w is not None:
                m=tuple(a+b for a,b in zip(w,self.wco))
                md=True
            elif w is None and m is not None:
                w=tuple(a-b for a,b in zip(m,self.wco))
                wd=True
        return CoordinateDisplay(m,w,self.wco,md,wd,self.wco is not None and status.wco is None)


class InputDiagnostics:
    """Sampled status only; never an interlock or permission to move.

    An omitted Pn field may mean no active input or disabled reporting.
    Remember observed activations for this connection only.
    """
    inputs="XYZP"

    def __init__(self):
        self.reset()

    def reset(self):
        self.current=None
        self.observed=set()
        self.released=set()

    def update(self,reading):
        pins=reading.pins
        active=set(pins or "") & set(self.inputs)
        self.released.update(self.observed-active)
        self.observed.update(active)
        self.current=active

    def state(self,pin):
        if pin not in self.inputs:
            raise ValueError("Unknown diagnostic input")
        if self.current is None:
            return "unknown"
        if pin in self.current:
            return "active"
        if pin in self.observed:
            return "not active"
        return "not observed"

    def completed(self,pin):
        return pin in self.released


def reported_capacities(rows):
    matches=[_OPT.fullmatch(row) for row in rows if row.startswith("[OPT:")]
    if len(matches)!=1 or matches[0] is None:
        return None
    _,planner,rx=matches[0].groups()
    planner,rx=int(planner),int(rx)
    if not (1<=planner<=65535 and 1<=rx<=65535):
        return None
    return planner,rx

class QuerySession:
    def __init__(self,device,*,opener=g.open_port,clock=monotonic,settle=sleep,log=None):
        self.device=device
        self.opener,self.clock,self.settle=opener,clock,settle
        self.log=log or (lambda message:None)
        self.port=None
        self.reader=None
        self.latest=None
        self.capacities=None
        self.settings=None
        self.critical_alarm=False
        self.notices=()
        self.missed_status=0

    def open(self):
        if self.port is not None:
            raise ValueError("Session already open")
        self.port=self.opener(self.device)
        try:
            self.settle(2.)
            self.reader=g._Reader(self.port,self.clock)
            self.reader.quiet()
            return self.observe()
        except BaseException:
            self.close()
            raise

    def close(self):
        port=self.port
        self.port=self.reader=self.latest=None
        self.capacities=self.settings=None
        self.critical_alarm=False
        self.notices=()
        self.missed_status=0
        if port is not None:
            port.close()

    def _notice(self,line):
        self.log("RX: "+line)
        self.notices+= (line,)
        self.latest=self.capacities=self.settings=None
        if line.startswith("Grbl "):
            self.critical_alarm=False
        elif line in ("ALARM:1","ALARM:2","[MSG:Reset to continue]"):
            self.critical_alarm=True

    def observe(self):
        """Passive idle observation. Protocol alarms/resets are not USB errors.

        Strict poll/query remains unchanged for motion and transactions.
        A critical alarm may suppress status reports until an explicit reset.
        Never reuse the last position after a notice or a missed response.
        """
        if self.port is None:
            raise ValueError("Session not connected")
        self.notices=()
        try:
            g._write(self.port,b"?")
            deadline=self.clock()+2.
            total=0
            while True:
                try:
                    line=self.reader.line(deadline)
                except TimeoutError:
                    self.latest=None
                    self.missed_status=min(3,self.missed_status+1)
                    if not self.notices and not self.critical_alarm and self.missed_status==1:
                        self._notice("Status timeout; reference invalidated")
                    # Silence is not proof of a physical USB failure. Preserve the
                    # port for operator-confirmed reset or explicit disconnect.
                    return None
                total+=len(line)+1
                if total>g.MAX_RESPONSE:
                    raise ValueError("Excessive monitor response")
                if line.startswith("<"):
                    self.missed_status=0
                    self.latest=parse_reading(line)
                    return self.latest
                if line.startswith(("Grbl ","ALARM:","error:","[MSG:")) or line=="ok":
                    self._notice(line)
                elif line:
                    self.log("RX: "+line)
        except Exception:
            self.close()
            raise

    def recover_critical_alarm(self,*,authorized):
        """One explicitly confirmed reset; never unlock, home or replay."""
        if authorized is not True or not self.critical_alarm:
            raise ValueError("Explicit critical alarm recovery required")
        return self.reset_controller(authorized=True)

    def reset_controller(self,*,authorized):
        """Explicit reset of stopped or unresponsive controller; no reference retained."""
        if authorized is not True or self.port is None:
            raise ValueError("Explicit controller reset required")
        if self.latest is not None and (self.latest.status.state not in ("Idle","Alarm") or self.latest.pins
                                       or self.latest.feed!=0 or self.latest.rpm!=0):
            raise ValueError("Release inputs and verify physical stop before reset")
        self.notices=()
        self.latest=self.capacities=self.settings=None
        try:
            self.log("TX: Ctrl+X (operator-confirmed controller reset)")
            if self.port.write(b"\x18")!=1:
                raise IOError("Incomplete reset write")
            deadline=self.clock()+5.
            total=0
            while True:
                line=self.reader.line(deadline)
                total+=len(line)+1
                if total>g.MAX_RESPONSE:
                    raise ValueError("Excessive reset response")
                self._notice(line)
                if line.startswith("Grbl 1.1"):
                    self.missed_status=0
                    return True
        except TimeoutError:
            self._notice("Reset banner not received; controller state unknown")
            return False
        except Exception:
            self.close()
            raise

    def unlock_alarm(self,*,authorized):
        """One explicit $X. Never establish machine reference or permit motion."""
        if authorized is not True or self.port is None:
            raise ValueError("Explicit unlock required")
        if self.critical_alarm:
            raise ValueError("Critical alarm requires reset before unlock")
        r=self.observe()
        if (r is None or self.notices or self.critical_alarm or r.status.state!="Alarm"
            or r.pins or r.feed!=0 or r.rpm!=0):
            raise ValueError("Unlock requires current stopped noncritical Alarm with released inputs")
        self.latest=self.capacities=self.settings=None
        self.log("TX: $X (operator-confirmed unlock; reference remains invalid)")
        try:
            if self.port.write(b"$X\n")!=3:
                raise IOError("Incomplete unlock write")
            deadline=self.clock()+3.
            total=0
            while True:
                line=self.reader.line(deadline)
                total+=len(line)+1
                if total>g.MAX_RESPONSE:
                    raise ValueError("Excessive unlock response")
                if line=="ok":
                    self.log("RX: ok")
                    break
                if line.startswith(("ALARM:","error:","Grbl ")):
                    self._notice(line)
                    return None
                if line.startswith("[MSG:"):
                    self.log("RX: "+line)
                else:
                    self._notice("Unexpected unlock reply: "+line)
                    return None
            r=self.observe()
            if r is None or self.notices or r.status.state!="Idle" or r.pins or r.feed!=0 or r.rpm!=0:
                return None
            return r
        except TimeoutError:
            self._notice("Unlock response timeout; reference invalidated")
            return None
        except Exception:
            self.close()
            raise

    def poll(self,*,log=False):
        if self.port is None:
            raise ValueError("Session not connected")
        if log:
            self.log("TX: ?")
        try:
            status=g._status(self.port,self.reader,self.clock()+2.)
            self.latest=parse_reading(status.raw)
            if log:
                self.log("RX: "+status.raw)
            return self.latest
        except Exception:
            self.close()
            raise

    def query(self,command):
        if command not in QUERIES:
            raise ValueError("Only query commands are permitted")
        if command=="?":
            return (self.poll(log=True).status.raw,)
        if self.port is None:
            raise ValueError("Session not connected")
        # Re-check status immediately before every non-realtime query.
        before=self.poll().status.state
        if before not in g._INSPECTION_STATES:
            raise ValueError("Query requires Idle or Alarm; current state: "+before)
        validators={
            "$I":lambda s:s.startswith(("[VER:","[OPT:")) and s.endswith("]"),
            "$$":lambda s:bool(g._SETTING.fullmatch(s)),
            "$#":lambda s:s.startswith(_PREFIXES) and s.endswith("]"),
            "$G":lambda s:s.startswith("[GC:") and s.endswith("]"),
            "$N":lambda s:bool(re.fullmatch(r"\$N[01]=[^\r\n]*",s)),
        }
        self.log("TX: "+command)
        try:
            rows=g._query(self.port,self.reader,(command+"\n").encode("ascii"),
                          self.clock()+3.,validators[command],
                          expected_state=before,progress=self.log)
            after=self.poll().status.state
            if after!=before:
                raise ValueError("Controller state changed during query")
            if command=="$I":
                self.capacities=reported_capacities(rows)
            if command=="$$":
                self.settings="\n".join(rows)+"\n"
            return rows
        except Exception:
            self.close()
            raise
