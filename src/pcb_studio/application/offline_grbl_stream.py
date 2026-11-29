"""Offline-only GRBL streaming state machine with character-counting flow control."""
from collections import deque
from pcb_studio.infrastructure.grbl_emulator import GrblEmulator


class OfflineStreamer:
    """Intentionally accepts only the emulator; cannot open a physical port."""

    def __init__(self,emulator,lines,*,window=None,on_response=None):
        if type(emulator) is not GrblEmulator:
            raise ValueError("Offline emulator required")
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
        self.error=None
        self.on_response=on_response

    def _fail(self,message):
        self.error=message
        self.state="failed"
        # Synthetic reset only: discard already buffered simulated moves.
        self.emulator.write(b"\x18")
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
                self.controller_state=response[1:-1].split("|",1)[0]
                if self.controller_state=="Alarm":
                    self._fail("Controller alarm")
                    return
            # Informational messages are never counted as acknowledgements.

    def tick(self,*,execute=True):
        if self.state in ("failed","complete","cancelled"):
            return self.state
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
        if self.state=="streaming" and self.exhausted and not self.pending:
            self.state="draining"
        if self.state=="draining" and self.controller_state=="Idle":
            self.state="complete"
        return self.state

    def hold(self):
        if self.state in ("streaming","draining"):
            self.emulator.write(b"!")
            self.state="held"

    def resume(self):
        if self.state=="held":
            self.emulator.write(b"~")
            self.state="draining" if self.exhausted and not self.pending else "streaming"

    def cancel(self):
        if self.state not in ("complete","failed","cancelled"):
            self.emulator.write(b"\x18")
            self.pending.clear()
            self.buffered=0
            self.state="cancelled"
