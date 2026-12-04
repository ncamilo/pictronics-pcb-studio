"""Offline machine-profile review and full compensated path playback."""
from time import monotonic
from PySide6.QtCore import Qt,QTimer,QThread,Signal,QPointF
from PySide6.QtGui import QPainter,QColor,QPen
from PySide6.QtWidgets import (QDialog,QWidget,QVBoxLayout,QHBoxLayout,QLabel,QPushButton,
    QSlider,QComboBox,QLineEdit,QFileDialog,QProgressBar)
from pcb_studio.domain.machine_profile import MachineEnvelope
from pcb_studio.infrastructure.cnc.profile_file import load_profile
from pcb_studio.infrastructure.cam.autolevel_simulation import simulate_review

class SimulationWorker(QThread):
    result=Signal(object)
    failed=Signal(str)
    def __init__(self,review,snapshot,envelope,parent=None):
        super().__init__(parent)
        self.args=(review,snapshot,envelope)
    def run(self):
        try:
            self.result.emit(simulate_review(*self.args))
        except Exception as exc:
            self.failed.emit(str(exc))

class PositionView(QWidget):
    def __init__(self,snapshot,review,parent=None):
        super().__init__(parent)
        self.grid=snapshot.plan.grid
        self.profile=review.profile
        self.pos=None
        self.setMinimumHeight(230)

    def paintEvent(self,event):
        p=QPainter(self)
        try:
            p.fillRect(self.rect(),QColor("#101925"))
            g=self.grid
            w,h=max(1,self.width()-65),max(1,self.height()-55)
            s=min(w/(g.x[-1]-g.x[0]),h/(g.y[-1]-g.y[0]))
            def pt(x,y):
                return QPointF(32+(x-g.x[0])*s,self.height()-27-(y-g.y[0])*s)
            p.setPen(QPen(QColor("#405063"),1))
            for x in g.x:
                p.drawLine(pt(x,g.y[0]),pt(x,g.y[-1]))
            for y in g.y:
                p.drawLine(pt(g.x[0],y),pt(g.x[-1],y))
            p.setPen(QPen(QColor("#56b694"),1))
            for span in self.profile:
                p.drawLine(pt(*span.start_xy),pt(*span.end_xy))
            if self.pos is not None:
                p.setPen(QPen(QColor("#ffcc66"),2))
                p.setBrush(QColor("#ffcc66"))
                p.drawEllipse(pt(*self.pos[:2]),5,5)
            p.setPen(QColor("#e7edf6"))
            p.drawText(8,15,"XY view (mm) — yellow: tool position")
            p.drawText(8,self.height()-5,f"X {g.x[0]:g} to {g.x[-1]:g} | Y {g.y[0]:g} to {g.y[-1]:g}")
        finally:
            p.end()

