"""Explicit nominal geometry settings, not physical cutting parameters."""
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QFormLayout,QLabel,QComboBox,
    QDoubleSpinBox,QSpinBox,QLineEdit,QDialogButtonBox,QPushButton,QHBoxLayout)


class CamDialog(QDialog):
    PLAN_BOTH = 2

    def __init__(self,project,parent=None,*,frame=None):
        super().__init__(parent)
        self.project=project
        self.frame=frame
        self.setWindowTitle("Plan CAM geometry (offline)")
        layout=QVBoxLayout(self)
        info=QLabel("Select one copper side for a single-face preview, or plan both faces "
                    "using the double-sided fixture workflow. These are offline geometry settings only.")
        info.setWordWrap(True)
        layout.addWidget(info)
        form=QFormLayout()
        self.side=QComboBox()
        self.side.addItem("Select copper side",None)
        for layer in project.copper:
            self.side.addItem(layer.side.title(),layer.side)
        if len(project.copper)==1:
            self.side.setCurrentIndex(1)
        form.addRow("Copper side",self.side)
        def number(label,value,lo,hi,decimals=3):
            field=QDoubleSpinBox()
            field.setDecimals(decimals)
            field.setRange(lo,hi)
            field.setValue(value)
            form.addRow(label,field)
            return field
        self.diameter=number("Effective isolation diameter (mm)",0.15,0.001,10)
        self.target=number("Target isolation width (mm)",0.15,0.003,10)
        self.mode=QComboBox()
        self.mode.addItem("Fixed passes (boundary clipping)","fixed")
        self.mode.addItem("Adaptive isolation (target width)","adaptive")
        self.mode.addItem("Legacy (strict whole-pass validation)","legacy")
        form.addRow("Isolation mode",self.mode)
        self.mode.setToolTip("Fixed keeps every valid segment; adaptive selects by target coverage. "
                             "Legacy is retained for older project files.")
        self.workers=QComboBox()
        self.workers.addItem("Compatibility (1 worker)",1)
        self.workers.addItem("Balanced (2 workers, experimental)",2)
        self.workers.addItem("High performance (4 workers, experimental)",4)
        self.workers.setToolTip("Only for fixed single-face isolation. Applies to this calculation only; "
                                "cached geometry is reused regardless of worker count.")
        form.addRow("CAM performance",self.workers)
        self.mode.currentIndexChanged.connect(self.update_worker_state)
        self.update_worker_state()
        self.passes=QSpinBox()
        self.passes.setRange(1,100)
        form.addRow("Isolation passes",self.passes)
        self.overlap=number("Overlap (%)",20,0,99.9,1)
        self.cutter=number("Cutout cutter diameter (mm)",1,0.001,10)
        self.margin=number("Assumed stock margin (mm)",3,0.001,100)
        self.anchors=QLineEdit()
        self.anchors.setPlaceholderText("x,y; x,y (optional, on original outline)")
        tab_row=QHBoxLayout()
        tab_row.addWidget(self.anchors)
        self.pick_tabs=QPushButton("Place tabs...")
        self.pick_tabs.clicked.connect(self.open_tabs)
        tab_row.addWidget(self.pick_tabs)
        form.addRow("Tab anchors (canonical XY)",tab_row)
        self.width=number("Tab width (mm)",2,0.001,20)
        layout.addLayout(form)
        self.tab_status=QLabel("No anchors = no tabs. For panels, Place tabs presets apply to each board.")
        self.tab_status.setWordWrap(True)
        layout.addWidget(self.tab_status)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        self.generate_button=buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.generate_button.setText("Generate preview")
        self.both_button=buttons.addButton("Plan both faces...",QDialogButtonBox.ButtonRole.ActionRole)
        self.both_button.setAutoDefault(False)
        self.both_button.setVisible({layer.side for layer in project.copper}=={"top","bottom"})
        self.both_button.setEnabled(project.outline is not None)
        self.both_button.clicked.connect(self.plan_both)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.side_status=QLabel()
        self.side_status.setWordWrap(True)
        layout.addWidget(self.side_status)
        self.side.currentIndexChanged.connect(self.update_side_state)
        self.update_side_state()

    def update_worker_state(self,*_):
        fixed=self.mode.currentData()=="fixed"
        if not fixed:
            self.workers.setCurrentIndex(0)
        self.workers.setEnabled(fixed)

    def residual_worker_selection(self):
        return self.workers.currentData() if self.mode.currentData()=="fixed" else 1

    def update_side_state(self,*_):
        valid=self.side.currentData() in {layer.side for layer in self.project.copper}
        valid=valid and self.project.outline is not None
        self.generate_button.setEnabled(valid)
        if self.project.outline is None:
            self.side_status.setText("Board outline required.")
        elif not valid:
            self.side_status.setText("Choose Top or Bottom, or use Plan both faces... for a complete two-sided preview.")
        else:
            self.side_status.setText("Single-face preview in original XY. No automatic mirroring.")

    def accept(self):
        if self.generate_button.isEnabled():
            super().accept()

    def plan_both(self):
        if (self.project.outline is not None
                and {layer.side for layer in self.project.copper}=={"top","bottom"}):
            self.done(self.PLAN_BOTH)

    def read_anchors(self):
        return tuple(tuple(float(v.strip()) for v in part.split(","))
                      for part in self.anchors.text().split(";") if part.strip())

    def open_tabs(self):
        try:
            from pcb_studio.presentation.tab_dialog import TabDialog
            dialog=TabDialog(self.project,self.read_anchors(),self.width.value(),
                             self.cutter.value(),self.margin.value(),self,frame=self.frame)
        except (ValueError,ImportError) as exc:
            self.tab_status.setText(f"Tab editor unavailable: {exc}")
            return
        if dialog.exec()==QDialog.DialogCode.Accepted:
            self.anchors.setText("; ".join(f"{x!r},{y!r}" for x,y in dialog.anchors))
            self.tab_status.setText(f"{len(dialog.anchors)} tabs selected; generate CAM to apply.")

    def selection(self):
        anchors=self.read_anchors()
        return dict(side=self.side.currentData(),diameter=self.diameter.value(),
                    target=self.target.value(),passes=self.passes.value(),isolation_mode=self.mode.currentData(),
                    overlap=self.overlap.value()/100,cutter=self.cutter.value(),
                    stock_margin=self.margin.value(),tab_anchors=anchors,tab_width=self.width.value())
