"""Persistent physical GRBL query console, isolated from motion/streaming."""
from queue import Queue,Empty,Full
from threading import Event
from time import monotonic
from PySide6.QtCore import QThread,Signal
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,
    QPushButton,QComboBox,QCheckBox,QPlainTextEdit,QLineEdit)
from pcb_studio.infrastructure.cnc import grbl_monitor as monitor
from pcb_studio.infrastructure.cnc import grbl_inspector as inspector


class MonitorWorker(QThread):
    log=Signal(str)
    reading=Signal(object)
    connected=Signal()
    metadata=Signal(object)
    failed=Signal(str)

    def __init__(self,device,parent=None,*,factory=monitor.QuerySession):
        super().__init__(parent)
        self.device,self.factory=device,factory
        self.stop_requested=Event()
        self.commands=Queue(maxsize=1)

    def request(self,command):
        if command not in monitor.QUERIES or self.stop_requested.is_set():
            return False
        try:
            self.commands.put_nowait(command)
            return True
        except Full:
            return False

    def stop(self):
        self.stop_requested.set()

    def run(self):
        session=None
        try:
            session=self.factory(self.device,log=self.log.emit)
            reading=session.open()
            if self.stop_requested.is_set():
                return
            self.reading.emit(reading)
            self.connected.emit()
            while not self.stop_requested.is_set():
                try:
                    command=self.commands.get(timeout=.5)
                except Empty:
                    if not self.stop_requested.is_set():
                        self.reading.emit(session.poll())
                    continue
                if self.stop_requested.is_set():
                    break
                session.query(command)
                self.reading.emit(session.latest)
                self.metadata.emit((session.capacities,session.settings))
        except Exception as exc:
            self.failed.emit(str(exc) or type(exc).__name__)
        finally:
            if session is not None:
                try:
                    session.close()
                except Exception as exc:
                    self.failed.emit("Port close failed: "+str(exc))


