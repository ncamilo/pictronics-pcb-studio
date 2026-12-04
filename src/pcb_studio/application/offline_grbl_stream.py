"""Offline-only GRBL streaming state machine with character-counting flow control."""
from collections import deque
from pcb_studio.infrastructure.grbl_emulator import GrblEmulator


class OfflineStreamer:
    """Intentionally accepts only the emulator; cannot open a physical port."""

    def __init__(self,emulator,lines,*,window=None,on_response=None,timeout_ticks=1000):
        if type(emulator) is not GrblEmulator:
            raise ValueError("Offline emulator required")
        if type(timeout_ticks) is not int or timeout_ticks<1:
            raise ValueError("Invalid virtual timeout")
        if not emulator.connected or emulator.recovery_required:
            raise ValueError("Explicit virtual reset/reconnect required")
        self.timeout_ticks=timeout_ticks
        self.stalled_ticks=0
        self.failure=None
        self.emulator=emulator
        self.window=emulator.rx_capacity if window is None else window
        if type(self.window) is not int or not 1<=self.window<=emulator.rx_capacity:
            raise ValueError("Invalid streaming window")
        if emulator.state!="Idle" or emulator.rx or emulator.planner:
            raise ValueError("Emulator must be idle and empty")
        emulator.read_lines()
        self.source=iter(lines)
        self.pending=deque()
        self.buffered=0
        self.next_line=None
        self.exhausted=False
        self.sent=self.acknowledged=0
        self.peak_buffered=0
        self.state="streaming"
        self.controller_state="Idle"
        self.last_status=None
        self.error=None
        self.on_response=on_response

    def _fail(self,message):
        self.error=message
        self.state="failed"
        # Host cannot infer which accepted commands finished from ACK alone.
        self.failure={"reason":message,"sent":self.sent,"acknowledged":self.acknowledged,
                      "unconfirmed":len(self.pending),"position_known":False}
        # Local synthetic containment, not a claim that a disconnected CNC stops.
        self.emulator.reset()
        self.emulator.recovery_required=True
        self.pending.clear()
        self.buffered=0

    def _fill(self):
        while not self.exhausted:
            if self.next_line is None:
                try:
                    line=next(self.source)
                except StopIteration:
                    self.exhausted=True
                    break
                if not isinstance(line,str):
                    raise ValueError("Expected text line")
                line=line.rstrip("\r\n")
                if any(ord(c)<32 or ord(c)>126 or c in "?!~" for c in line):
                    raise ValueError("Unsupported stream character")
                self.next_line=line.encode("ascii")+b"\n"
                if len(self.next_line)>self.window:
                    raise ValueError("Line exceeds RX streaming window")
            n=len(self.next_line)
            if self.buffered+n>self.window:
                break
            self.emulator.write(self.next_line)
            self.pending.append(n)
            self.buffered+=n
            self.sent+=1
            self.peak_buffered=max(self.peak_buffered,self.buffered)
            self.next_line=None

    def _consume(self):
        for response in self.emulator.read_lines():
            if self.on_response is not None:
                self.on_response(response)
            if response=="ok" or response.startswith("error:"):
                if not self.pending:
                    self._fail("Unsolicited acknowledgement")
                    return
                self.buffered-=self.pending.popleft()
                if response!="ok":
                    self._fail(response)
                    return
                self.acknowledged+=1
            elif response.startswith("ALARM:") or response.startswith("Grbl "):
                self._fail(response)
                return
            elif response.startswith("<") and response.endswith(">"):
                self.last_status=response
                self.controller_state=response[1:-1].split("|",1)[0]
                if self.controller_state=="Alarm":
                    self._fail("Controller alarm")
                    return
            # Informational messages are never counted as acknowledgements.

    def tick(self,*,execute=True):
        if self.state in ("failed","complete","cancelled"):
            return self.state
        if not self.emulator.connected:
            self._fail("Virtual link disconnected; execution outcome unknown")
            return self.state
        old_ack,old_status=self.acknowledged,self.last_status
        self._consume()
        if self.state=="failed":
            return self.state
        if self.state=="streaming":
            try:
                self._fill()
            except Exception as exc:
                self._fail(str(exc))
                return self.state
        self.emulator.tick(execute=execute)
        self.emulator.write(b"?")
        self._consume()
        if self.state=="failed":
            return self.state
        if self.state=="streaming" and self.exhausted and not self.pending:
            self.state="draining"
        if self.state=="draining" and self.controller_state=="Idle":
            self.state="complete"
        if self.state=="held" or self.state=="complete":
            self.stalled_ticks=0
        elif self.pending:
            # Status packets are not acknowledgements.
            self.stalled_ticks=0 if self.acknowledged!=old_ack else self.stalled_ticks+1
        elif self.state=="draining":
            self.stalled_ticks=0 if self.last_status!=old_status else self.stalled_ticks+1
        else:
            self.stalled_ticks=0
        if self.stalled_ticks>=self.timeout_ticks:
            self._fail("Virtual ACK timeout" if self.pending else "Virtual planner drain timeout")
        return self.state

    def hold(self):
        if self.state in ("streaming","draining"):
            if not self.emulator.connected:
                self._fail("Virtual link disconnected; execution outcome unknown")
                return
            self.emulator.write(b"!")
            self.state="held"

    def resume(self):
        if self.state=="held":
            if not self.emulator.connected:
                self._fail("Virtual link disconnected; execution outcome unknown")
                return
            self.stalled_ticks=0
            self.emulator.write(b"~")
            self.state="draining" if self.exhausted and not self.pending else "streaming"

    def cancel(self):
        if self.state not in ("complete","failed","cancelled"):
            if not self.emulator.connected:
                self._fail("Virtual link disconnected; execution outcome unknown")
                return
            self.emulator.reset()
            self.pending.clear()
            self.buffered=0
            self.state="cancelled"
