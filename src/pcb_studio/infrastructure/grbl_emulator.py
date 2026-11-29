"""Deterministic in-memory GRBL-like transport. No serial or hardware access.

A limited protocol model, not firmware or a general G-code interpreter.
One tick represents a scheduling opportunity, not a physical time interval.
"""
from collections import deque
from math import isfinite
import re


_WORD=re.compile(r"([XYZF])(-?(?:\d+(?:\.\d*)?|\.\d+))")
_MOVE=re.compile(r"G([01])\s+(.+)")
_BANNER="Grbl 1.1h ['$' for help]"
MAX_RX_CAPACITY=4096
MAX_PLANNER_CAPACITY=256


class GrblEmulator:
    def __init__(self,*,rx_capacity=127,planner_capacity=15,ack_delay_ticks=0):
        if type(rx_capacity) is not int or not 8<=rx_capacity<=MAX_RX_CAPACITY:
            raise ValueError("Invalid RX capacity")
        if type(planner_capacity) is not int or not 1<=planner_capacity<=MAX_PLANNER_CAPACITY:
            raise ValueError("Invalid planner capacity")
        if type(ack_delay_ticks) is not int or not 0<=ack_delay_ticks<=100000:
            raise ValueError("Invalid acknowledgement delay")
        self.ack_delay_ticks=ack_delay_ticks
        self.clock=0
        self.delayed=deque()
        self.connected=True
        self.recovery_required=False
        self.suppress_ack=False
        self.rx_capacity=rx_capacity
        self.planner_capacity=planner_capacity
        self.rx=bytearray()
        self.planner=deque()
        self.responses=deque([_BANNER])
        self.position=(0.,0.,0.)
        self.planned=self.position
        self.state="Idle"
        self.overflow_count=0
        self.max_rx_used=0
        self.accepted=0
        self.completed=0

    def read_lines(self):
        lines=tuple(self.responses)
        self.responses.clear()
        return lines

    def status(self):
        xyz=",".join(f"{v:.3f}" for v in self.position)
        return f"<{self.state}|MPos:{xyz}|Bf:{self.planner_capacity-len(self.planner)},{self.rx_capacity-len(self.rx)}>"

    def disconnect(self):
        """Synthetic link loss; buffered commands may have already executed."""
        self.connected=False
        self.responses.clear()
        self.delayed.clear()

    def reconnect(self):
        """Explicit new virtual session; no automatic replay."""
        self.connected=True
        self.reset()

    def reset(self):
        self.recovery_required=False
        self.suppress_ack=False
        self.delayed.clear()
        self.rx.clear()
        self.planner.clear()
        self.planned=self.position
        self.state="Idle"
        self.responses.clear()
        self.responses.append(_BANNER)

    def alarm(self):
        self.delayed.clear()
        self.rx.clear()
        self.planner.clear()
        self.planned=self.position
        self.state="Alarm"
        self.responses.append("ALARM:1")

    def write(self,data):
        if not isinstance(data,bytes):
            raise TypeError("Expected bytes")
        if not self.connected:
            raise ConnectionError("Virtual link disconnected")
        for byte in data:
            if byte==0x18:
                self.reset()
            elif byte==ord("?"):
                self.responses.append(self.status())
            elif byte==ord("!"):
                if self.state in ("Idle","Run"):
                    self.state="Hold:0"
            elif byte==ord("~"):
                if self.state=="Hold:0":
                    self.state="Run" if self.planner or self.rx else "Idle"
            elif len(self.rx)>=self.rx_capacity:
                # Explicit synthetic fault, not a claim about firmware overflow response.
                self.overflow_count+=1
                self.alarm()
                return
            else:
                self.rx.append(byte)
                self.max_rx_used=max(self.max_rx_used,len(self.rx))

    def _parse(self,line):
        line=line.strip()
        if self.state=="Alarm":
            if line=="$X":
                self.state="Idle"
                return "ok",None
            return "error:9",None
        if not line or (line.startswith("(") and line.endswith(")")):
            return "ok",None
        if line in ("G21","G90","G94"):
            return "ok",None
        if line=="$I":
            self.responses.append("[VER:1.1h:OFFLINE-EMULATOR]")
            self.responses.append(f"[OPT:V,{self.planner_capacity},{self.rx_capacity}]")
            return "ok",None
        m=_MOVE.fullmatch(line)
        if not m:
            return "error:20",None
        values={}
        for word in m[2].split():
            match=_WORD.fullmatch(word)
            if match is None or match[1] in values:
                return "error:2",None
            value=float(match[2])
            if not isfinite(value) or abs(value)>1_000_000:
                return "error:2",None
            values[match[1]]=value
        if not any(axis in values for axis in "XYZ"):
            return "error:26",None
        if m[1]=="1" and values.get("F",0)<=0:
            return "error:22",None
        if m[1]=="0" and "F" in values:
            return "error:20",None
        return "ok",tuple(values.get(a,v) for a,v in zip("XYZ",self.planned))

    def tick(self,*,execute=True):
        """Advance at most one planner move and parse at most one queued line."""
        self.clock+=1
        while self.delayed and self.delayed[0][0]<=self.clock:
            _,response=self.delayed.popleft()
            if self.connected and not self.suppress_ack:
                self.responses.append(response)
        if not self.connected or self.state=="Hold:0":
            return
        if self.state!="Alarm" and execute and self.planner:
            self.position=self.planner.popleft()
            self.completed+=1
        # Limit even non-motion parsing when planner is full: conservative model.
        if len(self.planner)<self.planner_capacity:
            end=self.rx.find(b"\n")
            if end>=0:
                raw=bytes(self.rx[:end])
                del self.rx[:end+1]
                try:
                    response,target=self._parse(raw.decode("ascii"))
                except (UnicodeError,ValueError,OverflowError):
                    response,target="error:2",None
                if target is not None:
                    self.planner.append(target)
                    self.planned=target
                if response=="ok":
                    self.accepted+=1
                if not self.suppress_ack:
                    if self.ack_delay_ticks:
                        self.delayed.append((self.clock+self.ack_delay_ticks,response))
                    else:
                        self.responses.append(response)
        if self.state!="Alarm":
            self.state="Run" if self.planner else "Idle"