class GrblMonitorDialog(QDialog):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setWindowTitle("GRBL USB Monitor — READ ONLY")
        self.resize(820,630)
        self.worker=None
        self.online=False
        self.close_pending=False
        self.error=None
        self.settings=None
        self.capacities=None
        self.input_diagnostics=monitor.InputDiagnostics()
        layout=QVBoxLayout(self)
        note=QLabel("Physical USB queries only. Opening the port may reset some controllers. "
                    "Stop the machine, switch off spindle and close other senders before connecting. "
                    "No homing, unlock, movement, settings writes or G-code streaming.")
        note.setWordWrap(True)
        layout.addWidget(note)
        row=QHBoxLayout()
        self.ports=QComboBox()
        self.scan=QPushButton("Refresh ports")
        self.scan.clicked.connect(self.scan_ports)
        self.connect_button=QPushButton("Connect")
        self.connect_button.clicked.connect(self.connect_port)
        self.disconnect_button=QPushButton("Disconnect")
        self.disconnect_button.clicked.connect(self.disconnect_port)
        for widget in (self.ports,self.scan,self.connect_button,self.disconnect_button):
            row.addWidget(widget)
        layout.addLayout(row)
        self.consent=QCheckBox("Machine stopped, spindle off, other sender closed")
        self.consent.setStyleSheet("QCheckBox { spacing: 8px; } QCheckBox::indicator { width: 20px; height: 20px; border: 2px solid #c0d8ed; background: #293e54; } QCheckBox::indicator:checked { background: #1387d0; border: 3px solid white; }")
        self.consent.toggled.connect(self.refresh)
        self.ports.currentIndexChanged.connect(lambda *_:self.consent.setChecked(False))
        layout.addWidget(self.consent)
        self.state=QLabel("Disconnected")
        layout.addWidget(self.state)
        grid=QGridLayout()
        self.values={}
        for i,name in enumerate(("MPos","WPos","WCO")):
            grid.addWidget(QLabel(name),i+1,0)
            for j,axis in enumerate("XYZ"):
                if i==0:
                    grid.addWidget(QLabel(axis),0,j+1)
                label=QLabel("—")
                grid.addWidget(label,i+1,j+1)
                self.values[name,axis]=label
        layout.addLayout(grid)
        self.telemetry=QLabel("No current status")
        self.telemetry.setWordWrap(True)
        layout.addWidget(self.telemetry)
        inputs=QGridLayout()
        self.input_labels={}
        for i,(pin,name) in enumerate((("X","Limit X"),("Y","Limit Y"),("Z","Limit Z"),("P","Probe Z"))):
            inputs.addWidget(QLabel(name),0,i)
            label=QLabel("Unknown")
            label.setMinimumHeight(36)
            label.setWordWrap(True)
            inputs.addWidget(label,1,i)
            self.input_labels[pin]=label
        layout.addLayout(inputs)
        self.input_hint=QLabel("Input diagnostics: sampled only, not a motion safety interlock. "
                              "Activate and release accessible sensors individually with machine stopped.")
        self.input_hint.setWordWrap(True)
        layout.addWidget(self.input_hint)
        self.refresh_inputs()
        self.capacity_label=QLabel("Reported capacities: unknown (send $I)")
        layout.addWidget(self.capacity_label)
        self.raw=QLabel("")
        self.raw.setWordWrap(True)
        layout.addWidget(self.raw)
        row=QHBoxLayout()
        self.command=QComboBox()
        self.command.addItems(monitor.QUERIES)
        self.send=QPushButton("Send query")
        self.send.clicked.connect(self.send_query)
        self.use=QPushButton("Use settings in Machine Profile")
        self.use.clicked.connect(self.accept)
        for widget in (QLabel("Query"),self.command,self.send,self.use):
            row.addWidget(widget)
        layout.addLayout(row)
        self.console=QPlainTextEdit()
        self.console.setReadOnly(True)
        self.console.setMaximumBlockCount(1000)
        layout.addWidget(self.console,1)
        self.scan_ports()

    def scan_ports(self):
        if self.worker is not None:
            return
        self.ports.clear()
        self.consent.setChecked(False)
        try:
            for p in inspector.list_ports():
                self.ports.addItem(p.device+" — "+p.description,p.device)
        except (ValueError,OSError) as exc:
            self.console.appendPlainText(str(exc))
        self.refresh()

    def connect_port(self):
        if self.worker is not None or not self.consent.isChecked() or self.ports.currentData() is None:
            return
        self.settings=self.capacities=self.error=None
        self.input_diagnostics.reset()
        self.refresh_inputs()
        self.capacity_label.setText("Reported capacities: unknown (send $I)")
        self.consent.setChecked(False)
        self.console.clear()
        self.state.setText("Connecting...")
        self.worker=MonitorWorker(self.ports.currentData(),self)
        self.worker.log.connect(self.console.appendPlainText)
        self.worker.reading.connect(self.show_reading)
        self.worker.connected.connect(self.on_connected)
        self.worker.metadata.connect(self.on_metadata)
        self.worker.failed.connect(self.on_failure)
        self.worker.finished.connect(self.on_finished)
        self.refresh()
        self.worker.start()

    def on_connected(self):
        if self.worker is not None and not self.worker.stop_requested.is_set():
            self.online=True
            self.state.setText("Connected — query only")
            self.refresh()

    def on_metadata(self,data):
        self.capacities,self.settings=data
        if self.capacities is not None:
            planner,rx=self.capacities
            self.capacity_label.setText(f"Reported capacities: Planner {planner} blocks | RX {rx} bytes")
        self.refresh()

    def show_reading(self,r):
        if self.worker is None or self.worker.stop_requested.is_set():
            return
        s=r.status
        for name,coords in (("MPos",s.mpos),("WPos",s.wpos),("WCO",s.wco)):
            for i,axis in enumerate("XYZ"):
                self.values[name,axis].setText("—" if coords is None else f"{coords[i]:.3f}")
        def val(x):
            return "—" if x is None else str(x)
        self.telemetry.setText(f"State: {s.state} | Planner free: {val(r.planner_free)} | RX free: {val(r.rx_free)} | "
                               f"Feed: {val(r.feed)} | RPM: {val(r.rpm)} | Pins: {val(r.pins)}")
        self.raw.setText(s.raw)
        self.input_diagnostics.update(r)
        self.refresh_inputs()
        self.refresh()

    def refresh_inputs(self):
        styles={"active":("#794727","#fff0d3"),"not active":("#21473d","#b7f0d8"),
                "not observed":("#293e54","#c0d8ed"),"unknown":("#293e54","#aab9ca")}
        for pin,label in self.input_labels.items():
            state=self.input_diagnostics.state(pin)
            bg,fg=styles[state]
            label.setText(state.capitalize()+(" | seen + released" if self.input_diagnostics.completed(pin) else ""))
            label.setStyleSheet(f"QLabel {{ background: {bg}; color: {fg}; border: 1px solid #526981; "
                                "border-radius: 4px; padding: 4px; }")
        count=sum(self.input_diagnostics.completed(pin) for pin in "XYZ")
        probe="seen + released" if self.input_diagnostics.completed("P") else "not yet observed and released"
        self.input_hint.setText(f"Session observations: limits {count}/3; probe {probe}. "
                                "Missing Pn may mean inactive or reporting unavailable. "
                                "Sampled diagnostics only; not a motion safety interlock.")

    def send_query(self):
        if self.online and self.worker is not None:
            if not self.worker.request(self.command.currentText()):
                self.console.appendPlainText("Query queue busy")

    def disconnect_port(self):
        if self.worker is not None:
            self.online=False
            self.state.setText("Disconnecting...")
            self.input_diagnostics.reset()
            self.refresh_inputs()
            self.worker.stop()
            self.refresh()

    def on_failure(self,message):
        self.error=message
        self.input_diagnostics.reset()
        self.refresh_inputs()
        self.settings=self.capacities=None
        self.capacity_label.setText("Reported capacities: unknown (session error)")
        self.console.appendPlainText("Session stopped: "+message)

    def on_finished(self):
        worker=self.worker
        self.worker=None
        self.online=False
        self.state.setText("Disconnected"+(" — session error" if self.error else ""))
        for label in self.values.values():
            label.setText("—")
        self.telemetry.setText("No current status")
        self.input_diagnostics.reset()
        self.refresh_inputs()
        if self.capacities is not None:
            planner,rx=self.capacities
            self.capacity_label.setText(f"Last reported capacities (disconnected): Planner {planner} | RX {rx}")
        self.raw.clear()
        worker.deleteLater()
        self.refresh()
        if self.close_pending:
            self.close_pending=False
            self.reject()

    def refresh(self,*_):
        idle=self.worker is None
        self.connect_button.setEnabled(idle and self.consent.isChecked() and self.ports.currentData() is not None)
        self.disconnect_button.setEnabled(not idle and not self.worker.stop_requested.is_set())
        for widget in (self.ports,self.scan,self.consent):
            widget.setEnabled(idle)
        self.send.setEnabled(self.online)
        self.command.setEnabled(self.online)
        # Profile handoff requires explicit disconnect, so no port remains open.
        valid=False
        if idle and self.settings:
            try:
                from pcb_studio.domain.machine_profile import parse_grbl_settings
                parse_grbl_settings(self.settings)
                valid=True
            except ValueError:
                pass
        self.use.setEnabled(valid)

    def done(self,result):
        if self.worker is not None:
            self.close_pending=True
            self.disconnect_port()
            return
        super().done(result)

    def closeEvent(self,event):
        if self.worker is not None:
            self.close_pending=True
            self.disconnect_port()
            event.ignore()
        else:
            super().closeEvent(event)
