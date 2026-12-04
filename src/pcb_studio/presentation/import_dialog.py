"""ZIP-first import workspace with editable layer review and manual fallback."""
from pathlib import Path
from PySide6.QtCore import Qt,QThread,Slot,QUrl
from PySide6.QtGui import QIcon,QDesktopServices
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QFormLayout,QLineEdit,
    QPushButton,QHBoxLayout,QFileDialog,QLabel,QDialogButtonBox,QListWidget,
    QWidget,QTableWidget,QTableWidgetItem,QComboBox,QHeaderView,QScrollArea,QProgressBar)

from pcb_studio.infrastructure.cam.archive_inspector import (
    inspect_archive,reviewed_sources,summarize_generator,ROLES,ACTIVE,
)

from pcb_studio.presentation.task_worker import TaskWorker
from pcb_studio.presentation.cad_identity import cad_identity_pixmap,LOGO_SIZE


class ImportDialog(QDialog):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import PCB Project")
        self.resize(820,500)
        self.setAcceptDrops(True)
        self.rows=()
        self.combos=[]
        self.reviewed=None
        self.scan_error=""
        self._scan_worker=None
        self._close_after_scan=False
        self._cancel_scan=False
        layout=QVBoxLayout(self)
        heading=QLabel("Import PCB Project")
        font=heading.font()
        font.setBold(True)
        font.setPointSize(font.pointSize()+4)
        heading.setFont(font)
        layout.addWidget(heading)
        form=QFormLayout()
        self.name=QLineEdit("Imported PCB")
        form.addRow("Project name",self.name)
        self.archive=QLineEdit()
        self.archive.setReadOnly(True)
        self.archive.setPlaceholderText("Choose or drop a Gerber ZIP")
        browse_zip=self.browse_zip=QPushButton("Browse ZIP")
        browse_zip.clicked.connect(self._choose_archive)
        zip_row=QHBoxLayout()
        zip_row.addWidget(self.archive)
        zip_row.addWidget(browse_zip)
        form.addRow("PCB archive",zip_row)
        layout.addLayout(form)
        self.table=QTableWidget(0,3)
        self.table.setHorizontalHeaderLabels(["File","Layer / function","Recognition"])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1,QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2,QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table,1)
        row=QHBoxLayout()
        self.auto_detect=QPushButton("Auto Detect")
        self.auto_detect.clicked.connect(self._populate)
        self.auto_detect.setEnabled(False)
        row.addWidget(self.auto_detect)
        row.addStretch()
        self.advanced=QPushButton("Advanced import - Individual files")
        self.advanced.setCheckable(True)
        row.addWidget(self.advanced)
        layout.addLayout(row)
        self.manual=QWidget()
        manual_form=QFormLayout(self.manual)
        self.top=self._file_row(manual_form,"Top copper")
        self.bottom=self._file_row(manual_form,"Bottom copper")
        self.outline=self._file_row(manual_form,"Board outline")
        self.drills=QListWidget()
        self.drills.setMaximumHeight(75)
        manual_form.addRow("Drill files",self.drills)
        row=QHBoxLayout()
        add=QPushButton("Add drill files")
        clear=QPushButton("Clear drills")
        add.clicked.connect(self._add_drills)
        clear.clicked.connect(self.drills.clear)
        row.addWidget(add)
        row.addWidget(clear)
        manual_form.addRow(row)
        self.manual_scroll=QScrollArea()
        self.manual_scroll.setWidgetResizable(True)
        self.manual_scroll.setWidget(self.manual)
        self.manual_scroll.setMaximumHeight(170)
        self.manual_scroll.setMinimumHeight(110)
        layout.addWidget(self.manual_scroll)
        self.manual.hide()
        self.manual_scroll.hide()
        self.advanced.toggled.connect(self._toggle_manual)
        self.generator=QLabel("CAD generator: Unknown")
        self.generator.setTextFormat(Qt.TextFormat.PlainText)
        self.generator.setWordWrap(True)
        cad_row=QHBoxLayout()
        self.generator_badge=QPushButton()
        self.generator_badge.setFlat(True)
        self.generator_badge.setFixedSize(LOGO_SIZE)
        self.generator_badge.setIconSize(LOGO_SIZE)
        self.generator_badge.setAccessibleName("CAD source website")
        self.generator_badge.setAutoDefault(False)
        self.generator_badge.setDefault(False)
        self.generator_badge.clicked.connect(self._open_cad_website)
        self._cad_name="Unknown"
        self.generator_badge.hide()
        cad_row.addWidget(self.generator_badge)
        cad_row.addWidget(self.generator,1)
        layout.addLayout(cad_row)
        self.status=QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        scan_row=QHBoxLayout()
        self.scan_progress=QProgressBar()
        self.scan_progress.setRange(0,0)
        self.stop_scan=QPushButton("Cancel scan")
        self.stop_scan.clicked.connect(self.cancel_inspection)
        scan_row.addWidget(self.scan_progress,1)
        scan_row.addWidget(self.stop_scan)
        layout.addLayout(scan_row)
        self.scan_progress.hide()
        self.stop_scan.hide()
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        self.import_button=buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.import_button.setText("Import Project")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.name.textChanged.connect(self._refresh)
        for edit in (self.top,self.bottom,self.outline):
            edit.textChanged.connect(self._refresh)
        self.drills.model().rowsInserted.connect(self._refresh)
        self.drills.model().rowsRemoved.connect(self._refresh)
        self._refresh()

    def _toggle_manual(self,visible):
        self.manual.setVisible(visible)
        self.manual_scroll.setVisible(visible)
        self.advanced.setText("Hide advanced import" if visible else "Advanced import - Individual files")
        if visible:
            available=self.screen().availableGeometry().height() if self.screen() else 650
            self.resize(self.width(),min(max(self.height(),570),max(400,available-64)))

    def _choose_archive(self):
        path,_=QFileDialog.getOpenFileName(self,"PCB archive","","ZIP archives (*.zip)")
        if path:
            self.load_archive(path)

    @property
    def scanning(self):
        return self._scan_worker is not None

    def load_archive(self,path):
        if self.scanning:
            return False
        self._clear_archive()
        self.archive.setText(str(path))
        for edit in (self.top,self.bottom,self.outline):
            edit.clear()
        self.drills.clear()
        self.advanced.setChecked(False)
        self.name.setText(Path(path).stem)
        self._cancel_scan=False
        self._close_after_scan=False
        def inspect(report):
            return inspect_archive(path,progress=report,
                cancelled=QThread.currentThread().isInterruptionRequested)
        worker=TaskWorker(inspect,self)
        self._scan_worker=worker
        worker.progress.connect(self._scan_message,Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self._scan_finished,Qt.ConnectionType.QueuedConnection)
        self._refresh()
        worker.start()
        return True

    @Slot(str)
    def _scan_message(self,message):
        if self.scanning and not self._cancel_scan:
            self.status.setText(message)

    @Slot()
    def cancel_inspection(self):
        if self.scanning:
            self._cancel_scan=True
            self._scan_worker.requestInterruption()
            self.stop_scan.setEnabled(False)
            self.status.setText("Cancelling archive inspection...")

    @Slot()
    def _scan_finished(self):
        worker=self._scan_worker
        if worker is None:
            return
        # QThread.finished may precede thread-local cleanup.
        worker.wait()
        self._scan_worker=None
        cancelled=self._cancel_scan
        close=self._close_after_scan
        self._cancel_scan=self._close_after_scan=False
        self.rows=() if cancelled or worker.error else worker.result
        self.scan_error="Archive inspection cancelled" if cancelled else (worker.error or "")
        worker.deleteLater()
        if close:
            self._refresh()
            super().reject()
        else:
            self._populate()

    def reject(self):
        if self.scanning:
            self._close_after_scan=True
            self.cancel_inspection()
            return
        super().reject()

    def closeEvent(self,event):
        if self.scanning:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

    def _clear_archive(self):
        self.archive.clear()
        self.rows=()
        self.combos=[]
        self.reviewed=None
        self.scan_error=""
        self.table.setRowCount(0)
        self.auto_detect.setEnabled(False)
        self.generator.setText("CAD generator: Unknown")
        self._set_cad_logo("Unknown")

    def _populate(self):
        self.combos=[]
        self.table.setRowCount(0)
        self.table.setRowCount(len(self.rows))
        for i,row in enumerate(self.rows):
            item=QTableWidgetItem(row.name)
            item.setToolTip(row.name)
            self.table.setItem(i,0,item)
            combo=QComboBox()
            for role,label in ROLES:
                combo.addItem(label,role)
                if row.data is None and role in ACTIVE:
                    combo.model().item(combo.count()-1).setEnabled(False)
            combo.setCurrentIndex(combo.findData(row.role))
            self.table.setCellWidget(i,1,combo)
            self.combos.append(combo)
            self.table.setItem(i,2,QTableWidgetItem(row.detail))
            combo.currentIndexChanged.connect(self._refresh)
        detected,version=summarize_generator(self.rows)
        self.generator.setText("CAD generator: "+detected+("  |  Version "+version if version else ""))
        self._set_cad_logo(detected)
        self.auto_detect.setEnabled(bool(self.rows))
        self._refresh()

    def _set_cad_logo(self,name):
        self._cad_name=name
        logo=cad_identity_pixmap(name)
        self.generator_badge.setIcon(QIcon(logo) if not logo.isNull() else QIcon())
        self.generator_badge.setVisible(not logo.isNull())
        self.generator_badge.setToolTip("Visit "+name+" project website")

    def _open_cad_website(self):
        # Fixed official destinations, never URLs supplied by Gerber metadata.
        urls={"KiCad":"https://www.kicad.org/","EasyEDA":"https://easyeda.com/",
              "Altium Designer":"https://www.altium.com/","EAGLE":"https://www.autodesk.com/",
              "Proteus":"https://www.labcenter.com/","OrCAD":"https://www.cadence.com/",
              "Cadence":"https://www.cadence.com/"}
        url=urls.get(self._cad_name)
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _refresh(self,*args):
        if not hasattr(self,"import_button"):
            return
        self.reviewed=None
        scanning=self.scanning
        self.browse_zip.setEnabled(not scanning)
        self.advanced.setEnabled(not scanning)
        self.manual.setEnabled(not scanning)
        self.table.setEnabled(not scanning)
        self.auto_detect.setEnabled(not scanning and bool(self.rows))
        self.scan_progress.setVisible(scanning)
        self.stop_scan.setVisible(scanning)
        self.stop_scan.setEnabled(scanning and not self._cancel_scan)
        if scanning:
            self.import_button.setEnabled(False)
            self.status.setText("Inspecting archive..." if not self._cancel_scan else "Cancelling archive inspection...")
            return
        issue=""
        if self.archive.text():
            if any(e.text().strip() for e in (self.top,self.bottom,self.outline)) or self.drills.count():
                issue="Choose ZIP or individual files, not both"
            elif self.scan_error:
                issue=self.scan_error
            elif not self.rows:
                issue="No files found in archive"
            else:
                roles=[c.currentData() for c in self.combos]
                for i,(row,role) in enumerate(zip(self.rows,roles)):
                    self.table.item(i,2).setText(row.detail if role==row.role else
                        "Manual assignment; original: "+row.detail)
                if "unknown" in roles:
                    issue=f"{roles.count('unknown')} file(s) need classification"
                elif any(roles.count(r)>1 for r in ("top","bottom","outline")):
                    issue="Duplicate main layer assignment"
                elif not any(r in ("top","bottom") for r in roles):
                    issue="Select at least one copper layer"
                elif any(r in ACTIVE and row.data is None for row,r in zip(self.rows,roles)):
                    issue="Non-CAD attachment cannot be imported"
                else:
                    labels=[row.label.lower() for row,r in zip(self.rows,roles) if r in ACTIVE]
                    if len(labels)!=len(set(labels)):
                        issue="Duplicate selected filename"
                    elif len(labels)>128:
                        issue="Too many selected source files"
            self.status.setText(issue or f"{len(self.rows)} files reviewed. Auxiliary layers are excluded from CAM.")
        else:
            issue="" if self.top.text().strip() or self.bottom.text().strip() else "Choose a ZIP or individual copper file"
            self.status.setText(issue or "Manual file assignment")
        self.import_button.setEnabled(not issue and bool(self.name.text().strip()))

    def _file_row(self,form,label):
        edit=QLineEdit()
        browse=QPushButton("Browse")
        def choose():
            path,_=QFileDialog.getOpenFileName(self,label,"","Gerber (*.gbr *.ger *.gtl *.gbl *.gko);;All files (*)")
            if path:
                self._clear_archive()
                edit.setText(path)
        browse.clicked.connect(choose)
        row=QHBoxLayout()
        row.addWidget(edit)
        row.addWidget(browse)
        form.addRow(label,row)
        return edit

    def _add_drills(self):
        paths,_=QFileDialog.getOpenFileNames(self,"Excellon drill files","","Drill files (*.drl *.xln *.exc);;All files (*)")
        if paths:
            self._clear_archive()
        existing={self.drills.item(i).text() for i in range(self.drills.count())}
        for path in paths:
            if path not in existing:
                self.drills.addItem(path)
                existing.add(path)

    def dragEnterEvent(self,event):
        urls=event.mimeData().urls()
        if not self.scanning and len(urls)==1 and urls[0].isLocalFile() and Path(urls[0].toLocalFile()).suffix.lower()==".zip":
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self,event):
        urls=event.mimeData().urls()
        if not self.scanning and len(urls)==1 and urls[0].isLocalFile() and Path(urls[0].toLocalFile()).suffix.lower()==".zip":
            self.load_archive(urls[0].toLocalFile())
            event.acceptProposedAction()
        else:
            event.ignore()

    def accept(self):
        if not self.import_button.isEnabled():
            return
        if self.archive.text():
            try:
                self.reviewed=reviewed_sources(self.rows,[c.currentData() for c in self.combos])
            except (ValueError,TypeError) as exc:
                self.status.setText(str(exc))
                return
        super().accept()

    def selection(self):
        archive=self.archive.text().strip()
        # selection() is also used by callers that do not enter the modal loop.
        snapshot=self.reviewed
        if archive and snapshot is None:
            snapshot=reviewed_sources(self.rows,[c.currentData() for c in self.combos])
        return dict(name=self.name.text().strip(),top=self.top.text().strip(),
                    bottom=self.bottom.text().strip(),outline=self.outline.text().strip(),
                    drills=tuple(self.drills.item(i).text() for i in range(self.drills.count())),
                    repair_outline=False,archive=archive,reviewed=snapshot)
