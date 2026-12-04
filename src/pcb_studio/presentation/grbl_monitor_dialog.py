"""Persistent physical GRBL query console, isolated from motion/streaming."""
from queue import Queue,Empty,Full
from threading import Event
from time import monotonic
from PySide6.QtCore import QThread,Signal
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,
    QPushButton,QComboBox,QCheckBox,QPlainTextEdit,QLineEdit,QMessageBox,
    QWidget,QScrollArea,QFrame,QDoubleSpinBox,QFileDialog,QProgressBar)
from pcb_studio.infrastructure.cnc import grbl_monitor as monitor
from pcb_studio.infrastructure.cnc import grbl_inspector as inspector


class MonitorWorker(QThread):
    log=Signal(str)
    reading=Signal(object)
    connected=Signal()
    metadata=Signal(object)
    failed=Signal(str)
    homed=Signal(object)
    jog_ready=Signal(object)
    jogged=Signal(object)
    zeroed=Signal(object)
    probed=Signal(object)
    controller_notice=Signal(object)
    scan_sample=Signal(object)
    scan_done=Signal(object)
    scan_rejected=Signal(str)
    preflight_done=Signal(object)
    preflight_rejected=Signal(str)
    dry_progress=Signal(object)
    dry_done=Signal(object)
    dry_rejected=Signal(str)

    def __init__(self,device,parent=None,*,factory=monitor.QuerySession):
        super().__init__(parent)
        self.device,self.factory=device,factory
        self.stop_requested=Event()
        self.commands=Queue(maxsize=1)
        self.home_abort=Event()
        self.jog_abort=Event()
        self.probe_abort=Event()
        self.scan_abort=Event()
        self.dry_abort=Event()
        self.probe_result=None

    def request(self,command):
        if command not in monitor.QUERIES or self.stop_requested.is_set():
            return False
        try:
            self.commands.put_nowait(command)
            return True
        except Full:
            return False

    def request_home(self):
        if self.stop_requested.is_set():
            return False
        self.home_abort.clear()
        try:
            self.commands.put_nowait("supervised_home")
            return True
        except Full:
            return False

    def request_jog(self,preview):
        if self.stop_requested.is_set():
            return False
        self.jog_abort.clear()
        try:
            self.commands.put_nowait(("supervised_jog",preview))
            return True
        except Full:
            return False

    def request_zero(self,axes,position):
        if self.stop_requested.is_set():
            return False
        try:
            self.commands.put_nowait(("set_work_zero",axes,position))
            return True
        except Full:
            return False

    def request_apply_probe(self,result):
        if self.stop_requested.is_set():
            return False
        try:
            self.commands.put_nowait(("apply_probe_zero",result))
            return True
        except Full:
            return False

    def request_probe(self,plan):
        if self.stop_requested.is_set():
            return False
        self.probe_abort.clear()
        try:
            self.commands.put_nowait(("supervised_probe",plan))
            return True
        except Full:
            return False

    def request_scan(self,plan,g54,start):
        if self.stop_requested.is_set():
            return False
        self.scan_abort.clear()
        try:
            self.commands.put_nowait(("autolevel",plan,g54,start))
            return True
        except Full:
            return False

    def request_dry_run(self,plan):
        from pcb_studio.infrastructure.cnc.dry_run_plan import DryRunPlan
        if self.stop_requested.is_set() or not isinstance(plan,DryRunPlan):
            return False
        self.dry_abort.clear()
        try:
            self.commands.put_nowait(("dry_run_xy",plan))
            return True
        except Full:
            return False

    def request_preflight(self,request):
        if self.stop_requested.is_set():
            return False
        try:
            self.commands.put_nowait(("dry_run_preflight",request))
            return True
        except Full:
            return False

    def request_recovery(self,command="reset_controller"):
        if self.stop_requested.is_set() or command not in ("reset_controller","unlock_alarm"):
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
        envelope=None
        try:
            session=self.factory(self.device,log=self.log.emit)
            reading=session.open()
            if self.stop_requested.is_set():
                return
            if session.notices or reading is None or session.critical_alarm:
                self.controller_notice.emit((session.notices,session.critical_alarm,reading is not None))
            if reading is not None:
                self.reading.emit(reading)
            self.connected.emit()
            def observe():
                nonlocal envelope
                r=session.observe()
                if session.notices or r is None or session.critical_alarm:
                    envelope=None
                    self.probe_result=None
                    self.jog_ready.emit(None)
                    self.controller_notice.emit((session.notices,session.critical_alarm,r is not None))
                if r is not None:
                    if r.status.state!="Idle":
                        envelope=None
                        self.probe_result=None
                        self.jog_ready.emit(None)
                    self.reading.emit(r)
                return r
            while not self.stop_requested.is_set():
                try:
                    command=self.commands.get(timeout=.5)
                except Empty:
                    if not self.stop_requested.is_set():
                        observe()
                    continue
                if self.stop_requested.is_set():
                    break
                if command in ("reset_controller","unlock_alarm"):
                    self.probe_result=None
                    envelope=None
                    self.jog_ready.emit(None)
                    try:
                        if command=="reset_controller":
                            success=session.reset_controller(authorized=True)
                            r=None
                            message="Reset completed; homing required." if success else "Reset not confirmed; review controller."
                        else:
                            r=session.unlock_alarm(authorized=True)
                            message="Unlocked; homing required." if r is not None else "Unlock not confirmed; review controller."
                    except ValueError as exc:
                        if session.port is None:
                            raise
                        r=None
                        message="Recovery rejected: "+str(exc)
                    self.log.emit(message)
                    self.controller_notice.emit((session.notices+(message,),session.critical_alarm,r is not None))
                    if r is not None:
                        self.reading.emit(r)
                    continue
                if command=="?":
                    observe()
                    continue
                # Check for asynchronous notices before starting any queued transaction.
                r=observe()
                if r is None or session.notices or session.critical_alarm:
                    self.log.emit("Queued operation discarded: controller state requires review.")
                    if isinstance(command,tuple) and command[0]=="dry_run_preflight":
                        self.preflight_rejected.emit("Controller state requires review")
                    if isinstance(command,tuple) and command[0]=="dry_run_xy":
                        self.dry_rejected.emit("Controller state requires review; no dry-run movement requested")
                    continue
                if command=="supervised_home":
                    self.probe_result=None
                    from pcb_studio.infrastructure.cnc.grbl_homing import supervised_home
                    result=supervised_home(session,authorized=True,
                        abort_requested=lambda:self.home_abort.is_set() or self.stop_requested.is_set())
                    envelope=None
                    self.homed.emit(result)
                    from pcb_studio.infrastructure.cnc.grbl_jog import envelope_from_home
                    try:
                        envelope=envelope_from_home(session.settings,result.status.mpos)
                    except ValueError as exc:
                        self.log.emit("Jog unavailable: "+str(exc))
                    self.jog_ready.emit(envelope)
                elif isinstance(command,tuple) and command[0]=="supervised_jog":
                    self.probe_result=None
                    if envelope is None:
                        raise ValueError("Jog requires a verified home envelope in this connection")
                    from pcb_studio.infrastructure.cnc.grbl_jog import supervised_jog
                    result=supervised_jog(session,envelope,command[1],authorized=True,
                        abort_requested=lambda:self.jog_abort.is_set() or self.stop_requested.is_set())
                    self.jogged.emit(result)
                elif isinstance(command,tuple) and command[0]=="set_work_zero":
                    self.probe_result=None
                    if envelope is None:
                        raise ValueError("Work zero requires a verified home in this connection")
                    from pcb_studio.infrastructure.cnc.grbl_work_zero import set_work_zero
                    self.zeroed.emit(set_work_zero(session,envelope,command[1],command[2],authorized=True))
                elif isinstance(command,tuple) and command[0]=="supervised_probe":
                    self.probe_result=None
                    if envelope is None:
                        raise ValueError("Probe requires verified home in this connection")
                    from pcb_studio.infrastructure.cnc.grbl_probe import supervised_probe,ProbeAlarm,ProbeResult
                    try:
                        result=supervised_probe(session,envelope,command[1],authorized=True,
                            abort_requested=lambda:self.probe_abort.is_set() or self.stop_requested.is_set())
                    except ProbeAlarm:
                        envelope=None
                        self.jog_ready.emit(None)
                        self.controller_notice.emit((session.notices,session.critical_alarm,False))
                        continue
                    if isinstance(result,ProbeResult):
                        self.probe_result=result
                    self.probed.emit(result)
                elif isinstance(command,tuple) and command[0]=="dry_run_xy":
                    self.probe_result=None
                    from pcb_studio.infrastructure.cnc.grbl_dry_run import run_dry_xy
                    try:
                        result=run_dry_xy(session,envelope,command[1],authorized=True,
                            abort_requested=lambda:self.dry_abort.is_set() or self.stop_requested.is_set(),
                            progress=lambda n,total,r:self.dry_progress.emit((n,total,r)))
                    except Exception as exc:
                        envelope=None
                        self.jog_ready.emit(None)
                        self.dry_rejected.emit(str(exc) or type(exc).__name__)
                        if session.port is None:
                            raise
                        continue
                    self.dry_done.emit(result)
                elif isinstance(command,tuple) and command[0]=="dry_run_preflight":
                    from pcb_studio.infrastructure.cnc.dry_run_preflight import check_live_preflight
                    try:
                        result=check_live_preflight(session,envelope,command[1])
                    except ValueError as exc:
                        if session.port is None:
                            raise
                        envelope=None
                        self.probe_result=None
                        self.jog_ready.emit(None)
                        self.preflight_rejected.emit(str(exc))
                        continue
                    self.preflight_done.emit(result)
                elif isinstance(command,tuple) and command[0]=="autolevel":
                    self.probe_result=None
                    if envelope is None:
                        self.scan_rejected.emit("Verified home required")
                        continue
                    from pcb_studio.infrastructure.cnc.grbl_autolevel import scan_autolevel
                    from pcb_studio.infrastructure.cnc.grbl_probe import ProbeAlarm
                    try:
                        result=scan_autolevel(session,envelope,command[1],authorized=True,
                            abort_requested=lambda:self.scan_abort.is_set() or self.stop_requested.is_set(),
                            progress=lambda s,n,total,r:self.scan_sample.emit((s,n,total,r)),
                            allow_positioning=True,expected_g54=command[2],expected_start=command[3])
                    except ProbeAlarm:
                        envelope=None
                        self.jog_ready.emit(None)
                        self.controller_notice.emit((session.notices,session.critical_alarm,False))
                        continue
                    except ValueError as exc:
                        if session.port is None:
                            raise
                        # Conservative invalidation for any interrupted scan.
                        envelope=None
                        self.jog_ready.emit(None)
                        self.scan_rejected.emit(str(exc))
                        continue
                    self.scan_done.emit(result)
                elif isinstance(command,tuple) and command[0]=="apply_probe_zero":
                    if envelope is None or self.probe_result is None or command[1] is not self.probe_result:
                        raise ValueError("Fresh session probe result required")
                    result=self.probe_result
                    self.probe_result=None
                    from pcb_studio.infrastructure.cnc.grbl_work_zero import apply_probe_zero
                    self.zeroed.emit(apply_probe_zero(session,envelope,result,authorized=True))
                else:
                    session.query(command)
                    if session.latest.status.state!="Idle":
                        envelope=None
                        self.jog_ready.emit(None)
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
        self.setWindowTitle("GRBL USB Monitor — Machine Control / LIVE Autolevel")
        self.resize(820,630)
        self.worker=None
        self.online=False
        self.homing=False
        self.jogging=False
        self.zero_pending=False
        self.probing=False
        self.scanning=False
        self.preflight_pending=False
        self.dry_running=False
        self.dry_plan=None
        self.autolevel_dialog=None
        self.jog_envelope=None
        self.homing_verified=False
        self.last_reading=None
        self.critical_alarm=False
        self.recovering=False
        self.close_pending=False
        self.error=None
        self.settings=None
        self.capacities=None
        self.last_probe=None
        self.arm_after_home=False
        self.input_diagnostics=monitor.InputDiagnostics()
        self.coordinate_tracker=monitor.CoordinateTracker()
        outer=QVBoxLayout(self)
        controls=QWidget()
        layout=QVBoxLayout(controls)
        layout.setContentsMargins(0,0,0,0)
        scroll=QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setWidget(controls)
        outer.addWidget(scroll,3)
        note=QLabel("Session authorization: machine stopped, spindle physically off, other senders closed; "
                    "known working limits, unobstructed travel and emergency stop accessible. Stay at the machine. "
                    "Before Homing remove the probe and clear all axes; before Jog or Probe verify clearance. "
                    "Opening USB may reset the controller. Buttons command physical motion directly. "
                    "USB abort cannot guarantee a physical stop. No firmware settings writes or machining streaming. XY-only dry run is physical motion.")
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
        self.consent=QCheckBox("Authorize machine control for this USB session")
        self.consent.setStyleSheet("QCheckBox { spacing: 8px; } QCheckBox::indicator { width: 20px; height: 20px; border: 2px solid #c0d8ed; background: #293e54; } QCheckBox::indicator:checked { background: #1387d0; border: 3px solid white; }")
        self.consent.toggled.connect(self.refresh)
        self.ports.currentIndexChanged.connect(lambda *_:self.consent.setChecked(False))
        layout.addWidget(self.consent)
        self.state=QLabel("Disconnected")
        layout.addWidget(self.state)
        self.recovery_status=QLabel("Connection does not require manual limit switch activation.")
        self.recovery_status.setWordWrap(True)
        self.recover_button=QPushButton("Reset controller (Ctrl+X)")
        self.recover_button.clicked.connect(self.recover_alarm)
        self.unlock_button=QPushButton("Unlock alarm ($X)")
        self.unlock_button.clicked.connect(self.unlock_alarm)
        recovery_row=QHBoxLayout()
        recovery_row.addWidget(self.recover_button)
        recovery_row.addWidget(self.unlock_button)
        layout.addWidget(self.recovery_status)
        layout.addLayout(recovery_row)
        self.reset_without_status=QCheckBox("No telemetry: machine physically stopped, inputs released")
        self.reset_without_status.toggled.connect(self.refresh)
        layout.addWidget(self.reset_without_status)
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
        self.coordinate_hint=QLabel("Coordinates not yet reported.")
        self.coordinate_hint.setWordWrap(True)
        layout.addWidget(self.coordinate_hint)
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
        row=QHBoxLayout()
        self.home_button=QPushButton("Homing ($H) — physical motion")
        self.home_button.clicked.connect(self.start_home)
        self.abort_home=QPushButton("Abort homing (Ctrl+X)")
        self.abort_home.clicked.connect(self.cancel_home)
        self.home_status=QLabel("Machine reference not established by this session")
        self.home_status.setWordWrap(True)
        for widget in (self.home_button,self.abort_home):
            row.addWidget(widget)
        layout.addLayout(row)
        layout.addWidget(self.home_status)
        jog_row=QHBoxLayout()
        self.jog_step=QComboBox()
        for step in (.1,.5,1.,5.,10.):
            self.jog_step.addItem(f"{step:g} mm",step)
        jog_row.addWidget(QLabel("Jog increment"))
        jog_row.addWidget(self.jog_step)
        self.jog_buttons={}
        for axis in "XYZ":
            for sign in (-1,1):
                button=QPushButton(axis+("+" if sign>0 else "−"))
                button.clicked.connect(lambda checked=False,a=axis,s=sign:self.start_jog(a,s))
                self.jog_buttons[axis,sign]=button
                jog_row.addWidget(button)
        self.abort_jog=QPushButton("Abort jog")
        self.abort_jog.clicked.connect(self.cancel_jog)
        jog_row.addWidget(self.abort_jog)
        layout.addLayout(jog_row)
        self.direct_jog=QCheckBox("Enable Jog — one click per movement")
        self.direct_jog.toggled.connect(self.arm_direct_jog)
        layout.addWidget(self.direct_jog)
        self.jog_status=QLabel("Jog locked until successful homing in this connection.")
        self.jog_status.setWordWrap(True)
        layout.addWidget(self.jog_status)
        zero_row=QHBoxLayout()
        self.zero_buttons={}
        for axes in ("X","Y","Z","XY","XYZ"):
            button=QPushButton("Zero "+axes)
            button.clicked.connect(lambda checked=False,a=axes:self.start_zero(a))
            self.zero_buttons[axes]=button
            zero_row.addWidget(button)
        layout.addWidget(QLabel("Work origin G54 — persistent offset, no motion"))
        layout.addLayout(zero_row)
        self.zero_status=QLabel("G54 zero locked until verified homing.")
        self.zero_status.setWordWrap(True)
        layout.addWidget(self.zero_status)
        probe_row=QHBoxLayout()
        self.probe_method=QComboBox()
        self.probe_method.addItem("Touch plate — FoxAlien", "plate")
        self.probe_method.addItem("Direct PCB contact (0 mm)", "direct")
        method_row=QHBoxLayout()
        method_row.addWidget(QLabel("Probe method"))
        method_row.addWidget(self.probe_method)
        layout.addLayout(method_row)
        self.probe_distance=QComboBox()
        for distance in (.1,.5,1.):
            self.probe_distance.addItem(f"{distance:g} mm",distance)
        self.probe_distance.setCurrentIndex(2)
        self.probe_thickness=QDoubleSpinBox()
        self.probe_thickness.setDecimals(3)
        self.probe_thickness.setRange(0.001,25)
        self.probe_thickness.setValue(15.0)
        self.probe_thickness.setSuffix(" mm")
        self.probe_start=QPushButton("Probe Z — measure only")
        self.probe_start.clicked.connect(self.start_probe)
        self.probe_cancel=QPushButton("Abort probe")
        self.probe_cancel.clicked.connect(self.cancel_probe)
        for widget in (QLabel("Max travel"),self.probe_distance,QLabel("Plate thickness"),
                       self.probe_thickness,self.probe_start,self.probe_cancel):
            probe_row.addWidget(widget)
        layout.addLayout(probe_row)
        self.apply_probe_button=QPushButton("Apply measured Z zero (G54)")
        self.apply_probe_button.clicked.connect(self.start_apply_probe)
        layout.addWidget(self.apply_probe_button)
        self.probe_status=QLabel("Probe locked until P input is observed and released in this session.")
        self.probe_status.setWordWrap(True)
        layout.addWidget(self.probe_status)
        self.probe_gate=QLabel("Probe requires homing and electrical contact test.")
        self.probe_gate.setWordWrap(True)
        layout.addWidget(self.probe_gate)
        self.autolevel_button=QPushButton("Autolevel — LIVE measurement / Scan")
        self.autolevel_button.clicked.connect(self.open_autolevel)
        layout.addWidget(self.autolevel_button)
        self.preflight_button=QPushButton("Dry-run preflight — read only")
        self.preflight_button.clicked.connect(self.open_preflight)
        self.preflight_status=QLabel("No preflight checked. No machining streaming.")
        self.preflight_status.setWordWrap(True)
        layout.addWidget(self.preflight_button)
        layout.addWidget(self.preflight_status)
        dry_row=QHBoxLayout()
        self.dry_load=QPushButton("Load XY-only dry-run plan")
        self.dry_load.clicked.connect(self.open_dry_plan)
        self.dry_start=QPushButton("START XY DRY RUN — physical")
        self.dry_start.clicked.connect(self.start_dry_run)
        self.dry_cancel=QPushButton("Abort dry run")
        self.dry_cancel.clicked.connect(self.cancel_dry_run)
        for widget in (self.dry_load,self.dry_start,self.dry_cancel):
            dry_row.addWidget(widget)
        layout.addLayout(dry_row)
        self.dry_summary=QLabel("No XY-only plan loaded.")
        self.dry_summary.setWordWrap(True)
        layout.addWidget(self.dry_summary)
        self.dry_consent=QCheckBox("Spindle physically isolated, probe removed, correct fixture and clear XY travel at this Z; emergency stop accessible")
        self.dry_consent.toggled.connect(self.refresh)
        layout.addWidget(self.dry_consent)
        self.dry_progress=QProgressBar()
        self.dry_progress.setRange(0,1)
        self.dry_progress.setValue(0)
        layout.addWidget(self.dry_progress)
        self.dry_status=QLabel("No dry run executed. Position manually; no automatic approach.")
        self.dry_status.setWordWrap(True)
        layout.addWidget(self.dry_status)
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
        self.console.setMinimumHeight(110)
        outer.addWidget(self.console,1)
        self.jog_step.currentIndexChanged.connect(self.refresh)
        self.probe_method.currentIndexChanged.connect(self.change_probe_method)
        self.probe_thickness.valueChanged.connect(self.invalidate_probe)
        self.plate_thickness=15.0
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
        self.arm_after_home=False
        self.direct_jog.setChecked(False)
        self.last_probe=None
        if self.worker is not None or not self.consent.isChecked() or self.ports.currentData() is None:
            return
        self.settings=self.capacities=self.error=None
        self.homing_verified=False
        self.jog_envelope=None
        self.last_reading=None
        self.critical_alarm=False
        self.recovering=False
        self.recovery_status.setText("Connected status will be checked; no manual limit test required.")
        self.coordinate_tracker.reset()
        self.coordinate_hint.setText("Coordinates not yet reported.")
        self.home_status.setText("Machine reference not established by this session")
        self.zero_status.setText("G54 zero locked until verified homing.")
        self.probe_status.setText("Probe locked until P input is observed and released in this session.")
        self.input_diagnostics.reset()
        self.refresh_inputs()
        self.capacity_label.setText("Reported capacities: unknown (send $I)")
        self.console.clear()
        self.state.setText("Connecting...")
        self.worker=MonitorWorker(self.ports.currentData(),self)
        self.worker.log.connect(self.console.appendPlainText)
        self.worker.reading.connect(self.show_reading)
        self.worker.connected.connect(self.on_connected)
        self.worker.metadata.connect(self.on_metadata)
        self.worker.failed.connect(self.on_failure)
        self.worker.homed.connect(self.on_homed)
        self.worker.jog_ready.connect(self.on_jog_ready)
        self.worker.jogged.connect(self.on_jogged)
        self.worker.zeroed.connect(self.on_zeroed)
        self.worker.probed.connect(self.on_probed)
        self.worker.scan_sample.connect(self.on_scan_sample)
        self.worker.scan_done.connect(self.on_scan_done)
        self.worker.scan_rejected.connect(self.on_scan_rejected)
        self.worker.preflight_done.connect(self.on_preflight_done)
        self.worker.preflight_rejected.connect(self.on_preflight_rejected)
        self.worker.dry_progress.connect(self.on_dry_progress)
        self.worker.dry_done.connect(self.on_dry_done)
        self.worker.dry_rejected.connect(self.on_dry_rejected)
        self.worker.controller_notice.connect(self.on_controller_notice)
        self.worker.finished.connect(self.on_finished)
        self.refresh()
        self.worker.start()

    def on_connected(self):
        if self.worker is not None and not self.worker.stop_requested.is_set():
            self.online=True
            self.state.setText("USB open — critical alarm" if self.critical_alarm else "Connected — supervised motion only")
            self.refresh()

    def on_controller_notice(self,data):
        self.clear_dry_consent()
        if self.dry_running:
            self.dry_running=False
            self.dry_status.setText("Dry run interrupted; verify physical stop. No automatic resume.")
        if self.preflight_pending:
            self.preflight_pending=False
            self.preflight_status.setText("Preflight interrupted; no motion authorization.")
        if self.scanning:
            self.scanning=False
            if self.autolevel_dialog is not None:
                self.autolevel_dialog.fail_scan("Controller event or session failure; map incomplete.")
        self.arm_after_home=False
        self.direct_jog.setChecked(False)
        self.last_probe=None
        notices,critical,has_status=data
        self.critical_alarm=critical
        self.recovering=False
        self.homing=self.jogging=self.probing=self.zero_pending=False
        self.homing_verified=False
        self.jog_envelope=None
        self.last_reading=None
        self.capacities=self.settings=None
        self.coordinate_tracker.reset()
        self.input_diagnostics.reset()
        self.refresh_inputs()
        for label in self.values.values():
            label.setText("—")
        self.raw.clear()
        self.capacity_label.setText("Reported capacities invalidated; re-read after recovery.")
        self.coordinate_hint.setText("Reference invalidated; perform homing before motion.")
        self.home_status.setText("Reference invalidated by controller event.")
        self.zero_status.setText("Stored G54 not verified in current controller state.")
        self.probe_status.setText("No current probe verification.")
        if "ALARM:4" in notices:
            self.probe_status.setText("ALARM:4 — probe initial state incorrect. Verify wiring and release input; no automatic reset.")
        elif "ALARM:5" in notices:
            self.probe_status.setText("ALARM:5 — no contact within travel. No automatic reset; reference invalidated.")
        self.telemetry.setText("Waiting for current controller status")
        if notices:
            self.recovery_status.setText("Controller event: "+" | ".join(notices))
        elif critical:
            self.recovery_status.setText("Critical alarm: release inputs and use explicit reset if needed.")
        else:
            self.recovery_status.setText("Waiting for status; no automatic reset or reconnect.")
        self.state.setText("USB open — critical alarm" if critical else "USB open — reference invalidated")
        self.refresh()

    def recover_alarm(self):
        if not self.recover_button.isEnabled() or self.worker is None:
            return
        self.console.appendPlainText("Reset requested; reference invalidated. New homing required.")
        if not self.worker.request_recovery():
            self.recovery_status.setText("Queue busy; reset not sent.")
            return
        self.recovering=True
        self.reset_without_status.setChecked(False)
        self.direct_jog.setChecked(False)
        self.refresh()

    def unlock_alarm(self):
        if not self.unlock_button.isEnabled() or self.worker is None:
            return
        self.console.appendPlainText("Unlock requested; new homing required before movement.")
        if not self.worker.request_recovery("unlock_alarm"):
            self.recovery_status.setText("Queue busy; unlock not sent.")
            return
        self.recovering=True
        self.direct_jog.setChecked(False)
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
        self.last_reading=r
        s=r.status
        if self.last_probe is not None:
            from pcb_studio.infrastructure.cnc.grbl_jog import close_enough
            if s.state!="Idle" or not close_enough(s.mpos,self.last_probe.reading.status.mpos,.001):
                self.last_probe=None
                self.probe_status.setText("Previous measurement invalidated by position or state change.")
        if not self.critical_alarm:
            self.state.setText("Connected — supervised motion only")
        if self.homing_verified and s.state!="Idle" and not self.jogging:
            self.homing_verified=False
            self.home_status.setText("Reference no longer confirmed by current state")
            self.jog_envelope=None
        display=self.coordinate_tracker.update(s)
        for name,coords in (("MPos",display.mpos),("WPos",display.wpos),("WCO",display.wco)):
            for i,axis in enumerate("XYZ"):
                self.values[name,axis].setText("—" if coords is None else f"{coords[i]:.3f}")
        hints=[]
        if display.wco_cached:
            hints.append("WCO: last reported offset")
        if display.mpos_derived:
            hints.append("MPos: calculated")
        if display.wpos_derived:
            hints.append("WPos: calculated")
        self.coordinate_hint.setText(" | ".join(hints)+
            " — display only; not motion authorization." if hints else "Coordinates as reported; unavailable fields shown as —.")
        def val(x):
            return "—" if x is None else str(x)
        self.telemetry.setText(f"State: {s.state} | Planner free: {val(r.planner_free)} | RX free: {val(r.rx_free)} | "
                               f"Feed: {val(r.feed)} | RPM: {val(r.rpm)} | Pins: {val(r.pins)}")
        self.raw.setText(s.raw)
        previous=self.input_diagnostics.state("P")
        self.input_diagnostics.update(r)
        current=self.input_diagnostics.state("P")
        if current!=previous and current in ("active","not active"):
            self.console.appendPlainText("Probe input: "+current+" | "+s.raw)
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
                                "Manual limit tests are optional in Alarm only; do not press limits in Idle. "
                                "Sampled diagnostics only; not a motion safety interlock.")

    def start_home(self):
        if not self.home_button.isEnabled() or self.worker is None:
            return
        self.console.appendPlainText("Homing requested — session authorized; clear all axes and remove probe.")
        if not self.worker.request_home():
            self.console.appendPlainText("Query queue busy; homing not requested")
            return
        self.direct_jog.setChecked(False)
        self.last_probe=None
        self.homing=True
        self.jog_envelope=None
        self.homing_verified=False
        self.coordinate_tracker.reset()
        self.home_status.setText("Homing preflight / awaiting controller completion; status polling suspended")
        self.refresh()

    def cancel_home(self):
        if self.homing and self.worker is not None:
            self.worker.home_abort.set()
            self.home_status.setText("Abort requested — use physical emergency stop if needed")
            self.abort_home.setEnabled(False)

    def on_homed(self,result):
        self.homing=False
        self.homing_verified=True
        self.home_status.setText("Homing acknowledged; Idle machine position reported. Not a machining approval.")
        self.show_reading(result)

    def on_jog_ready(self,envelope):
        self.jog_envelope=envelope if self.homing_verified else None
        self.arm_after_home=self.jog_envelope is not None
        self.refresh()

    def arm_direct_jog(self,enabled):
        if enabled and (not self.homing_verified or not self.direct_jog.isEnabled()):
            self.direct_jog.blockSignals(True)
            self.direct_jog.setChecked(False)
            self.direct_jog.blockSignals(False)
        self.refresh()

    def start_jog(self,axis,sign):
        if not self.jog_buttons[axis,sign].isEnabled():
            return
        from pcb_studio.infrastructure.cnc.grbl_jog import make_preview
        try:
            preview=make_preview(self.jog_envelope,self.last_reading.status.mpos,
                                 axis,sign*self.jog_step.currentData())
        except ValueError as exc:
            self.jog_status.setText(str(exc))
            return
        if not self.direct_jog.isChecked():
            self.jog_status.setText("Enable Jog once to use the axis buttons.")
            return
        if not self.jog_buttons[axis,sign].isEnabled():
            return
        if not self.worker.request_jog(preview):
            self.jog_status.setText("Query queue busy; jog not sent")
            return
        self.last_probe=None
        self.jogging=True
        self.jog_status.setText("Jog pending; waiting for acknowledgement and confirmed Idle target.")
        self.refresh()

    def cancel_jog(self):
        if self.jogging and self.worker is not None:
            self.worker.jog_abort.set()
            self.jog_status.setText("Abort requested — physical stop not confirmed.")
            self.abort_jog.setEnabled(False)

    def on_jogged(self,result):
        self.jogging=False
        self.show_reading(result)
        self.jog_status.setText("Jog acknowledged and target confirmed by Idle status.")

    def start_zero(self,axes):
        if not self.zero_buttons[axes].isEnabled():
            return
        position=self.last_reading.status.mpos
        self.console.appendPlainText(f"G54 write: zero {axes} at {position}; no motion.")
        if not self.worker.request_zero(axes,position):
            self.zero_status.setText("Queue busy; no zero update requested.")
            return
        self.last_probe=None
        self.zero_pending=True
        self.coordinate_tracker.reset()
        for name in ("WPos","WCO"):
            for axis in "XYZ":
                self.values[name,axis].setText("—")
        self.zero_status.setText("Writing and verifying G54; wait for readback.")
        self.refresh()

    def on_zeroed(self,result):
        self.zero_pending=False
        self.coordinate_tracker.reset()
        self.show_reading(result.reading)
        self.zero_status.setText(f"G54 verified by readback: {result.g54}; WPos: {result.wpos}.")
        if self.probe_status.text().startswith("Applying measured Z"):
            self.probe_status.setText(f"Measured Z zero applied and verified: G54 Z={result.g54[2]:.3f} mm. No motion.")
        # Display cache only, sourced from verified G54 with zero G92/TLO.
        self.coordinate_tracker.wco=result.g54
        self.show_reading(result.reading)

    def invalidate_probe(self,*_):
        if self.last_probe is not None:
            self.last_probe=None
            self.probe_status.setText("Previous probe result invalidated; measure again before applying zero.")
        self.refresh()

    def change_probe_method(self,*_):
        self.probe_thickness.blockSignals(True)
        if self.probe_method.currentData()=="direct":
            self.plate_thickness=self.probe_thickness.value()
            self.probe_thickness.setRange(0,0)
        else:
            self.probe_thickness.setRange(.001,25)
            self.probe_thickness.setValue(self.plate_thickness)
        self.probe_thickness.blockSignals(False)
        self.invalidate_probe()

    def start_apply_probe(self):
        if not self.apply_probe_button.isEnabled() or self.last_probe is None:
            return
        result=self.last_probe
        self.console.appendPlainText(f"Apply measured G54 Z={result.surface_z:.3f} mm; {result.method}; no motion.")
        if not self.worker.request_apply_probe(result):
            self.probe_status.setText("Queue busy; zero not written.")
            return
        self.last_probe=None
        self.zero_pending=True
        self.coordinate_tracker.reset()
        for name in ("WPos","WCO"):
            for axis in "XYZ":
                self.values[name,axis].setText("—")
        self.probe_status.setText("Applying measured Z zero; verify G54 readback.")
        self.refresh()

    def start_probe(self):
        if not self.probe_start.isEnabled():
            return
        from pcb_studio.infrastructure.cnc.grbl_probe import plan_probe
        try:
            plan=plan_probe(self.jog_envelope,self.last_reading.status.mpos,
                            self.probe_distance.currentData(),self.probe_thickness.value())
        except ValueError as exc:
            self.probe_status.setText(str(exc))
            return
        self.console.appendPlainText(f"Probe Z travel {plan.start[2]-plan.target[2]:.3f} mm at 10 mm/min.")
        if not self.worker.request_probe(plan):
            self.probe_status.setText("Queue busy; probe not sent.")
            return
        self.last_probe=None
        self.probing=True
        self.console.appendPlainText(f"Probe method: {self.probe_method.currentText()} | compensation {plan.thickness_mm:.3f} mm")
        self.probe_status.setText("Probing / verifying contact / retracting. No G54 write.")
        self.refresh()

    def cancel_probe(self):
        if self.probing and self.worker is not None:
            self.worker.probe_abort.set()
            self.probe_status.setText("Abort requested — physical stop not confirmed.")
            self.probe_cancel.setEnabled(False)

    def on_probed(self,result):
        self.probing=False
        self.last_probe=None
        self.show_reading(result.reading)
        from pcb_studio.infrastructure.cnc.grbl_probe import NoContact
        if isinstance(result,NoContact):
            self.probe_status.setText(f"No contact within selected travel. Z stopped at {result.endpoint[2]:.3f} mm. "
                                      "No retract or G54 write. Check clearance and wiring before repositioning.")
            return
        self.last_probe=result
        self.probe_status.setText(f"{result.method}: contact MPos Z={result.contact[2]:.3f} mm; compensation {result.thickness_mm:.3f} mm; "
                                  f"surface MPos Z={result.surface_z:.3f} mm; surface WPos Z={result.surface_z-result.g54_before[2]:.3f} mm. Returned to start. G54 unchanged.")
        self.refresh()

    def clear_dry_consent(self):
        self.dry_consent.blockSignals(True)
        self.dry_consent.setChecked(False)
        self.dry_consent.blockSignals(False)

    def open_dry_plan(self):
        if not self.dry_load.isEnabled():
            return
        from pcb_studio.infrastructure.cnc.dry_run_plan import load_plan
        filename,_=QFileDialog.getOpenFileName(self,"Open XY-only dry-run plan","","JSON (*.json)")
        if not filename:
            return
        self.dry_plan=None
        self.clear_dry_consent()
        self.dry_summary.setText("No valid XY-only plan loaded.")
        self.dry_progress.setRange(0,1)
        self.dry_progress.setValue(0)
        try:
            plan=load_plan(filename)
            if plan.request.synthetic:
                raise ValueError("Synthetic demo plan is offline only")
        except (ValueError,OSError) as exc:
            self.dry_status.setText("Plan rejected: "+str(exc))
            self.refresh()
            return
        self.set_dry_plan(plan)

    def set_dry_plan(self,plan):
        if self.dry_running:
            return
        from pcb_studio.infrastructure.cnc.dry_run_plan import DryRunPlan
        if not isinstance(plan,DryRunPlan) or plan.request.synthetic:
            raise ValueError("Non-synthetic XY-only plan required")
        self.dry_plan=plan
        self.clear_dry_consent()
        self.dry_summary.setText(f"Work start XYZ {plan.request.start} mm | "
            f"{len(plan.points)} segments | {plan.distance:.2f} mm | F{plan.feed:g} mm/min | "
            f"G54 {plan.request.g54} mm. Verify source, board face and actual clearance.")
        self.dry_progress.setRange(0,len(plan.points))
        self.dry_progress.setValue(0)
        self.dry_status.setText("Manually jog to the listed start XYZ. No Z motion or spindle commands will be sent.")
        self.refresh()

    def start_dry_run(self):
        if not self.dry_start.isEnabled() or self.worker is None or self.dry_plan is None or not self.dry_consent.isChecked():
            return
        if not self.worker.request_dry_run(self.dry_plan):
            self.dry_status.setText("Queue busy; no dry run requested.")
            self.clear_dry_consent()
            self.refresh()
            return
        self.dry_running=True
        self.last_probe=None
        self.clear_dry_consent()
        self.dry_progress.setValue(0)
        self.dry_status.setText("Fresh preflight pending; then supervised XY-only motion. Stay at machine.")
        self.refresh()

    def cancel_dry_run(self):
        if self.dry_running and self.worker is not None:
            self.worker.dry_abort.set()
            self.dry_status.setText("Abort requested — physical stop not confirmed.")
            self.refresh()

    def on_dry_progress(self,data):
        if not self.dry_running:
            return
        n,total,r=data
        self.dry_progress.setValue(n)
        self.show_reading(r)
        if not self.worker.dry_abort.is_set():
            self.dry_status.setText(f"Verified Idle endpoints: {n}/{total} | MPos {r.status.mpos}")

    def on_dry_done(self,result):
        self.dry_running=False
        self.clear_dry_consent()
        self.dry_progress.setValue(result.completed)
        self.show_reading(result.reading)
        self.dry_status.setText(f"XY dry run complete: {result.completed}/{result.total} endpoints verified; "
            "Idle, constant Z and G54 confirmed. No cutting approval.")
        self.refresh()

    def on_dry_rejected(self,message):
        self.dry_running=False
        self.clear_dry_consent()
        self.homing_verified=False
        self.jog_envelope=None
        self.home_status.setText("Dry run interrupted; verify physical stop and home again.")
        self.dry_status.setText("Dry run stopped/rejected: "+message+" | No automatic resume; physical stop not guaranteed.")
        self.refresh()

    def open_preflight(self):
        if not self.preflight_button.isEnabled():
            return
        from pcb_studio.infrastructure.cnc.dry_run_preflight import load_request
        filename,_=QFileDialog.getOpenFileName(self,"Open read-only preflight request","","JSON (*.json)")
        if not filename:
            return
        try:
            request=load_request(filename)
        except (ValueError,OSError) as exc:
            self.preflight_status.setText("Request rejected: "+str(exc))
            return
        if not self.preflight_button.isEnabled() or self.worker is None:
            return
        if self.worker.request_preflight(request):
            self.preflight_pending=True
            self.preflight_status.setText("Checking live settings, offsets, buffers and start position — no motion.")
            self.refresh()
        else:
            self.preflight_status.setText("Query queue busy.")

    def on_preflight_done(self,result):
        self.preflight_pending=False
        self.show_reading(result.reading)
        self.preflight_status.setText(f"Read-only check passed at query time | MPos {result.actual_machine} | "
            f"Bounds {result.bounds_machine} | Planner/RX {result.capacities}. "
            "Not a motion authorization. Map/fixture/tool and physical spindle isolation require operator verification.")
        self.refresh()

    def on_preflight_rejected(self,message):
        self.preflight_pending=False
        self.preflight_status.setText("Preflight rejected: "+message+" | No motion sent.")
        self.refresh()

    def open_autolevel(self):
        if not self.autolevel_button.isEnabled():
            return
        from pcb_studio.presentation.autolevel_dialog import LiveAutolevelDialog
        dialog=LiveAutolevelDialog(self)
        self.autolevel_dialog=dialog
        try:
            dialog.exec()
        finally:
            self.autolevel_dialog=None
            dialog.deleteLater()

    def on_scan_sample(self,data):
        if self.scanning and self.autolevel_dialog is not None:
            sample,n,total,r=data
            self.show_reading(r)
            self.autolevel_dialog.record_sample(sample,n,total)

    def on_scan_done(self,outcome):
        self.scanning=False
        self.show_reading(outcome.reading)
        if self.autolevel_dialog is not None:
            self.autolevel_dialog.finish_scan(outcome)
        self.refresh()

    def on_scan_rejected(self,message):
        self.scanning=False
        self.homing_verified=False
        self.jog_envelope=None
        self.home_status.setText("Scan interrupted; new homing required.")
        if self.autolevel_dialog is not None:
            self.autolevel_dialog.fail_scan(message)
        self.refresh()

    def send_query(self):
        if self.online and not self.homing and not self.jogging and not self.zero_pending and not self.probing and not self.scanning and not self.preflight_pending and not self.dry_running and self.worker is not None:
            if not self.worker.request(self.command.currentText()):
                self.console.appendPlainText("Query queue busy")

    def disconnect_port(self):
        if self.homing or self.jogging or self.zero_pending or self.probing or self.recovering or self.scanning or self.preflight_pending or self.dry_running:
            return
        if self.worker is not None:
            self.online=False
            self.state.setText("Disconnecting...")
            self.coordinate_tracker.reset()
            self.coordinate_hint.setText("Coordinates unavailable during disconnect.")
            for label in self.values.values():
                label.setText("—")
            self.input_diagnostics.reset()
            self.refresh_inputs()
            self.worker.stop()
            self.refresh()

    def on_failure(self,message):
        self.clear_dry_consent()
        if self.dry_running:
            self.dry_running=False
            self.dry_status.setText("Dry run interrupted; verify physical stop. No automatic resume.")
        if self.preflight_pending:
            self.preflight_pending=False
            self.preflight_status.setText("Preflight interrupted; no motion authorization.")
        if self.scanning:
            self.scanning=False
            if self.autolevel_dialog is not None:
                self.autolevel_dialog.fail_scan(message+"; map incomplete.")
        self.arm_after_home=False
        self.direct_jog.setChecked(False)
        self.last_probe=None
        self.error=message
        self.recovering=False
        self.critical_alarm=False
        self.zero_status.setText("Session failed; verify stored G54 before reuse.")
        self.probe_status.setText("No verified probe result after session failure.")
        self.coordinate_tracker.reset()
        self.coordinate_hint.setText("Coordinates unavailable after session failure.")
        for label in self.values.values():
            label.setText("—")
        self.online=False
        self.homing=False
        self.jogging=False
        self.zero_pending=False
        self.probing=False
        self.jog_envelope=None
        self.homing_verified=False
        self.home_status.setText("Reference not established / session failed; verify machine physically")
        self.input_diagnostics.reset()
        self.refresh_inputs()
        self.settings=self.capacities=None
        self.capacity_label.setText("Reported capacities: unknown (session error)")
        self.console.appendPlainText("Session stopped: "+message)
        self.refresh()

    def on_finished(self):
        self.clear_dry_consent()
        if self.dry_running:
            self.dry_running=False
            self.dry_status.setText("Dry run interrupted; verify physical stop. No automatic resume.")
        if self.preflight_pending:
            self.preflight_pending=False
            self.preflight_status.setText("Preflight interrupted; no motion authorization.")
        if self.scanning:
            self.scanning=False
            if self.autolevel_dialog is not None:
                self.autolevel_dialog.fail_scan("Controller event or session failure; map incomplete.")
        self.arm_after_home=False
        self.direct_jog.setChecked(False)
        self.last_probe=None
        worker=self.worker
        self.worker=None
        self.online=False
        self.consent.setChecked(False)
        self.recovering=False
        self.critical_alarm=False
        self.homing=False
        self.jogging=False
        self.zero_pending=False
        self.probing=False
        self.jog_envelope=None
        self.homing_verified=False
        self.home_status.setText("Machine reference not established by this session")
        self.state.setText("Disconnected"+(" — session error" if self.error else ""))
        if not self.error:
            self.zero_status.setText("G54 stored in controller; no current verification.")
            self.probe_status.setText("Disconnected; no current probe verification.")
        for label in self.values.values():
            label.setText("—")
        self.telemetry.setText("No current status")
        self.coordinate_tracker.reset()
        self.coordinate_hint.setText("Coordinates not yet reported.")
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
        motion=self.homing or self.jogging or self.zero_pending or self.probing or self.recovering or self.scanning or self.preflight_pending or self.dry_running
        self.connect_button.setEnabled(idle and self.consent.isChecked() and self.ports.currentData() is not None)
        self.disconnect_button.setEnabled(not idle and not motion and not self.worker.stop_requested.is_set())
        for widget in (self.ports,self.scan,self.consent):
            widget.setEnabled(idle)
        self.send.setEnabled(self.online and not motion and not self.critical_alarm and self.last_reading is not None)
        self.command.setEnabled(self.online and not motion and not self.critical_alarm and self.last_reading is not None)
        r=self.last_reading
        ready=(self.consent.isChecked() and self.online and not motion and not self.critical_alarm and r is not None
               and r.status.state in ("Idle","Alarm") and not r.pins
               and r.feed==0 and r.rpm==0)
        stopped_for_recovery=(r is not None and r.status.state in ("Idle","Alarm")
                              and not r.pins and r.feed==0 and r.rpm==0)
        recovery_ready=self.consent.isChecked() and self.online and not motion
        unknown_reset=recovery_ready and r is None
        self.reset_without_status.setVisible(unknown_reset)
        self.reset_without_status.setEnabled(unknown_reset)
        if not unknown_reset and self.reset_without_status.isChecked():
            self.reset_without_status.blockSignals(True)
            self.reset_without_status.setChecked(False)
            self.reset_without_status.blockSignals(False)
        self.recover_button.setEnabled(recovery_ready and
                                       (stopped_for_recovery or (unknown_reset and self.reset_without_status.isChecked())))
        self.recover_button.setToolTip("Reset invalidates position; new homing required. Confirm physical stop before resetting.")
        self.unlock_button.setEnabled(recovery_ready and not self.critical_alarm
                                      and stopped_for_recovery and r.status.state=="Alarm")
        self.unlock_button.setToolTip("Clear noncritical alarm; new homing required before movement.")
        self.home_button.setToolTip("Direct homing: remove probe, clear travel and verify working limit switches before clicking.")
        self.home_button.setEnabled(ready)
        self.abort_home.setEnabled(self.homing and not self.worker.home_abort.is_set())
        from pcb_studio.infrastructure.cnc.grbl_jog import stopped
        jog_ready=(self.consent.isChecked() and self.online and not motion and not self.critical_alarm and self.homing_verified
                   and self.jog_envelope is not None and r is not None
                   and stopped(r,self.capacities))
        self.preflight_button.setEnabled(jog_ready)
        self.dry_load.setEnabled(not motion)
        # Consent is per run, never retained across another operation or loss of readiness.
        start_ok=False
        if jog_ready and self.dry_plan is not None:
            from pcb_studio.infrastructure.cnc.grbl_jog import close_enough
            request=self.dry_plan.request
            target=tuple(a+b for a,b in zip(request.start,request.g54))
            pos=r.status.mpos
            start_ok=(close_enough(pos[:2],target[:2],.025) and abs(pos[2]-target[2])<=.002
                      and self.jog_envelope.minimum_machine_xyz==request.lower)
        if not start_ok:
            self.clear_dry_consent()
        self.dry_consent.setEnabled(start_ok)
        self.dry_start.setEnabled(start_ok and self.dry_consent.isChecked())
        self.dry_start.setToolTip("Requires verified home, stopped controller, exact planned start and explicit physical clearance confirmation. Fresh preflight repeats before motion.")
        self.dry_cancel.setEnabled(self.dry_running and self.worker is not None and not self.worker.dry_abort.is_set())
        self.jog_step.setEnabled(jog_ready)
        self.direct_jog.setEnabled(jog_ready)
        if jog_ready and self.arm_after_home:
            self.arm_after_home=False
            self.direct_jog.blockSignals(True)
            self.direct_jog.setChecked(True)
            self.direct_jog.blockSignals(False)
        if (not self.online or not self.homing_verified or self.critical_alarm) and self.direct_jog.isChecked():
            self.direct_jog.blockSignals(True)
            self.direct_jog.setChecked(False)
            self.direct_jog.blockSignals(False)
        probe_ready=jog_ready and self.input_diagnostics.completed("P") and self.input_diagnostics.state("P")=="not active"
        self.probe_start.setEnabled(probe_ready)
        self.autolevel_button.setEnabled(probe_ready and self.probe_method.currentData()=="direct")
        self.autolevel_button.setToolTip("Physical scan: home, select Direct PCB contact, verify probe input, release and start. No manual limit test required.")
        if self.autolevel_dialog is not None:
            self.autolevel_dialog.refresh_live()
        self.probe_distance.setEnabled(jog_ready)
        self.probe_method.setEnabled(jog_ready)
        self.probe_thickness.setEnabled(jog_ready and self.probe_method.currentData()=="plate")
        self.apply_probe_button.setEnabled(probe_ready and self.last_probe is not None)
        if not self.online:
            hint="Connect to controller."
        elif motion:
            hint="Operation pending."
        elif not self.homing_verified:
            hint="Perform homing with the probe removed."
        elif not jog_ready:
            hint="Requires Idle, released inputs and empty buffers."
        elif not self.input_diagnostics.completed("P"):
            hint="With spindle isolated and machine stopped, close probe circuit for 2–3 seconds, then release. Look for Pn:P."
        elif not probe_ready:
            hint="Release probe input."
        else:
            hint="Ready: check actual gap is smaller than max travel; no contact will stop at the selected endpoint."
        self.probe_gate.setText(hint)
        self.probe_start.setToolTip(hint)
        self.probe_cancel.setEnabled(self.probing and self.worker is not None and not self.worker.probe_abort.is_set())
        for button in self.zero_buttons.values():
            button.setEnabled(jog_ready)
        from pcb_studio.infrastructure.cnc.grbl_jog import make_preview
        for (axis,sign),button in self.jog_buttons.items():
            allowed=jog_ready and self.direct_jog.isChecked()
            hint="Enable Jog; verified home and stopped telemetry required"
            if allowed:
                try:
                    make_preview(self.jog_envelope,r.status.mpos,axis,sign*self.jog_step.currentData())
                    hint="One confirmed incremental move"
                except ValueError as exc:
                    allowed=False
                    hint=str(exc)
            button.setEnabled(allowed)
            button.setToolTip(hint)
        self.abort_jog.setEnabled(self.jogging and self.worker is not None and not self.worker.jog_abort.is_set())
        if not motion and not jog_ready:
            self.jog_status.setText("Jog locked: requires verified home, stopped telemetry and known empty buffers.")
        elif jog_ready and self.jog_status.text().startswith("Jog locked"):
            self.jog_status.setText("Jog ready. Fine XY/Z 60/30; coarse 300/120 mm/min (limited by profile).")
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
        if self.homing or self.jogging or self.zero_pending or self.probing or self.recovering or self.scanning or self.preflight_pending or self.dry_running:
            self.console.appendPlainText("Motion pending; abort or wait for controller completion before closing.")
            return
        if self.worker is not None:
            self.close_pending=True
            self.disconnect_port()
            return
        super().done(result)

    def closeEvent(self,event):
        if self.homing or self.jogging or self.zero_pending or self.probing or self.recovering or self.scanning or self.preflight_pending or self.dry_running:
            self.console.appendPlainText("Motion pending; abort or wait for controller completion before closing.")
            event.ignore()
            return
        if self.worker is not None:
            self.close_pending=True
            self.disconnect_port()
            event.ignore()
        else:
            super().closeEvent(event)
