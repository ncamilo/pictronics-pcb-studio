"""Read-only copied GRBL configuration and offline envelope inspection."""
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QFormLayout,QHBoxLayout,QLabel,
    QLineEdit,QPlainTextEdit,QPushButton,QCheckBox,QDoubleSpinBox)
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
        for button in (self.parse,self.check,close):
            row.addWidget(button)
        layout.addLayout(row)
        self.name.textChanged.connect(self.invalidate)
        self.settings.textChanged.connect(self.invalidate)
        for fields in self.coordinates:
            for field in fields:
                field.valueChanged.connect(self.invalidate_bounds)
        self.confirm.toggled.connect(self.update_check)
        if snapshot:
            self.name.setText(snapshot[0])
            self.settings.setPlainText(snapshot[1])
        self.result.setPlainText("No settings inspected. "+(
            "Verified NC simulation loaded." if simulation else "Load a verified double-sided NC simulation to compare limits."))

    def snapshot(self):
        return self.name.text(),self.settings.toPlainText()

    def invalidate(self,*_):
        self.profile=None
        self.invalidate_bounds()

    def invalidate_bounds(self,*_):
        self.reports=()
        self.confirm.setChecked(False)
        self.result.setPlainText("Inputs changed. Inspect settings and confirm the nominal bounds again.")
        self.update_check()

    def update_check(self,*_):
        self.check.setEnabled(self.profile is not None and self.simulation is not None and self.confirm.isChecked())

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
