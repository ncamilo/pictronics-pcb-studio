"""Independent two-face CAM parameters and read-only phase inspection."""
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPainterPath
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel,
    QComboBox, QDoubleSpinBox, QSpinBox, QLineEdit, QDialogButtonBox, QGroupBox,
    QPlainTextEdit, QWidget, QStackedWidget, QPushButton, QCheckBox)
from pcb_studio.presentation.board_widget import BoardWidget
from pcb_studio.domain.pcb import outline_boards
from pcb_studio.infrastructure.cam.multi_tool_preview import ToolSpec
from pcb_studio.infrastructure.cam.cutout_preview import Tab


def number(value, lo, hi, decimals=3):
    field=QDoubleSpinBox()
    field.setDecimals(decimals)
    field.setRange(lo,hi)
    field.setValue(value)
    return field


class FaceSettings(QGroupBox):
    def __init__(self,title):
        super().__init__(title)
        form=QFormLayout(self)
        self.diameter=number(.15,.001,10)
        self.target=number(.15,.003,10)
        self.passes=QSpinBox()
        self.passes.setRange(1,100)
        self.overlap=number(20,0,99.9,1)
        self.mode=QComboBox()
        for label,key in (("Fixed passes","fixed"),("Adaptive","adaptive"),("Legacy","legacy")):
            self.mode.addItem(label,key)
        for label,field in (("Effective diameter (mm)",self.diameter),("Target width (mm)",self.target),
                            ("Passes",self.passes),("Overlap (%)",self.overlap),("Mode",self.mode)):
            form.addRow(label,field)

    def selection(self):
        return (ToolSpec(self.diameter.value(),self.passes.value(),
                         self.overlap.value()/100,self.mode.currentData()),),self.target.value()


class DoubleCamDialog(QDialog):
    def __init__(self,project,registration,parent=None,*,settings=None):
        super().__init__(parent)
        self.setWindowTitle("Plan Double-Sided CAM (offline)")
        self.project=project
        self.registration=registration
        layout=QVBoxLayout(self)
        note=QLabel("Separate nominal isolation tools per face. Fixture settings define stock and XY. "
                    "Drilling and cutout are planned once, on Bottom. No NC or physical machine commands.")
        note.setWordWrap(True)
        layout.addWidget(note)
        row=QHBoxLayout()
        self.top=FaceSettings("Top isolation")
        self.bottom=FaceSettings("Bottom isolation")
        row.addWidget(self.top)
        row.addWidget(self.bottom)
        layout.addLayout(row)
        form=QFormLayout()
        self.cutter=number(1,.001,10)
        self.width=number(2,.001,20)
        self.anchors=QLineEdit()
        self.anchors.setPlaceholderText("x,y; x,y (original outline XY)")
        form.addRow("Cutout cutter (mm)",self.cutter)
        form.addRow("Tab width (mm)",self.width)
        form.addRow("Tab anchors",self.anchors)
        layout.addLayout(form)
        if settings is not None:
            for fields,tools,target in ((self.top,settings.top_tools,settings.top_target_mm),
                                       (self.bottom,settings.bottom_tools,settings.bottom_target_mm)):
                # This dialog edits one tool per face; refuse silent truncation.
                if len(tools)!=1:
                    raise ValueError("This dialog supports one isolation tool per face")
                tool=tools[0]
                fields.diameter.setValue(tool.diameter_mm)
                fields.target.setValue(target)
                fields.passes.setValue(tool.passes)
                fields.overlap.setValue(tool.overlap*100)
                fields.mode.setCurrentIndex(fields.mode.findData(tool.mode))
            self.cutter.setValue(settings.cutout_diameter_mm)
            if settings.tabs:
                width=settings.tabs[0].width_mm
                if any(t.width_mm!=width for t in settings.tabs):
                    raise ValueError("This dialog supports one common tab width")
                self.width.setValue(width)
                self.anchors.setText("; ".join(f"{x!r},{y!r}" for x,y in (t.anchor for t in settings.tabs)))
        self.status=QLabel("No anchors = no holding tabs. Physical retention is not verified.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Generate preview")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selection(self):
        top,tt=self.top.selection()
        bottom,bt=self.bottom.selection()
        anchors=tuple(tuple(float(v.strip()) for v in part.split(","))
                      for part in self.anchors.text().split(";") if part.strip())
        tabs=tuple(Tab(xy,self.width.value()) for xy in anchors)
        return dict(top_tools=top,bottom_tools=bottom,top_target_mm=tt,bottom_target_mm=bt,
                    cutout_diameter_mm=self.cutter.value(),tabs=tabs)

    def accept(self):
        try:
            self.selection()
        except (ValueError,TypeError) as exc:
            self.status.setText(str(exc))
            return
        super().accept()


# Preview remains bounded; oversized phases show a summary instead of a misleading partial path.
MAX_PREVIEW_VERTICES=150000


