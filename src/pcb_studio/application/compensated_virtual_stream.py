"""Verified compensated simulation -> virtual GRBL only.

No physical transport injection, runnable file export or initial approach.
The synthetic controller starts at the modeled initial work XYZ.
"""
from math import isfinite
from pcb_studio.infrastructure.cam.autolevel_simulation import Simulation
from pcb_studio.infrastructure.grbl_emulator import GrblEmulator
from pcb_studio.application.offline_grbl_stream import OfflineStreamer

TERMINAL=("complete","failed","cancelled")
EPS=0.000001

def near(a,b):
    return len(a)==len(b)==3 and all(abs(x-y)<=EPS for x,y in zip(a,b))

def commands(sim):
    yield from ("G21","G90","G94")
    for m in sim.moves:
        x,y,z=m.end
        if m.kind=="rapid XY":
            yield f"G0 X{x:.6f} Y{y:.6f}"
        elif m.kind=="retract":
            yield f"G0 Z{z:.6f}"
        elif m.kind=="plunge":
            yield f"G1 Z{z:.6f} F{m.feed:.6f}"
        elif m.kind=="cut":
            yield f"G1 X{x:.6f} Y{y:.6f} Z{z:.6f} F{m.feed:.6f}"
        else:
            raise ValueError("Unsupported modeled move")

class CompensatedVirtualStream:
    def __init__(self,sim,*,rx_capacity=254,planner_capacity=35,ack_delay_ticks=0,
                 timeout_ticks=1000,on_response=None):
        if not isinstance(sim,Simulation) or not sim.limit_report.within_envelope or not sim.moves:
            raise ValueError("Within-envelope compensated simulation required")
        self.simulation=sim
        self.total_moves=len(sim.moves)
        self.total_commands=self.total_moves+3
        self.emulator=GrblEmulator(rx_capacity=rx_capacity,planner_capacity=planner_capacity,
                                   ack_delay_ticks=ack_delay_ticks)
        self.emulator.position=self.emulator.planned=sim.initial
        self.stream=OfflineStreamer(self.emulator,commands(sim),timeout_ticks=timeout_ticks,
                                    on_response=on_response)
        self.checked=0
        self.validation_error=None

    @property
    def state(self):
        return "failed" if self.validation_error is not None else self.stream.state

    @property
    def error(self):
        return self.validation_error or self.stream.error

    @property
    def completed(self):
        return self.checked

    def _reject(self,message):
        self.validation_error=message
        self.stream.cancel()
        self.emulator.reset()
        self.emulator.recovery_required=True

    def tick(self,*,execute=True):
        if self.state in TERMINAL:
            return self.state
        self.stream.tick(execute=execute)
        if self.stream.state=="failed":
            return self.state
        n=self.emulator.completed
        if n!=self.checked:
            if n!=self.checked+1 or n>self.total_moves or not near(
                    self.emulator.position,self.simulation.moves[n-1].end):
                self._reject("Virtual completed XYZ differs from modeled movement")
                return self.state
            self.checked=n
        if self.stream.state=="complete":
            if (self.checked!=self.total_moves or self.stream.sent!=self.total_commands or
                    self.stream.acknowledged!=self.total_commands or self.emulator.state!="Idle" or
                    self.emulator.rx or self.emulator.planner or self.stream.pending or
                    self.emulator.overflow_count or not near(self.emulator.position,self.simulation.moves[-1].end)):
                self._reject("Virtual completion or buffer drain mismatch")
        return self.state

    def hold(self):
        if self.state not in TERMINAL:
            self.stream.hold()

    def resume(self):
        if self.state not in TERMINAL:
            self.stream.resume()

    def cancel(self):
        if self.state not in TERMINAL:
            self.stream.cancel()