class SimulationDialog(QDialog):
    def __init__(self,snapshot,review,parent=None):
        super().__init__(parent)
        self.snapshot,self.review=snapshot,review
        self.profile=None
        self.simulation=None
        self.worker=None
        self.seconds=0.
        self.last_tick=0.
        self.setWindowTitle("Compensated NC — offline motion simulation")
        self.resize(850,650)
        layout=QVBoxLayout(self)
        note=QLabel("Open a saved Machine Profile JSON from the Studio. Enter the established machine lower XYZ "
            "explicitly. Limits use the G54 recorded at acquisition, not live coordinates. "
            "Initial positioning, clamps, spindle and GRBL look-ahead are not simulated.")
        if snapshot.synthetic:
            note.setText("SYNTHETIC DEMO — all exported requests/plans are blocked for physical use.\n"+note.text())
        note.setWordWrap(True)
        layout.addWidget(note)
        self.load=QPushButton("Open machine profile JSON")
        self.load.clicked.connect(self.choose_profile)
        layout.addWidget(self.load)
        self.profile_label=QLabel("No machine profile selected.")
        layout.addWidget(self.profile_label)
        row=QHBoxLayout()
        row.addWidget(QLabel("Machine lower XYZ (mm)"))
        self.lower=QLineEdit()
        self.lower.setPlaceholderText("X,Y,Z — explicit established coordinates")
        self.lower.textChanged.connect(self.invalidate)
        row.addWidget(self.lower)
        self.calculate=QPushButton("Check and simulate")
        self.calculate.clicked.connect(self.calculate_motion)
        self.calculate.setEnabled(False)
        row.addWidget(self.calculate)
        layout.addLayout(row)
        self.report=QLabel("No offline envelope check.")
        self.report.setWordWrap(True)
        layout.addWidget(self.report)
        self.progress=QProgressBar()
        self.progress.setRange(0,1)
        layout.addWidget(self.progress)
        self.view=PositionView(snapshot,review,self)
        layout.addWidget(self.view,1)
        self.position_label=QLabel("Tool position unavailable.")
        layout.addWidget(self.position_label)
        self.slider=QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0,10000)
        self.slider.valueChanged.connect(self.seek)
        self.slider.setEnabled(False)
        layout.addWidget(self.slider)
        row=QHBoxLayout()
        self.play=QPushButton("Play")
        self.play.clicked.connect(self.toggle_play)
        self.play.setEnabled(False)
        row.addWidget(self.play)
        self.speed=QComboBox()
        for n in (1,5,10,50,100):
            self.speed.addItem(f"{n}×",n)
        self.speed.setCurrentIndex(2)
        row.addWidget(self.speed)
        self.virtual_stream=QPushButton("Virtual GRBL stream")
        self.virtual_stream.setEnabled(False)
        self.virtual_stream.clicked.connect(self.open_virtual_stream)
        row.addWidget(self.virtual_stream)
        self.save_preflight=QPushButton("Save dry-run preflight request")
        self.save_preflight.setEnabled(False)
        self.save_preflight.clicked.connect(self.export_preflight)
        layout.addWidget(self.save_preflight)
        self.save_dry_plan=QPushButton("Save XY-only dry-run plan")
        self.save_dry_plan.setEnabled(False)
        self.save_dry_plan.clicked.connect(self.export_dry_plan)
        layout.addWidget(self.save_dry_plan)
        close=QPushButton("Close")
        close.clicked.connect(self.reject)
        row.addWidget(close)
        layout.addLayout(row)
        self.timer=QTimer(self)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self.tick)

    def choose_profile(self):
        path,_=QFileDialog.getOpenFileName(self,"Open machine profile","","Machine profile (*.json)")
        if not path:
            return
        try:
            self.set_profile(load_profile(path)[0])
        except (ValueError,OSError) as exc:
            self.report.setText("Profile rejected: "+str(exc))

    def set_profile(self,profile):
        self.profile=profile
        self.profile_label.setText(f"{profile.name} | XYZ rates {profile.max_rates_mm_min} mm/min | travel {profile.travel_mm} mm")
        self.invalidate()

    def invalidate(self,*_):
        if self.worker is not None:
            return
        self.timer.stop()
        self.play.setText("Play")
        self.simulation=None
        self.view.pos=None
        self.view.update()
        self.slider.setEnabled(False)
        self.play.setEnabled(False)
        self.virtual_stream.setEnabled(False)
        self.save_preflight.setEnabled(False)
        self.save_dry_plan.setEnabled(False)
        self.calculate.setEnabled(self.profile is not None and bool(self.lower.text().strip()))
        self.report.setText("Inputs changed — run offline check.")
        self.position_label.setText("Tool position unavailable.")

    def calculate_motion(self):
        if self.worker is not None or self.profile is None:
            return
        try:
            values=tuple(float(v.strip()) for v in self.lower.text().split(","))
            envelope=MachineEnvelope(self.profile,values)
        except ValueError as exc:
            self.report.setText("Invalid machine lower XYZ: "+str(exc))
            return
        self.invalidate()
        self.calculate.setEnabled(False)
        self.load.setEnabled(False)
        self.lower.setEnabled(False)
        self.progress.setRange(0,0)
        self.checked_envelope=envelope
        self.worker=SimulationWorker(self.review,self.snapshot,envelope,self)
        self.worker.result.connect(self.show_result)
        self.worker.failed.connect(self.show_error)
        self.worker.finished.connect(self.on_simulation_finished)
        self.worker.start()

    def show_result(self,sim):
        self.simulation=sim
        r=sim.limit_report
        lines=[("WITHIN nominal envelope" if r.within_envelope else "OUTSIDE nominal envelope")+
            f" | MPos bounds {tuple(round(v,3) for v in r.machine_bounds)} mm",
            *r.violations,
            f"Peak requested G1 XYZ: {tuple(round(v,2) for v in sim.max_requested_rates)} mm/min",
            f"Peak capped XYZ incl. rapids: {tuple(round(v,2) for v in sim.max_nominal_rates)} mm/min | {sim.limited_moves} feed-limited moves",
            f"All {len(sim.moves)} modeled moves | ideal cruise {sim.cruise_seconds:.2f} s | "
            f"illustrative stop-to-stop {sim.stop_to_stop_seconds:.2f} s.",
            f"XY overlay first {len(self.review.profile)} cuts; moving marker covers all modeled moves. No physical approval."]
        self.report.setText("\n".join(lines))
        self.slider.setValue(0)
        self.seconds=0.
        self.display()

    def show_error(self,message):
        self.report.setText("Simulation rejected: "+message)

    def on_simulation_finished(self):
        worker=self.worker
        self.worker=None
        worker.deleteLater()
        self.load.setEnabled(True)
        self.lower.setEnabled(True)
        self.calculate.setEnabled(True)
        self.progress.setRange(0,1)
        self.progress.setValue(int(self.simulation is not None))
        self.slider.setEnabled(self.simulation is not None)
        self.play.setEnabled(self.simulation is not None)
        self.virtual_stream.setEnabled(self.simulation is not None and self.simulation.limit_report.within_envelope)
        self.save_preflight.setEnabled(self.virtual_stream.isEnabled())
        self.save_dry_plan.setEnabled(self.virtual_stream.isEnabled())

    def export_preflight(self):
        if self.worker is not None or self.simulation is None or not self.save_preflight.isEnabled():
            return
        from pcb_studio.infrastructure.cnc.dry_run_preflight import make_request,save_request
        filename,_=QFileDialog.getSaveFileName(self,"Save read-only dry-run request","dry-run-preflight.json","JSON (*.json)")
        if not filename:
            return
        try:
            request=make_request(self.review,self.snapshot,self.simulation,self.checked_envelope)
            save_request(filename,request)
            self.report.setText(self.report.text()+"\nRead-only request saved; no machine approval.")
        except (ValueError,OSError) as exc:
            self.report.setText(self.report.text()+"\nRequest rejected: "+str(exc))

    def export_dry_plan(self):
        if self.worker is not None or not self.save_dry_plan.isEnabled():
            return
        from pcb_studio.infrastructure.cnc.dry_run_plan import build_plan,save_plan
        try:
            plan=build_plan(self.review,self.snapshot,self.simulation,self.checked_envelope)
        except ValueError as exc:
            self.report.setText(self.report.text()+"\nXY plan rejected: "+str(exc))
            return
        filename,_=QFileDialog.getSaveFileName(self,"Save offline XY-only plan","xy-dry-run.json","JSON (*.json)")
        if not filename:
            return
        try:
            save_plan(filename,plan)
            self.report.setText(self.report.text()+f"\nXY-only plan saved: {len(plan.points)} points, "
                f"{plan.distance:.2f} mm, F{plan.feed:g}, work start {plan.request.start}. "
                "Use Machine Control / Dry run after CI validation; verify physical clearance.")
        except (ValueError,OSError) as exc:
            self.report.setText(self.report.text()+"\nPlan save rejected: "+str(exc))

    def open_virtual_stream(self):
        if self.worker is None and self.simulation is not None and self.simulation.limit_report.within_envelope:
            self.timer.stop()
            self.play.setText("Play")
            from pcb_studio.presentation.compensated_stream_dialog import CompensatedStreamDialog
            CompensatedStreamDialog(self.simulation,self).exec()

    def display(self):
        pos,kind,index=self.simulation.position(self.seconds)
        self.view.pos=pos
        self.view.update()
        self.position_label.setText(f"{kind} {index}/{len(self.simulation.moves)} | "
            f"X {pos[0]:.3f} Y {pos[1]:.3f} Z {pos[2]:.3f} mm | {self.seconds:.2f} s")

    def seek(self,value):
        if self.simulation is not None:
            self.seconds=value/10000*self.simulation.cruise_seconds
            self.display()

    def toggle_play(self):
        if self.simulation is None:
            return
        if self.timer.isActive():
            self.timer.stop()
            self.play.setText("Play")
        else:
            if self.seconds>=self.simulation.cruise_seconds:
                self.seconds=0.
            self.last_tick=monotonic()
            self.timer.start()
            self.play.setText("Pause")

    def tick(self):
        now=monotonic()
        self.seconds=min(self.simulation.cruise_seconds,self.seconds+(now-self.last_tick)*self.speed.currentData())
        self.last_tick=now
        self.slider.blockSignals(True)
        self.slider.setValue(round(10000*self.seconds/self.simulation.cruise_seconds))
        self.slider.blockSignals(False)
        self.display()
        if self.seconds>=self.simulation.cruise_seconds:
            self.timer.stop()
            self.play.setText("Play")

    def done(self,result):
        if self.worker is None:
            self.timer.stop()
            super().done(result)

    def closeEvent(self,event):
        if self.worker is not None:
            event.ignore()
        else:
            self.timer.stop()
            super().closeEvent(event)
