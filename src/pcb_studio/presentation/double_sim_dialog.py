"""Offline sequenced NC playback; no machine connection or commands."""
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,
    QSlider,QSpinBox,QDoubleSpinBox,QWidget,QCheckBox)
from pcb_studio.domain.pcb import outline_boards
from pcb_studio.presentation.board_widget import BoardWidget
from pcb_studio.presentation.viewport import Viewport


class SimulationCanvas(QWidget):
    def __init__(self,project,job):
        super().__init__()
        self.project,self.job=project,job
        self.setMinimumSize(360,250)
        self.show_copper=True
        self.show_rapid=True
        self.viewport=None
        self._drag=None
        self._outline=tuple(BoardWidget._polygon_path((b.exterior,*b.holes)) for b in outline_boards(project.outline))
        self._copper={layer.side:tuple(BoardWidget._polygon_path((p.exterior,*p.holes)) for p in layer.polygons)
                      for layer in project.copper}
        self.phase=None
        self.stage=None
        self.position=None
        self.rapid=QPainterPath()
        self.cut=QPainterPath()

    def set_stage(self,phase,stage):
        if self.phase is None or self.phase.frame!=phase.frame:
            xs,ys=zip(*(phase.frame.to_work(xy) for xy in self.job.stock.exterior))
            self.viewport=Viewport((min(xs),min(ys),max(xs),max(ys)))
        self.phase,self.stage=phase,stage
        self.position=stage.initial if stage else None
        self.rapid,self.cut=QPainterPath(),QPainterPath()
        if self.position:
            self.rapid.moveTo(*self.position[:2])
            self.cut.moveTo(*self.position[:2])
        self.update()

    def advance(self,move):
        a=self.position
        b=move.end
        if move.kind in ("rapid_xy","cut_xy"):
            path=self.rapid if move.kind=="rapid_xy" else self.cut
            path.moveTo(*a[:2])
            path.lineTo(*b[:2])
        self.position=b

    def plot_rect(self):
        return (24,24,max(1,self.width()-48),max(1,self.height()-48))

    def fit_view(self):
        if self.viewport:
            self.viewport.fit()
            self.update()

    def wheelEvent(self,event):
        if self.viewport and event.angleDelta().y():
            p=event.position()
            self.viewport.zoom_at((p.x(),p.y()),1.2**(event.angleDelta().y()/120),self.plot_rect())
            self.update()
            event.accept()

    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.MiddleButton:
            self._drag=event.position()
            event.accept()

    def mouseMoveEvent(self,event):
        if self._drag is not None and self.viewport:
            delta=event.position()-self._drag
            self._drag=event.position()
            self.viewport.translate(delta.x(),delta.y())
            self.update()

    def mouseReleaseEvent(self,event):
        if event.button()==Qt.MouseButton.MiddleButton:
            self._drag=None

    def paintEvent(self,event):
        p=QPainter(self)
        p.fillRect(self.rect(),QColor("#182638"))
        if self.phase is None:
            return
        f=self.phase.frame
        stock=tuple(f.to_work(xy) for xy in self.job.stock.exterior)
        scale=self.viewport.scale(self.plot_rect())
        left,bottom=self.viewport.screen((0,0),self.plot_rect())
        p.setTransform(QTransform(scale,0,0,-scale,left,bottom))
        sx,sy=f.signs
        canonical=QTransform(sx,0,0,sy,-sx*f.origin[0],-sy*f.origin[1])
        for path in self._outline:
            p.fillPath(canonical.map(path),QColor("#304c43"))
        if self.show_copper:
            color=QColor("#df895c" if self.phase.face=="top" else "#dfb85d")
            color.setAlpha(145)
            for path in self._copper.get(self.phase.face,()):
                p.fillPath(canonical.map(path),color)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#182638"))
        for layer in self.project.drills:
            for drill in layer.drills:
                p.drawEllipse(QPointF(*f.to_work(drill.center)),drill.diameter_mm/2,drill.diameter_mm/2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        def line(coords,color):
            path=QPainterPath()
            path.moveTo(*coords[0])
            for xy in coords[1:]:
                path.lineTo(*xy)
            pen=QPen(QColor(color),1)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawPath(path)
        line(stock,"#b79861")
        for board in outline_boards(self.project.outline):
            for ring in (board.exterior,*board.holes):
                line(tuple(f.to_work(xy) for xy in ring),"#9ab7a5")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#69b9ff"))
        radius=self.job.registration.pin_diameter_mm/2
        for xy in self.job.registration_centers_work:
            p.drawEllipse(QPointF(*xy),radius,radius)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for path,color in ((self.rapid,"#718096"),(self.cut,"#56e0b2")):
            if path is self.rapid and not self.show_rapid:
                continue
            pen=QPen(QColor(color),1)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.drawPath(path)
        if self.position is not None:
            p.setBrush(QColor("#ffce65"))
            p.drawEllipse(QPointF(*self.position[:2]),5/scale,5/scale)


class DoubleSimulationDialog(QDialog):
    def __init__(self,project,job,simulation,parent=None):
        super().__init__(parent)
        self.setWindowTitle("Double-sided NC simulation — OFFLINE ONLY")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint,True)
        self.resize(1050,730)
        self.job,self.simulation=job,simulation
        self.steps=[]
        for phase in job.phases:
            stages=[s for s in simulation.stages if s.phase==phase.name]
            self.steps.extend((phase,s) for s in stages or [None])
        self.index=0
        self.cursor=0
        layout=QVBoxLayout(self)
        self.heading=QLabel()
        tools=QHBoxLayout()
        tools.addWidget(self.heading,1)
        self.canvas=SimulationCanvas(project,job)
        self.fit=QPushButton("Fit")
        self.fit.clicked.connect(self.canvas.fit_view)
        tools.addWidget(self.fit)
        self.copper=QCheckBox("Copper")
        self.copper.setChecked(True)
        self.copper.toggled.connect(self.set_copper)
        tools.addWidget(self.copper)
        self.rapid=QCheckBox("Rapid")
        self.rapid.setChecked(True)
        self.rapid.toggled.connect(self.set_rapid)
        tools.addWidget(self.rapid)
        layout.addLayout(tools)
        layout.addWidget(self.canvas,1)
        self.status=QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.metrics=QLabel()
        self.metrics.setWordWrap(True)
        layout.addWidget(self.metrics)
        rates=QHBoxLayout()
        self.rapid_xy=QDoubleSpinBox()
        self.rapid_z=QDoubleSpinBox()
        for field,value,label in ((self.rapid_xy,1000,"Nominal rapid XY mm/min"),
                                  (self.rapid_z,300,"Nominal rapid Z mm/min")):
            field.setRange(1,100000)
            field.setValue(value)
            field.valueChanged.connect(self.update_metrics)
            rates.addWidget(QLabel(label))
            rates.addWidget(field)
        layout.addLayout(rates)
        self.progress=QSlider(Qt.Orientation.Horizontal)
        self.progress.setEnabled(False)
        layout.addWidget(self.progress)
        row=QHBoxLayout()
        self.play=QPushButton("Play")
        self.play.clicked.connect(self.toggle)
        self.step=QPushButton("Step")
        self.step.clicked.connect(lambda:self.advance(1))
        self.speed=QSpinBox()
        self.speed.setRange(1,1000)
        self.speed.setValue(50)
        self.next=QPushButton("Next")
        self.next.clicked.connect(self.next_stage)
        self.restart=QPushButton("Restart")
        self.restart.clicked.connect(self.reset)
        for widget in (self.play,self.step,QLabel("Moves per tick"),self.speed,self.next,self.restart):
            row.addWidget(widget)
        layout.addLayout(row)
        self.timer=QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(lambda:self.advance(self.speed.value()))
        self.show_stage()

    def set_copper(self,checked):
        self.canvas.show_copper=checked
        self.canvas.update()

    def set_rapid(self,checked):
        self.canvas.show_rapid=checked
        self.canvas.update()

    def show_stage(self):
        self.timer.stop()
        self.play.setText("Play")
        phase,stage=self.steps[self.index]
        self.cursor=0
        self.canvas.set_stage(phase,stage)
        self.heading.setText(f"{self.index+1}/{len(self.steps)} | {phase.name} | {phase.face.upper()}")
        available=stage is not None and stage.moves is not None
        self.play.setEnabled(available)
        self.step.setEnabled(available)
        self.progress.setRange(0,stage.count if available else 1)
        self.progress.setValue(0)
        self.next.setEnabled(not available and self.index+1<len(self.steps))
        self.next.setText("Next")
        if stage is None:
            if phase.name=="registration":
                self.status.setText("Manual checkpoint: verify registration. No registration NC.")
            elif phase.name=="manual_flip":
                self.status.setText("Manual checkpoint: flip the board, verify XY and reset surface Z. Simulation paused.")
            else:
                self.status.setText("No NC stages for this phase.")
            self.next.setText("Acknowledge / Next")
        elif not available:
            self.status.setText("Verified NC; animation omitted by memory limit. Review metrics before advancing.")
            self.next.setText("Acknowledge / Next")
        else:
            self.update_position()
        self.update_metrics()

    def update_position(self):
        _,s=self.steps[self.index]
        x,y,z=self.canvas.position
        self.status.setText(f"{s.operation} | Move {self.cursor}/{s.count} | X {x:.3f} Y {y:.3f} Z {z:.3f} mm")

    def update_metrics(self,*_):
        _,stage=self.steps[self.index]
        a,b=self.rapid_xy.value(),self.rapid_z.value()
        seconds=self.simulation.nominal_seconds(a,b)
        text=f"Total nominal motion: {seconds/60:.2f} min (excludes initial approach, acceleration and manual time)."
        if stage is not None:
            x0,y0,z0,x1,y1,z1=stage.bounds
            text+=f" Stage: {stage.nominal_seconds(a,b)/60:.2f} min | XY {x0:.3f},{y0:.3f} to {x1:.3f},{y1:.3f} | Z {z0:.3f} to {z1:.3f} mm."
        self.metrics.setText(text+" Nominal stock bounds, not machine travel validation.")

    def toggle(self):
        if self.timer.isActive():
            self.timer.stop()
            self.play.setText("Play")
        elif self.play.isEnabled():
            self.timer.start()
            self.play.setText("Pause")

    def advance(self,count):
        _,stage=self.steps[self.index]
        if stage is None or stage.moves is None:
            return
        end=min(self.cursor+count,stage.count)
        for move in stage.moves[self.cursor:end]:
            self.canvas.advance(move)
        self.cursor=end
        self.progress.setValue(end)
        self.canvas.update()
        self.update_position()
        if end==stage.count:
            self.timer.stop()
            self.play.setText("Play")
            self.play.setEnabled(False)
            self.step.setEnabled(False)
            self.next.setEnabled(self.index+1<len(self.steps))

    def next_stage(self):
        if self.next.isEnabled() and self.index+1<len(self.steps):
            self.index+=1
            self.show_stage()

    def reset(self):
        self.index=0
        self.show_stage()

    def done(self,result):
        self.timer.stop()
        super().done(result)
