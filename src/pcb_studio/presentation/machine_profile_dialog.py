"""Read-only copied GRBL configuration and offline envelope inspection."""
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QFormLayout,QHBoxLayout,QLabel,
    QLineEdit,QPlainTextEdit,QPushButton,QCheckBox,QDoubleSpinBox,QFileDialog)
from pcb_studio.domain.machine_profile import (
    parse_grbl_settings,MachineEnvelope,check_double_simulation)


class MachineProfileDialog(QDialog):
    def __init__(self,simulation=None,parent=None,*,snapshot=None):
        super().__init__(parent)
        self.simulation=simulation
        self.profile=None
        self.reports=()
        self.setWindowTitle("Machine Profile / Limits — OFFLINE ONLY")
        self.resize(820,720)
        layout=QVBoxLayout(self)
        warning=QLabel("Paste a previously captured plain GRBL $$ response. No serial commands are sent. "
                       "Masuter Pro nominal working area: 400 x 400 x 60 mm (manufacturer reference only). "
                       "No physical machine calibration or collision approval.")
        warning.setWordWrap(True)
        layout.addWidget(warning)
        self.workflow_hint=QLabel()
        self.workflow_hint.setWordWrap(True)
        self.workflow_hint.setStyleSheet("QLabel { color: #a9d9ff; padding: 6px; }")
        layout.addWidget(self.workflow_hint)
        form=QFormLayout()
        self.name=QLineEdit("FoxAlien Masuter Pro")
        self.name.setMaxLength(100)
        form.addRow("Machine name",self.name)
        layout.addLayout(form)
        self.settings=QPlainTextEdit()
        self.settings.setPlaceholderText("Paste actual $$ output here (no fabricated defaults)")
        self.settings.setMaximumHeight(180)
        layout.addWidget(self.settings)
        form=QFormLayout()
        self.coordinates=[]
        for label in ("Machine lower XYZ (mm)","Top WCO XYZ (mm)","Bottom WCO XYZ (mm)"):
            row=QHBoxLayout()
            fields=[]
            for axis in "XYZ":
                field=QDoubleSpinBox()
                field.setDecimals(6)
                field.setRange(-100000,100000)
                row.addWidget(QLabel(axis))
                row.addWidget(field)
                fields.append(field)
            self.coordinates.append(fields)
            form.addRow(label,row)
        layout.addLayout(form)
        self.confirm=QCheckBox("Use these explicit nominal machine bounds and both work offsets for offline comparison")
        self.confirm.setEnabled(simulation is not None)
        layout.addWidget(self.confirm)
        self.result=QPlainTextEdit()
        self.result.setReadOnly(True)
        layout.addWidget(self.result,1)
        row=QHBoxLayout()
        self.parse=QPushButton("Inspect settings")
        self.parse.clicked.connect(self.inspect)
        self.check=QPushButton("Check verified NC bounds")
        self.check.clicked.connect(self.check_limits)
        self.check.setEnabled(False)
        close=QPushButton("Close")
        close.clicked.connect(self.accept)
        self.save_profile=QPushButton("Save profile JSON")
        self.load_profile=QPushButton("Open profile JSON")
        self.timing=QPushButton("Estimate motion time")
        self.save_profile.clicked.connect(self.save_profile_dialog)
        self.load_profile.clicked.connect(self.open_profile_dialog)
        self.timing.clicked.connect(self.estimate_time)
        for button in (self.parse,self.check,close):
            row.addWidget(button)
        layout.addLayout(row)
        files=QHBoxLayout()
        for button in (self.save_profile,self.load_profile,self.timing):
            files.addWidget(button)
        layout.addLayout(files)
        self.update_check()
        self.name.textChanged.connect(self.invalidate)
        self.settings.textChanged.connect(self.invalidate)
        for fields in self.coordinates:
            for field in fields:
                field.valueChanged.connect(self.invalidate_bounds)
        self.confirm.toggled.connect(self.update_check)
        if snapshot:
            self.name.setText(snapshot[0])
            self.settings.setPlainText(snapshot[1])
            self.inspect()
        else:
            self.result.setPlainText("No settings inspected. Open a profile JSON or paste settings and inspect.")
        self.update_check()

    def snapshot(self):
        return self.name.text(),self.settings.toPlainText()

    def invalidate(self,*_):
        self.profile=None
        self.invalidate_bounds()

    def invalidate_bounds(self,*_):
        self.reports=()
        self.confirm.setChecked(False)
        self.result.setPlainText("Inputs changed. "+("Confirm the nominal bounds again." if self.profile is not None else "Inspect settings first."))
        self.update_check()

    def update_check(self,*_):
        self.check.setEnabled(self.profile is not None and self.simulation is not None and self.confirm.isChecked())
        self.save_profile.setEnabled(self.profile is not None)
        self.timing.setEnabled(self.profile is not None and self.simulation is not None)
        for fields in self.coordinates:
            for field in fields:
                field.setEnabled(self.simulation is not None)
        profile_ready=self.profile is not None
        if not profile_ready:
            hint="1. Open profile JSON, or paste settings and click Inspect settings."
        elif self.simulation is None:
            hint=("Profile loaded for this session. Close this dialog to continue. "
                  "For live CNC data use GRBL USB Monitor (queries only). "
                  "For offline limits and timing: Double-Sided Setup → Plan Double-Sided CAM → "
                  "Export Double-Sided NC Preview → Load Double-Sided NC Simulation; then reopen this dialog.")
        elif not self.confirm.isChecked():
            hint=("Profile and verified NC loaded. Estimate motion time is available. "
                  "For limit checks enter established machine lower XYZ and both work offsets, then confirm.")
        else:
            hint="Profile and verified NC loaded. Nominal limit check is available; this is not machining approval."
        self.workflow_hint.setText(hint)
        self.check.setToolTip("Requires a valid profile, verified double-sided NC simulation and explicit coordinate confirmation.")
        self.timing.setToolTip("Requires a valid profile and verified double-sided NC simulation; all movements must be retained.")
        self.save_profile.setToolTip("Save the validated settings to a reusable JSON file, without work offsets.")

    def summary(self):
        p=self.profile
        rows=[p.name,"Copied firmware settings (not live or verified on hardware)"]
        for axis,a in zip("XYZ",p.axes):
            rows.append(f"{axis}: {a.steps_per_mm:g} step/mm | {a.max_rate_mm_min:g} mm/min | "
                        f"{a.acceleration_mm_s2:g} mm/s² | {a.travel_mm:g} mm travel")
        rows.append(f"Homing: {p.homing} | Soft limits: {p.soft_limits} | Hard limits: {p.hard_limits}")
        rows.append(f"Homing direction mask: {p.homing_direction_mask} | Spindle: {p.spindle_min_rpm:g}–{p.spindle_max_rpm:g} RPM")
        if p.laser_mode:
            rows.append("WARNING: GRBL laser mode enabled; not a milling approval.")
        return rows

    def inspect(self):
        self.profile=None
        self.reports=()
        try:
            self.profile=parse_grbl_settings(self.settings.toPlainText(),self.name.text())
            self.result.setPlainText("\n".join(self.summary()))
        except ValueError as exc:
            self.result.setPlainText(str(exc))
        self.update_check()

    def check_limits(self):
        if not self.check.isEnabled():
            return
        self.reports=()
        try:
            minimum,top,bottom=(tuple(f.value() for f in fields) for fields in self.coordinates)
            envelope=MachineEnvelope(self.profile,minimum)
            self.reports=check_double_simulation(self.simulation,envelope,top_wco=top,bottom_wco=bottom)
            rows=self.summary()+[f"Nominal machine envelope: {minimum} to {envelope.maximum_machine_xyz}"]
            for report in self.reports:
                rows.append(f"{report.face.upper()} | {report.stage}: "+
                            ("WITHIN NOMINAL ENVELOPE" if report.within_envelope else "OUTSIDE NOMINAL ENVELOPE"))
                rows.extend(report.violations)
            rows.append("Initial approach, inter-stage motion, fixture, tool length, spindle and actual limits NOT validated.")
            self.result.setPlainText("\n".join(rows))
        except ValueError as exc:
            self.result.setPlainText(str(exc))

    def save_to(self,path):
        from pcb_studio.infrastructure.cnc.profile_file import save_profile
        try:
            save_profile(path,self.name.text(),self.settings.toPlainText())
            self.result.setPlainText("Offline machine profile saved. Work offsets are not stored.")
            return True
        except (ValueError,OSError) as exc:
            self.result.setPlainText(str(exc))
            return False

    def load_from(self,path):
        from pcb_studio.infrastructure.cnc.profile_file import load_profile
        try:
            profile,settings=load_profile(path)
        except (ValueError,OSError,RecursionError) as exc:
            self.result.setPlainText(str(exc))
            return False
        self.name.setText(profile.name)
        self.settings.setPlainText(settings)
        # Never transfer a previously confirmed work coordinate system.
        for fields in self.coordinates:
            for field in fields:
                field.setValue(0)
        self.invalidate_bounds()
        self.inspect()
        return True

    def save_profile_dialog(self):
        path,_=QFileDialog.getSaveFileName(self,"Save offline machine profile",
                                         "machine.pcbstudio-machine.json","Machine profile (*.json)")
        if path:
            self.save_to(path)

    def open_profile_dialog(self):
        path,_=QFileDialog.getOpenFileName(self,"Open offline machine profile","","Machine profile (*.json)")
        if path:
            self.load_from(path)

    def estimate_time(self):
        from pcb_studio.domain.motion_timing import estimate_simulation_timing
        if not self.timing.isEnabled():
            return
        try:
            result=estimate_simulation_timing(self.simulation,self.profile)
            self.result.setPlainText("\n".join(self.summary()+[
                f"Segments: {result.segments:,}",
                f"Rate-limited cruise model: {result.cruise_seconds/60:.3f} min",
                f"Full stop at every segment model: {result.stop_to_stop_seconds/60:.3f} min",
                f"Segments capped by axis maximum rate: {result.feed_limited_segments:,}",
                "Illustrative models, not measured duration or guaranteed bounds.",
                "GRBL junction look-ahead, approach, spindle and manual operations excluded."]))
        except ValueError as exc:
            self.result.setPlainText(str(exc))
