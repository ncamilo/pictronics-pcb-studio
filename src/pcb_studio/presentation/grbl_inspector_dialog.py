"""Explicit one-shot physical serial inspection; no command console."""
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QLabel,QComboBox,
    QCheckBox,QPushButton,QPlainTextEdit)
from pcb_studio.presentation.task_worker import TaskWorker
from pcb_studio.infrastructure.cnc import grbl_inspector as driver


class GrblInspectorDialog(QDialog):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setWindowTitle("GRBL USB Inspector — queries only")
        self.resize(760,580)
        self.worker=None
        self.inspection=None
        layout=QVBoxLayout(self)
        note=QLabel("Opening a USB serial port can reset the controller through DTR/RTS. "
                    "Never inspect while machining, jogging, or another sender is connected. "
                    "No movement, reset command, unlock or firmware writes are available here.")
        note.setWordWrap(True)
        layout.addWidget(note)
        row=QHBoxLayout()
        self.ports=QComboBox()
        self.refresh_ports=QPushButton("Refresh ports")
        self.refresh_ports.clicked.connect(self.scan_ports)
        row.addWidget(self.ports,1)
        row.addWidget(self.refresh_ports)
        layout.addLayout(row)
        self.confirm=QCheckBox("Machine stopped, spindle off, other sender closed; allow opening selected USB port")
        self.confirm.setStyleSheet("""
            QCheckBox { color: #f0f5ff; spacing: 9px; padding: 5px; }
            QCheckBox::indicator { width: 20px; height: 20px; border: 2px solid #c0d8ed;
                                  border-radius: 4px; background: #293e54; }
            QCheckBox::indicator:checked { background: #1387d0; border: 3px solid #ffffff; }
            QCheckBox::indicator:disabled { border-color: #718196; }
        """)
        layout.addWidget(self.confirm)
        self.confirm.toggled.connect(self.update_controls)
        self.ports.currentIndexChanged.connect(self.selection_changed)
        row=QHBoxLayout()
        self.status=QPushButton("Read status (?)")
        self.full=QPushButton("Read GRBL configuration")
        self.identify=QPushButton("Read firmware ($I)")
        self.identify.clicked.connect(lambda:self.start(True,identify_only=True))
        self.status.clicked.connect(lambda:self.start(False))
        self.full.clicked.connect(lambda:self.start(True))
        self.use=QPushButton("Use settings in Machine Profile")
        self.use.clicked.connect(self.accept)
        self.close_button=QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        for widget in (self.status,self.identify,self.full,self.use,self.close_button):
            row.addWidget(widget)
        layout.addLayout(row)
        self.result=QPlainTextEdit()
        self.result.setReadOnly(True)
        layout.addWidget(self.result,1)
        self.scan_ports()

    def selection_changed(self,*_):
        self.inspection=None
        self.confirm.setChecked(False)
        self.update_controls()

    def scan_ports(self):
        if self.worker is not None:
            return
        self.ports.clear()
        self.inspection=None
        self.confirm.setChecked(False)
        try:
            for port in driver.list_ports():
                self.ports.addItem(f"{port.device} — {port.description}",port.device)
            self.result.setPlainText("Select the correct port. No connection opened.")
        except (ValueError,OSError) as exc:
            self.result.setPlainText(str(exc))
        self.update_controls()

    def update_controls(self,*_):
        idle=self.worker is None
        ready=idle and self.ports.currentData() is not None and self.confirm.isChecked()
        self.status.setEnabled(ready)
        self.full.setEnabled(ready)
        self.identify.setEnabled(ready)
        self.use.setEnabled(idle and self.inspection is not None and bool(self.inspection.settings)
                            and not self.inspection.profile_warning)
        for widget in (self.ports,self.refresh_ports,self.confirm,self.close_button):
            widget.setEnabled(idle)

    def start(self,full,*,identify_only=False):
        if self.worker is not None or not self.confirm.isChecked() or self.ports.currentData() is None:
            return False
        device=self.ports.currentData()
        self.inspection=None
        self.confirm.setChecked(False)
        self.result.clear()
        options={"identify_only":True} if identify_only else {}
        self.worker=TaskWorker(lambda report:driver.inspect_controller(device,full=full,progress=report,**options),self)
        self.worker.progress.connect(self.result.appendPlainText)
        self.worker.finished.connect(self.finish)
        self.update_controls()
        self.worker.start()
        return True

    def finish(self):
        worker=self.worker
        self.worker=None
        if worker.error:
            self.result.appendPlainText("Inspection failed; port closed: "+worker.error)
        else:
            self.inspection=worker.result
            s=self.inspection
            self.result.setPlainText("\n".join((f"Port: {s.port} | Closed after inspection",
                "Raw controller status (units depend on firmware report settings):",s.status.raw,
                *s.build,s.settings,*s.offsets,*s.modal,s.profile_warning,
                "No machine motion or settings changes requested. No machining approval.")))
        worker.deleteLater()
        self.update_controls()

    def done(self,result):
        if self.worker is None:
            super().done(result)