class PhaseCanvas(QWidget):
    def __init__(self,project,job):
        super().__init__()
        self.project=project
        self.job=job
        self.phase=None
        self.paths=()
        self.omitted=False
        self.setMinimumSize(480,320)

    def set_phase(self,phase):
        self.phase=phase
        self.paths=()
        self.omitted=False
        # Count existing canonical paths first, without duplicating the full geometry.
        total=0
        for stage in phase.stages:
            if stage.operation=="isolation":
                iso=self.job.top_isolation if phase.face=="top" else self.job.bottom_job.isolation
                total+=sum(len(r.coordinates) for r in iso.stages[stage.source_index].rings)
            elif stage.operation in ("drill","mill_slot"):
                total+=2*stage.feature_count
            elif stage.operation=="cutout_internal":
                total+=sum(map(len,self.job.bottom_job.cutout.internal_paths))
            elif stage.operation=="cutout_external":
                total+=sum(map(len,self.job.bottom_job.cutout.exterior_paths))
        if total>MAX_PREVIEW_VERTICES:
            self.omitted=True
        else:
            self.paths=tuple((s.operation,self.job.paths_work(phase,s)) for s in phase.stages)
        self.update()

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(),QColor("#182638"))
        if self.phase is None:
            return
        frame=self.phase.frame
        stock=tuple(frame.to_work(xy) for xy in self.job.stock.exterior)
        w=max(x for x,y in stock)
        h=max(y for x,y in stock)
        scale=min((self.width()-48)/w,(self.height()-48)/h)
        left,bottom=(self.width()-w*scale)/2,(self.height()+h*scale)/2
        def point(xy):
            return QPointF(left+xy[0]*scale,bottom-xy[1]*scale)
        def path_for(coords):
            path=QPainterPath()
            path.moveTo(point(coords[0]))
            for xy in coords[1:]:
                path.lineTo(point(xy))
            return path
        p.setPen(QPen(QColor("#b79861"),1.5))
        p.drawPath(path_for(stock))
        p.setPen(QPen(QColor("#9ab7a5"),1))
        for board in outline_boards(self.project.outline):
            for ring in (board.exterior,*board.holes):
                p.drawPath(path_for(tuple(frame.to_work(xy) for xy in ring)))
        p.setPen(QPen(QColor("#69b9ff"),1))
        p.setBrush(QColor("#69b9ff"))
        for xy in self.job.registration_centers_work:
            radius=self.job.registration.pin_diameter_mm*scale/2
            p.drawEllipse(point(xy),radius,radius)
        p.setBrush(Qt.BrushStyle.NoBrush)
        colors={"isolation":"#56e0b2","drill":"#69b9ff","mill_slot":"#c69bff",
                "cutout_internal":"#f1b66e","cutout_external":"#f1b66e"}
        for op,paths in self.paths:
            p.setPen(QPen(QColor(colors[op]),1.2))
            for coords in paths:
                if len(coords)==1:
                    p.drawEllipse(point(coords[0]),3,3)
                elif coords:
                    p.drawPath(path_for(coords))
        p.setPen(QColor("#ffffff"))
        p.drawText(point((0,0))+QPointF(4,15),"X0 Y0")


def phase_display_data(job,phase):
    """Read-only canonical paths for BoardWidget; never an exportable CAM job."""
    stages=[]
    for stage in phase.stages:
        op=stage.operation
        if op=="isolation":
            iso=job.top_isolation if phase.face=="top" else job.bottom_job.isolation
            paths=tuple(r.coordinates for r in iso.stages[stage.source_index].rings)
        elif op in ("drill","mill_slot"):
            refs=job.bottom_job.drilling.stages[stage.source_index].features
            paths=tuple((r.feature.center,) if op=="drill" else
                        (r.feature.start,r.feature.end) for r in refs)
        elif op=="cutout_internal":
            paths=job.bottom_job.cutout.internal_paths
        elif op=="cutout_external":
            paths=job.bottom_job.cutout.exterior_paths
        else:
            raise ValueError("Unsupported preview operation")
        stages.append(dict(operation=op,paths=paths,diameter_mm=stage.diameter_mm,
                           feature_count=stage.feature_count))
    xs,ys=zip(*job.stock.exterior)
    return dict(stages=stages,stock_bounds=(min(xs),min(ys),max(xs),max(ys)),
                tab_gaps=job.bottom_job.cutout.tab_gaps if phase.name=="cutout" else (),
                manufacturing_ready=False)


