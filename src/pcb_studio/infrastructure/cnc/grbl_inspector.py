"""One-shot, explicitly requested GRBL inspection. No motion or configuration writes."""
from dataclasses import dataclass
from math import isfinite
import re
from time import monotonic,sleep

from pcb_studio.domain.machine_profile import parse_grbl_settings

_ALLOWED={b"?",b"$I\n",b"$$\n",b"$#\n",b"$G\n",b"$N\n"}
_INSPECTION_STATES={"Idle","Alarm"}
MAX_LINE=1024
MAX_RESPONSE=65536
_SETTING=re.compile(r"\$\d{1,3}=-?(?:\d+(?:\.\d*)?|\.\d+)")


@dataclass(frozen=True)
class PortInfo:
    device: str
    description: str


def list_ports():
    try:
        from serial.tools.list_ports import comports
    except ImportError as exc:
        raise ValueError("Install the optional serial extra: pip install -e .[serial]") from exc
    return tuple(PortInfo(p.device,p.description or "") for p in sorted(comports()))


def open_port(device):
    # No URL transports. Only ports enumerated locally, explicitly selected.
    if device not in {p.device for p in list_ports()}:
        raise ValueError("Selected serial port is not available")
    import serial
    port=serial.Serial(port=None,baudrate=115200,bytesize=8,parity="N",stopbits=1,
                       timeout=.05,write_timeout=.5,xonxoff=False,rtscts=False,dsrdtr=False)
    # Reduces reset risk but USB drivers can still toggle DTR/RTS on open.
    port.dtr=False
    port.rts=False
    port.port=device
    try:
        port.open()
    except BaseException:
        port.close()
        raise
    return port


@dataclass(frozen=True)
class Status:
    state: str
    mpos: tuple[float,float,float] | None
    wpos: tuple[float,float,float] | None
    wco: tuple[float,float,float] | None
    raw: str


def parse_status(line):
    if not isinstance(line,str) or not line.startswith("<") or not line.endswith(">"):
        raise ValueError("Invalid GRBL status packet")
    parts=line[1:-1].split("|")
    if parts[0].split(":")[0] not in ("Idle","Run","Hold","Jog","Alarm","Door","Check","Home","Sleep"):
        raise ValueError("Unknown GRBL state")
    coords={}
    for field in parts[1:]:
        key,sep,value=field.partition(":")
        if key in ("MPos","WPos","WCO"):
            if not sep or key in coords:
                raise ValueError("Invalid or duplicate status coordinate")
            try:
                v=tuple(float(x) for x in value.split(","))
            except ValueError as exc:
                raise ValueError("Invalid status coordinate") from exc
            if len(v)!=3 or not all(isfinite(x) and abs(x)<=1e6 for x in v):
                raise ValueError("Invalid status coordinate")
            coords[key]=v
    if not ("MPos" in coords or "WPos" in coords):
        raise ValueError("Missing GRBL position")
    # WCO is intermittent; never assume zero or infer a missing field.
    return Status(parts[0],coords.get("MPos"),coords.get("WPos"),coords.get("WCO"),line)


@dataclass(frozen=True)
class Inspection:
    port: str
    status: Status
    build: tuple[str,...]
    settings: str
    offsets: tuple[str,...]
    modal: tuple[str,...]
    profile_warning: str = ""


class _Reader:
    def __init__(self,port,clock):
        self.port,self.clock=port,clock
        self.buffer=bytearray()

    def line(self,deadline):
        while self.clock()<deadline:
            index=self.buffer.find(b"\n")
            if index>=0:
                if index>MAX_LINE:
                    raise ValueError("GRBL response line too long")
                raw=bytes(self.buffer[:index])
                del self.buffer[:index+1]
                return raw.rstrip(b"\r").decode("ascii")
            if len(self.buffer)>MAX_LINE:
                raise ValueError("GRBL response line too long")
            chunk=self.port.read(min(1024,max(1,self.port.in_waiting)))
            self.buffer.extend(chunk)
        raise TimeoutError("GRBL response timeout")

    def quiet(self,timeout=.3):
        # Discard boot messages and stale replies, but never send reset.
        end=self.clock()+timeout
        total=0
        while self.clock()<end:
            chunk=self.port.read(min(1024,max(1,self.port.in_waiting)))
            total+=len(chunk)
            if total>MAX_RESPONSE:
                raise ValueError("Excessive startup data")
        if self.port.in_waiting:
            raise ValueError("Serial input not quiet after opening")
        self.buffer.clear()


