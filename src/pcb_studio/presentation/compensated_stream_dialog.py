"""Dedicated virtual compensated job controller; no serial ports or file inputs."""
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QLabel,QProgressBar,
    QPushButton,QSpinBox)
from pcb_studio.application.compensated_virtual_stream import CompensatedVirtualStream,TERMINAL

class CompensatedStreamDialog(QDialog):
    def __init__(self,simulation,parent=None):
        super().__init__(parent)
        self.simulation=simulation
        self.runner=None
        self.setWindowTitle("Compensated streaming — VIRTUAL ONLY")
        self.resize(760,440)
        layout=QVBoxLayout(self)
        note=QLabel("In-memory emulator only. Starts at the simulated initial work XYZ; "
            "no physical initial positioning, spindle, firmware timing or machining authorization. "
            "ACK counts include three mode words; completed counts refer to verified XYZ movements.")
        note.setWordWrap(True)
        layout.addWidget(note)
        row=QHBoxLayout()
        self.rx_capacity=QSpinBox()
        self.rx_capacity.setRange(8,4096)
        self.rx_capacity.setValue(254)
        self.planner_capacity=QSpinBox()
        self.planner_capacity.setRange(1,256)
        self.planner_capacity.setValue(35)
        self.delay=QSpinBox()
        self.delay.setRange(0,10000)
        self.delay.setValue(0)
        for name,widget in (("Virtual RX bytes",self.rx_capacity),("Planner blocks",self.planner_capacity),
                            ("ACK delay ticks",self.delay)):
            row.addWidget(QLabel(name))
            row.addWidget(widget)
        layout.addLayout(row)
        self.status=QLabel("Ready for explicit virtual start.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.position=QLabel()
        layout.addWidget(self.position)
        self.counts=QLabel()
        layout.addWidget(self.counts)
        self.progress=QProgressBar()
        self.progress.setRange(0,len(simulation.moves))
        layout.addWidget(self.progress)
        self.rx=QProgressBar()
        self.planner=QProgressBar()
        for name,bar in (("RX used",self.rx),("Planner used",self.planner)):
            row=QHBoxLayout()
            row.addWidget(QLabel(name))
            row.addWidget(bar,1)
            layout.addLayout(row)
        row=QHBoxLayout()
        self.start=QPushButton("Start new virtual job")
        self.start.clicked.connect(self.start_job)
        self.hold=QPushButton("Hold")
        self.hold.clicked.connect(self.hold_job)
        self.resume=QPushButton("Resume")
        self.resume.clicked.connect(self.resume_job)
        self.abort=QPushButton("Abort virtual")
        self.abort.clicked.connect(self.abort_job)
        for widget in (self.start,self.hold,self.resume,self.abort):
            row.addWidget(widget)
        layout.addLayout(row)
        row=QHBoxLayout()
        self.alarm=QPushButton("Inject ALARM")
        self.alarm.clicked.connect(self.inject_alarm)
        self.disconnect=QPushButton("Inject link loss")
        self.disconnect.clicked.connect(self.inject_disconnect)
        self.suppress=QPushButton("Suppress ACK")
        self.suppress.clicked.connect(self.inject_ack_loss)
        close=QPushButton("Close")
        close.clicked.connect(self.reject)
        for widget in (self.alarm,self.disconnect,self.suppress,close):
            row.addWidget(widget)
        layout.addLayout(row)
        self.timer=QTimer(self)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self.pump)
        self.refresh()

    @property
    def active(self):
        return self.runner is not None and self.runner.state not in TERMINAL

    def start_job(self):
        if self.active:
            return
        try:
            self.runner=CompensatedVirtualStream(self.simulation,rx_capacity=self.rx_capacity.value(),
                planner_capacity=self.planner_capacity.value(),ack_delay_ticks=self.delay.value(),
                timeout_ticks=max(1000,self.delay.value()+100))
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.timer.start()
        self.refresh()

    def pump(self):
        for _ in range(128):
            if not self.active:
                break
            self.runner.tick()
            if self.runner.state=="held":
                break
        if not self.active:
            self.timer.stop()
        self.refresh()

    def hold_job(self):
        if self.active:
            self.runner.hold()
            self.refresh()

    def resume_job(self):
        if self.active:
            self.runner.resume()
            self.refresh()

    def abort_job(self):
        if self.active:
            self.runner.cancel()
            self.timer.stop()
            self.refresh()

    def inject_alarm(self):
        if self.active:
            self.runner.emulator.alarm()
            self.pump()

    def inject_disconnect(self):
        if self.active:
            self.runner.emulator.disconnect()
            self.pump()

    def inject_ack_loss(self):
        if self.active:
            self.runner.emulator.suppress_ack=True
            self.refresh()

    def refresh(self):
        r=self.runner
        e=r.emulator if r else None
        active=self.active
        held=active and r.state=="held"
        pos=e.position if e else self.simulation.initial
        self.position.setText("Virtual work XYZ (mm): "+", ".join(f"{v:.3f}" for v in pos))
        total=len(self.simulation.moves)
        self.progress.setValue(r.completed if r else 0)
        self.counts.setText(f"Sent {r.stream.sent if r else 0}/{total+3} | "
            f"ACK {r.stream.acknowledged if r else 0}/{total+3} | "
            f"Verified moves {r.completed if r else 0}/{total}")
        self.rx.setRange(0,e.rx_capacity if e else self.rx_capacity.value())
        self.rx.setValue(len(e.rx) if e else 0)
        self.planner.setRange(0,e.planner_capacity if e else self.planner_capacity.value())
        self.planner.setValue(len(e.planner) if e else 0)
        if r:
            self.status.setText(f"Stream {r.state} | Controller {e.state} | "
                f"Peak RX {e.max_rx_used} bytes | Overflow {e.overflow_count}"+
                (" | "+r.error if r.error else "")+
                (" | Explicit new virtual job required" if r.state in ("failed","cancelled") else ""))
        for widget in (self.start,self.rx_capacity,self.planner_capacity,self.delay):
            widget.setEnabled(not active)
        self.hold.setEnabled(active and not held)
        self.resume.setEnabled(held)
        for widget in (self.abort,self.alarm,self.disconnect):
            widget.setEnabled(active)
        self.suppress.setEnabled(active and not e.suppress_ack)

    def done(self,result):
        self.abort_job()
        self.timer.stop()
        super().done(result)