class RegisteredBoardWidget(BoardWidget):
    """Use the standard renderer in each fixture work frame."""
    def __init__(self,job):
        super().__init__()
        self.job=job
        self.isolation_raster_mode="thin_noaa"

    def paintEvent(self,event):
        super().paintEvent(event)
        if not self.viewport:
            return
        p=QPainter(self)
        from PySide6.QtCore import QRectF
        p.setClipRect(QRectF(*self.plot_rect()))
        p.setPen(QPen(QColor("#b79861"),1.2))
        path=QPainterPath()
        path.moveTo(self.screen_at(self.job.stock.exterior[0]))
        for xy in self.job.stock.exterior[1:]:
            path.lineTo(self.screen_at(xy))
        p.drawPath(path)
        p.setPen(QPen(QColor("#69b9ff"),1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        radius=self.job.registration.pin_diameter_mm*self.viewport.scale(self.plot_rect())/2
        for xy in self.job.registration_centers_work:
            p.drawEllipse(self.screen_at(self.work_frame.to_board(xy)),radius,radius)
        p.end()


class DoubleCamPanel(QWidget):
    """Read-only phase inspection, reusable in the main workspace."""
    def __init__(self,project,job,parent=None):
        super().__init__(parent)
        self.job=job
        self.project=project
        layout=QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(4)
        controls=QHBoxLayout()
        self.phase=QComboBox()
        for i,phase in enumerate(job.phases,1):
            self.phase.addItem(f"{i:02d} — {phase.name.replace('_',' ').title()}",phase.name)
        controls.addWidget(self.phase,1)
        self.fit=QPushButton("Fit")
        self.fit.clicked.connect(lambda:self.board.fit_view())
        controls.addWidget(self.fit)
        self.grid=QCheckBox("Grid")
        self.grid.setChecked(True)
        controls.addWidget(self.grid)
        self.show_diagnostics=QCheckBox("Diagnostics")
        controls.addWidget(self.show_diagnostics)
        layout.addLayout(controls)
        self.stack=QStackedWidget()
        self.canvas=PhaseCanvas(project,job)
        self.board=RegisteredBoardWidget(job)
        self.board.set_project(project)
        self.grid.toggled.connect(self.board.set_grid)
        self.stack.addWidget(self.canvas)
        self.stack.addWidget(self.board)
        layout.addWidget(self.stack,1)
        self.summary=QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.diagnostics=QPlainTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setMaximumHeight(120)
        self.diagnostics.setPlainText("\n".join(f"{side}: {d.code} — {d.detail}"
                                                for side,d in job.diagnostics) or "No geometry diagnostics reported")
        layout.addWidget(self.diagnostics)
        self.diagnostics.hide()
        self.show_diagnostics.toggled.connect(self.diagnostics.setVisible)
        self.phase.currentIndexChanged.connect(self.refresh)
        # Show actual isolation first; registration remains selectable.
        index=self.phase.findData("top_isolation")
        self.phase.setCurrentIndex(max(0,index))
        if index==0:
            self.refresh()

    def refresh(self,*_):
        phase=self.job.phases[self.phase.currentIndex()]
        machining=phase.name not in ("registration","manual_flip")
        if machining:
            self.board.set_work_frame(phase.frame)
            self.board.hidden_layers={("copper",i) for i,layer in enumerate(self.project.copper)
                                      if layer.side!=phase.face}
            self.board.set_cam(phase_display_data(self.job,phase))
            self.stack.setCurrentWidget(self.board)
        else:
            self.canvas.set_phase(phase)
            self.stack.setCurrentWidget(self.canvas)
        self.fit.setEnabled(machining)
        self.grid.setEnabled(machining)
        rows=[f"{phase.face.upper()} | Mirror: {phase.frame.mirror} | OFFLINE ONLY"]
        if phase.name=="registration":
            rows.append("Nominal pin locations only; no registration drilling instructions.")
        elif phase.name=="manual_flip":
            rows.append("Manual intervention: verify XY registration and reset Z for the new surface.")
        for stage in phase.stages:
            rows.append(f"{stage.operation}: {stage.feature_count} features | tool {stage.diameter_mm:g} mm")
        if machining and not phase.stages:
            rows.append("No paths in this phase; review diagnostics.")
        rows.append("Isolation checks: "+("no rejected stages" if self.job.isolation_complete else "incomplete / rejected"))
        rows.append(f"{len(self.job.diagnostics)} diagnostics — offline only, not manufacturing-ready")
        self.summary.setText(" | ".join(rows))


class DoubleCamPreview(QDialog):
    def __init__(self,project,job,parent=None):
        super().__init__(parent)
        self.setWindowTitle("Double-Sided CAM phases (offline)")
        self.resize(850,650)
        layout=QVBoxLayout(self)
        self.panel=DoubleCamPanel(project,job,self)
        layout.addWidget(self.panel,1)
        # Preserve the previous dialog's inspection attributes.
        self.job=job
        self.phase=self.panel.phase
        self.canvas=self.panel.canvas
        self.summary=self.panel.summary
        self.diagnostics=self.panel.diagnostics
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def refresh(self,*_):
        self.panel.refresh()
