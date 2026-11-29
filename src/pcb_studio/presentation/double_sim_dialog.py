"""Offline sequenced NC playback; no machine connection or commands."""
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,
    QSlider,QSpinBox,QDoubleSpinBox,QWidget,QCheckBox)
from pcb_studio.domain.pcb import outline_boards


class SimulationCanvas(QWidget):
    def __init__(self,project,job):
        super().__init__()
        self.project,self.job=project,job
        self.setMinimumSize(480,320)
        self.phase=None
        self.stage=None
        self.position=None
        self.rapid=QPainterPath()
        self.cut=QPainterPath()

    def set_stage(self,phase,stage):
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

    def paintEvent(self,event):
        p=QPainter(self)
        p.fillRect(self.rect(),QColor("#182638"))
        if self.phase is None:
            return
        f=self.phase.frame
        stock=tuple(f.to_work(xy) for xy in self.job.stock.exterior)
        w=max(x for x,y in stock)
        h=max(y for x,y in stock)
        scale=min((self.width()-48)/w,(self.height()-48)/h)
        left,bottom=(self.width()-w*scale)/2,(self.height()+h*scale)/2
        p.setTransform(QTransform(scale,0,0,-scale,left,bottom))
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
        self.resize(850,650)
        self.job,self.simulation=job,simulation
        self.steps=[]
        for phase in job.phases:
            stages=[s for s in simulation.stages if s.phase==phase.name]
            self.steps.extend((phase,s) for s in stages or [None])
        self.index=0
        self.cursor=0
        layout=QVBoxLayout(self)
        self.heading=QLabel()
        layout.addWidget(self.heading)
        self.canvas=SimulationCanvas(project,job)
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
