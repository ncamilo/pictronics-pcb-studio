"""Virtual GRBL control center. No serial transport, ports or hardware access."""
from collections import deque
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,
    QPushButton,QProgressBar,QPlainTextEdit,QLineEdit,QSpinBox,QFileDialog)
from pcb_studio.infrastructure.grbl_emulator import GrblEmulator,MAX_RX_CAPACITY,MAX_PLANNER_CAPACITY
from pcb_studio.application.offline_grbl_stream import OfflineStreamer

TERMINAL=("complete","failed","cancelled")
MAX_FILE_BYTES=256*1024*1024
MAX_LOG=300


class GrblControlCenter(QDialog):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setWindowTitle("GRBL Control Center — VIRTUAL ONLY")
        self.resize(780,580)
        self.emulator=GrblEmulator()
        self.stream=None
        self.source_file=None
        self.messages=deque(maxlen=MAX_LOG)
        self.log_dirty=True
        layout=QVBoxLayout(self)
        layout.addWidget(QLabel("OFFLINE EMULATOR ONLY — No physical port or machine connection."))
        grid=QGridLayout()
        self.xyz=[]
        for i,axis in enumerate("XYZ"):
            grid.addWidget(QLabel(axis+" (virtual mm)"),0,i)
            label=QLabel("0.000")
            label.setStyleSheet("font-size: 25px; font-family: monospace; color: #69b9ff")
            grid.addWidget(label,1,i)
            self.xyz.append(label)
        layout.addLayout(grid)
        self.state=QLabel()
        layout.addWidget(self.state)
        self.rx=QProgressBar()
        self.planner=QProgressBar()
        self.rx.setRange(0,self.emulator.rx_capacity)
        self.planner.setRange(0,self.emulator.planner_capacity)
        for name,bar in (("RX bytes used",self.rx),("Planner blocks used",self.planner)):
            row=QHBoxLayout()
            row.addWidget(QLabel(name))
            row.addWidget(bar,1)
            layout.addLayout(row)
        config=QHBoxLayout()
        self.rx_capacity=QSpinBox()
        self.rx_capacity.setRange(8,MAX_RX_CAPACITY)
        self.rx_capacity.setValue(self.emulator.rx_capacity)
        self.planner_capacity=QSpinBox()
        self.planner_capacity.setRange(1,MAX_PLANNER_CAPACITY)
        self.planner_capacity.setValue(self.emulator.planner_capacity)
        self.apply_buffers=QPushButton("Apply buffers / new virtual session")
        self.apply_buffers.clicked.connect(self.configure_buffers)
        for widget in (QLabel("RX capacity (usable bytes)"),self.rx_capacity,
                       QLabel("Planner capacity (blocks)"),self.planner_capacity,self.apply_buffers):
            config.addWidget(widget)
        layout.addLayout(config)
        self.counts=QLabel()
        layout.addWidget(self.counts)
        row=QHBoxLayout()
        self.demo=QPushButton("Run synthetic stream")
        self.demo.clicked.connect(self.start_demo)
        self.demo_count=QSpinBox()
        self.demo_count.setRange(1,1000000)
        self.demo_count.setValue(10000)
        self.load=QPushButton("Stream NC file (virtual)")
        self.load.clicked.connect(self.open_file)
        row.addWidget(self.demo)
        row.addWidget(self.demo_count)
        row.addWidget(self.load)
        layout.addLayout(row)
        row=QHBoxLayout()
        self.hold=QPushButton("Hold")
        self.resume=QPushButton("Resume")
        self.cancel=QPushButton("Cancel")
        self.reset=QPushButton("Reset virtual")
        self.alarm=QPushButton("Inject alarm")
        self.drop=QPushButton("Disconnect virtual")
        self.drop.clicked.connect(self.disconnect_virtual)
        self.silence=QPushButton("Suppress ACK")
        self.silence.clicked.connect(self.suppress_ack)
        self.delay=QSpinBox()
        self.delay.setRange(0,100000)
        self.timeout=QSpinBox()
        self.timeout.setRange(1,100000)
        self.timeout.setValue(1000)
        timing=QHBoxLayout()
        for label,field in (("ACK delay (ticks)",self.delay),("Timeout (ticks)",self.timeout)):
            timing.addWidget(QLabel(label))
            timing.addWidget(field)
        layout.addLayout(timing)
        self.hold.clicked.connect(self.hold_stream)
        self.resume.clicked.connect(self.resume_stream)
        self.cancel.clicked.connect(self.cancel_stream)
        self.reset.clicked.connect(self.reset_virtual)
        self.alarm.clicked.connect(self.inject_alarm)
        for widget in (self.hold,self.resume,self.cancel,self.reset,self.alarm,self.drop,self.silence):
            row.addWidget(widget)
        layout.addLayout(row)
        row=QHBoxLayout()
        self.command=QLineEdit()
        self.command.setPlaceholderText("Virtual command, e.g. $I or G0 X10")
        self.command.setMaxLength(126)
        self.send=QPushButton("Send virtual")
        self.send.clicked.connect(self.send_command)
        self.command.returnPressed.connect(self.send_command)
        row.addWidget(self.command,1)
        row.addWidget(self.send)
        layout.addLayout(row)
        self.log=QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(MAX_LOG)
        layout.addWidget(self.log,1)
        self.timer=QTimer(self)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self.pump)
        for line in self.emulator.read_lines():
            self.record(line)
        self.refresh()

    @property
    def active(self):
        return self.stream is not None and self.stream.state not in TERMINAL

    def record(self,line):
        # Status packets are represented by the live panel, not console spam.
        if not line.startswith("<"):
            self.messages.append(line)
            self.log_dirty=True

    def close_source(self):
        if self.source_file is not None:
            self.source_file.close()
            self.source_file=None

    def start_stream(self,lines):
        if self.active:
            return False
        try:
            self.emulator.ack_delay_ticks=self.delay.value()
            self.stream=OfflineStreamer(self.emulator,lines,on_response=self.record,
                                        timeout_ticks=self.timeout.value())
        except ValueError as exc:
            self.record(str(exc))
            self.refresh()
            return False
        self.record("Virtual stream started")
        self.timer.start()
        self.refresh()
        return True

    def configure_buffers(self):
        if self.active:
            return
        self.timer.stop()
        self.close_source()
        self.stream=None
        self.emulator=GrblEmulator(rx_capacity=self.rx_capacity.value(),
                                   planner_capacity=self.planner_capacity.value())
        self.rx.setRange(0,self.emulator.rx_capacity)
        self.planner.setRange(0,self.emulator.planner_capacity)
        self.record(f"New virtual session: RX {self.emulator.rx_capacity}, planner {self.emulator.planner_capacity}")
        for line in self.emulator.read_lines():
            self.record(line)
        self.refresh()

    def start_demo(self):
        count=self.demo_count.value()
        self.start_stream(f"G1 X{i%1000} Y{(i//1000)%1000} F100" for i in range(count))

    def open_file(self):
        path,_=QFileDialog.getOpenFileName(self,"Select virtual NC input","","NC (*.nc *.gcode *.tap);;All files (*)")
        if path:
            self.start_file(path)

    def start_file(self,path):
        if self.active:
            return False
        try:
            path=Path(path)
            if not path.is_file() or path.stat().st_size>MAX_FILE_BYTES:
                raise ValueError("Invalid or oversized NC file")
            self.source_file=path.open("r",encoding="ascii",newline="")
            source=self.source_file
            def lines():
                while True:
                    line=source.readline(128)
                    if not line:
                        return
                    if len(line.encode("ascii"))>127:
                        raise ValueError("NC line exceeds virtual RX window")
                    yield line
            if self.start_stream(lines()):
                return True
            self.close_source()
        except (OSError,ValueError,UnicodeError) as exc:
            self.close_source()
            self.record(str(exc))
            self.refresh()
        return False

    def send_command(self):
        if self.active:
            return
        command=self.command.text().strip()
        if command and self.start_stream((command,)):
            self.record("> "+command)
            self.command.clear()

    def pump(self):
        if self.stream is not None:
            # Bounded work per UI tick, with one redraw rather than per response.
            for _ in range(128):
                if not self.active:
                    break
                self.stream.tick()
                if self.stream.state=="held":
                    break
            if not self.active:
                self.timer.stop()
                self.close_source()
                self.record("Virtual stream "+self.stream.state+
                            (": "+self.stream.error if self.stream.error else ""))
        self.refresh()

    def hold_stream(self):
        if self.active:
            self.stream.hold()
            self.record("Virtual feed hold")
            self.refresh()

    def resume_stream(self):
        if self.active:
            self.stream.resume()
            self.record("Virtual resume")
            self.refresh()

    def cancel_stream(self):
        if self.active:
            self.stream.cancel()
            self.timer.stop()
            self.close_source()
            self.record("Virtual stream cancelled")
            self.refresh()

    def reset_virtual(self):
        self.cancel_stream()
        self.emulator.reconnect()
        self.stream=None
        for line in self.emulator.read_lines():
            self.record(line)
        self.refresh()

    def inject_alarm(self):
        if self.active:
            self.emulator.alarm()
            self.stream.tick()
            self.pump()

    def disconnect_virtual(self):
        if self.active:
            self.emulator.disconnect()
            self.pump()

    def suppress_ack(self):
        if self.active:
            self.emulator.suppress_ack=True
            self.record("Virtual acknowledgements suppressed")
            self.refresh()

    def refresh(self):
        e,s=self.emulator,self.stream
        for label,value in zip(self.xyz,e.position):
            label.setText(f"{value:.3f}")
        self.state.setText(f"Controller: {e.state} | Stream: {s.state if s else 'idle'}")
        self.rx.setValue(len(e.rx))
        self.planner.setValue(len(e.planner))
        self.counts.setText(f"Sent: {s.sent if s else 0:,} | ACK: {s.acknowledged if s else 0:,} | "
                            f"Completed moves (session): {e.completed:,} | Overflow: {e.overflow_count}")
        active=self.active
        held=active and s.state=="held"
        ready=not active and e.connected and not e.recovery_required
        for widget in (self.demo,self.demo_count,self.load,self.command,self.send,self.delay,self.timeout):
            widget.setEnabled(ready)
        if e.recovery_required:
            self.state.setText(self.state.text()+" | Explicit reset required")
        for widget in (self.rx_capacity,self.planner_capacity,self.apply_buffers):
            widget.setEnabled(not active)
        self.hold.setEnabled(active and not held)
        self.resume.setEnabled(held)
        self.cancel.setEnabled(active)
        self.alarm.setEnabled(active)
        self.drop.setEnabled(active)
        self.silence.setEnabled(active and not e.suppress_ack)
        if self.log_dirty:
            self.log.setPlainText("\n".join(self.messages))
            self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())
            self.log_dirty=False

    def done(self,result):
        self.cancel_stream()
        self.timer.stop()
        self.close_source()
        super().done(result)