def _write(port,data):
    if data not in _ALLOWED:
        raise ValueError("Command not permitted by inspection driver")
    if port.write(data)!=len(data):
        raise IOError("Incomplete serial write")


def _status(port,reader,deadline):
    _write(port,b"?")
    total=0
    while True:
        line=reader.line(deadline)
        total+=len(line)+1
        if total>MAX_RESPONSE:
            raise ValueError("Excessive status response")
        if line.startswith("<"):
            return parse_status(line)
        if line.startswith(("ALARM:","error:","Grbl ")):
            raise ValueError("Controller changed state: "+line)
        if line=="ok":
            raise ValueError("Unexpected acknowledgement before query")


def _query(port,reader,command,deadline,valid,*,expected_state="Idle",progress=None):
    _write(port,command)
    rows=[]
    size=0
    while True:
        line=reader.line(deadline)
        if progress:
            progress("RX: "+line)
        size+=len(line)+1
        if size>MAX_RESPONSE:
            raise ValueError("GRBL response too large")
        if line=="ok":
            if not rows:
                raise ValueError("Empty query response")
            return tuple(rows)
        if line.startswith(("ALARM:","error:","Grbl ")):
            raise ValueError("Controller rejected or reset during query: "+line)
        if line.startswith("<"):
            if parse_status(line).state!=expected_state:
                raise ValueError("Controller changed state during inspection")
            continue
        if not valid(line):
            raise ValueError("Unexpected GRBL query response: "+line)
        rows.append(line)


def inspect_controller(device,*,full=True,identify_only=False,opener=open_port,clock=monotonic,settle=sleep,progress=None):
    """One bounded inspection, closing the port on every outcome.

    No background polling or automatic reconnect. Queries only in Idle or Alarm.
    Opening USB serial may reset some controllers: operator must confirm stopped.
    """
    if not isinstance(device,str) or not device or len(device)>512:
        raise ValueError("Select a serial port")
    port=opener(device)
    try:
        if progress:
            progress("Opening selected serial port; waiting for startup")
        settle(2.)
        reader=_Reader(port,clock)
        reader.quiet()
        status=_status(port,reader,clock()+2.)
        if progress:
            progress("RX: "+status.raw)
        if not full and not identify_only:
            return Inspection(device,status,(),"",(),())
        if status.state not in _INSPECTION_STATES:
            raise ValueError("Full inspection requires Idle or Alarm; status: "+status.state)
        initial_state=status.state
        def query(command,valid):
            if progress:
                progress("Reading "+command.decode().strip())
            return _query(port,reader,command,clock()+3.,valid,expected_state=initial_state,progress=progress)
        build=query(b"$I\n",lambda s:s.startswith(("[VER:","[OPT:")) and s.endswith("]"))
        if identify_only:
            return Inspection(device,status,build,"",(),())
        if not any(s.startswith("[VER:1.1") for s in build):
            raise ValueError("Expected GRBL 1.1 build information")
        settings="\n".join(query(b"$$\n",lambda s:bool(_SETTING.fullmatch(s))))+"\n"
        # Validate firmware data before exposing it as a portable profile.
        warning=""
        try:
            parse_grbl_settings(settings)
        except ValueError as exc:
            warning="Settings received but not compatible with the standard profile: "+str(exc)
        prefixes=tuple("["+x+":" for x in ("G54","G55","G56","G57","G58","G59","G28","G30","G92","TLO","PRB"))
        offsets=query(b"$#\n",lambda s:s.startswith(prefixes) and s.endswith("]"))
        modal=query(b"$G\n",lambda s:s.startswith("[GC:") and s.endswith("]"))
        status=_status(port,reader,clock()+2.)
        if progress:
            progress("RX: "+status.raw)
        if status.state!=initial_state:
            raise ValueError("Controller changed state during inspection")
        return Inspection(device,status,build,settings,offsets,modal,warning)
    finally:
        port.close()
