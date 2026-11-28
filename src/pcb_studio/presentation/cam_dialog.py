"""Explicit nominal geometry settings, not physical cutting parameters."""
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QFormLayout,QLabel,QComboBox,
    QDoubleSpinBox,QSpinBox,QLineEdit,QDialogButtonBox,QPushButton,QHBoxLayout)


class CamDialog(QDialog):
    def __init__(self,project,parent=None):
        super().__init__(parent)
        self.project=project
        self.setWindowTitle("Plan CAM geometry (offline)")
        layout=QVBoxLayout(self)
        info=QLabel("Illustrative geometry defaults only. Select one side. "
                    "Original XY is preserved; no mirroring, Z, feeds or machine commands.")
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
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Generate preview")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def read_anchors(self):
        return tuple(tuple(float(v.strip()) for v in part.split(","))
                      for part in self.anchors.text().split(";") if part.strip())

    def open_tabs(self):
        try:
            from pcb_studio.presentation.tab_dialog import TabDialog
            dialog=TabDialog(self.project,self.read_anchors(),self.width.value(),
                             self.cutter.value(),self.margin.value(),self)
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
