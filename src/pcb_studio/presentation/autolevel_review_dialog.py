"""Offline compensation review, independent of the USB session."""
from pathlib import Path
from PySide6.QtCore import Qt,QThread,Signal,QPointF
from PySide6.QtGui import QPainter,QPen,QColor
from PySide6.QtWidgets import (QDialog,QWidget,QVBoxLayout,QHBoxLayout,QLabel,
    QPushButton,QFileDialog,QProgressBar)
from pcb_studio.infrastructure.cam.autolevel_compensation import MAX_SOURCE_BYTES
from pcb_studio.infrastructure.cam.autolevel_review import review_stage

class ReviewWorker(QThread):
    result=Signal(object)
    failed=Signal(str)
    def __init__(self,path,snapshot,parent=None):
        super().__init__(parent)
        self.path,self.snapshot=path,snapshot

    def run(self):
        try:
            with Path(self.path).open("rb") as stream:
                raw=stream.read(MAX_SOURCE_BYTES+1)
            if len(raw)>MAX_SOURCE_BYTES:
                raise ValueError("Source exceeds 16 MiB offline review limit")
            self.result.emit(review_stage(raw.decode("ascii"),self.snapshot))
        except (OSError,ValueError) as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit("Unexpected review error: "+str(exc))

class ProfileView(QWidget):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.review=None
        self.setMinimumHeight(240)

    def paintEvent(self,event):
        p=QPainter(self)
        try:
            p.fillRect(self.rect(),QColor("#101925"))
            p.setPen(QColor("#e7edf6"))
            r=self.review
            if r is None:
                p.drawText(20,30,"Select a Studio NC file to compare.")
                return
            lo=min(min(s.original_z,s.start_z,s.end_z) for s in r.profile)
            hi=max(max(s.original_z,s.start_z,s.end_z) for s in r.profile)
            pad=max(.005,(hi-lo)*.05)
            lo-=pad
            hi+=pad
            w=max(1,self.width()-105)
            h=max(1,self.height()-74)
            def point(d,z):
                return QPointF(75+w*d/r.plotted_distance_mm,25+h*(hi-z)/(hi-lo))
            for i in range(5):
                z=lo+(hi-lo)*i/4
                a=point(0,z)
                p.setPen(QColor("#405063"))
                p.drawLine(a,point(r.plotted_distance_mm,z))
                p.setPen(QColor("#e7edf6"))
                p.drawText(7,int(a.y()+4),f"{z:.3f}")
            for original,color in ((True,"#ef797d"),(False,"#56e0b2")):
                p.setPen(QPen(QColor(color),1.5))
                for s in r.profile:
                    p.drawLine(point(s.distance_start,s.original_z if original else s.start_z),
                               point(s.distance_end,s.original_z if original else s.end_z))
            p.setPen(QColor("#e7edf6"))
            p.drawText(8,15,"Work Z (mm)")
            p.drawText(75,self.height()-18,f"Cutting distance: 0 – {r.plotted_distance_mm:.2f} mm")
        finally:
            p.end()

class CompensationDialog(QDialog):
    def __init__(self,snapshot,parent=None):
        super().__init__(parent)
        self.snapshot=snapshot
        self.worker=None
        self.review=None
        self.setWindowTitle("Autolevel — OFFLINE compensation review")
        self.resize(850,520)
        layout=QVBoxLayout(self)
        g=snapshot.plan.grid
        note=QLabel(f"Raw work Z reference, G54 at acquisition: {snapshot.g54} mm.\n"
            f"Map coverage X {g.x[0]:g} to {g.x[-1]:g}, Y {g.y[0]:g} to {g.y[-1]:g} mm.\n"
            "Source and map must use the same work origin, board face and fixture. "
            "This is not verified by the file format. Studio linear and explicit XY arc stages only. No machine motion.")
        if snapshot.synthetic:
            note.setText("SYNTHETIC DEMO — OFFLINE ONLY\n"+note.text())
        note.setWordWrap(True)
        layout.addWidget(note)
        self.source_button=QPushButton("Open Studio NC (G1 / G2 / G3)")
        self.source_button.clicked.connect(self.choose_source)
        layout.addWidget(self.source_button)
        self.source_label=QLabel("No source selected.")
        self.source_label.setWordWrap(True)
        layout.addWidget(self.source_label)
        self.progress=QProgressBar()
        self.progress.setRange(0,1)
        self.progress.setValue(0)
        layout.addWidget(self.progress)
        self.status=QLabel("No compensation calculated.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.plot=ProfileView(self)
        layout.addWidget(self.plot,1)
        legend=QLabel("Red: original Z | Green: compensated Z | Cutting distance excludes rapids and plunges.")
        legend.setWordWrap(True)
        layout.addWidget(legend)
        row=QHBoxLayout()
        self.export_button=QPushButton("Save comment-only preview")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self.export)
        self.close_button=QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        self.view_3d=QPushButton("3D cutting paths")
        self.view_3d.setEnabled(False)
        self.view_3d.clicked.connect(self.show_3d)
        self.simulate=QPushButton("Simulate / check XYZ")
        self.simulate.setEnabled(False)
        self.simulate.clicked.connect(self.show_simulation)
        row.addWidget(self.view_3d)
        row.addWidget(self.simulate)
        row.addWidget(self.export_button)
        row.addWidget(self.close_button)
        layout.addLayout(row)

    def set_cam_result(self,result):
        self.source_path=Path("cam-isolation.preview.nc")
        self.source_label.setText(result.label+" | generated internally and verified")
        self.show_result(result.review)
        self.export_button.setEnabled(True)
        self.view_3d.setEnabled(True)
        self.simulate.setEnabled(True)
        self.progress.setValue(1)

    def choose_source(self):
        filename,_=QFileDialog.getOpenFileName(self,"Open Studio NC (G1 / G2 / G3)","","NC preview (*.nc);;All files (*)")
        if filename:
            self.start_review(filename)

    def start_review(self,filename):
        if self.worker is not None:
            return
        self.review=None
        self.plot.review=None
        self.plot.update()
        self.source_label.setText(str(filename))
        self.source_path=Path(filename)
        self.export_button.setEnabled(False)
        self.view_3d.setEnabled(False)
        self.simulate.setEnabled(False)
        self.source_button.setEnabled(False)
        self.close_button.setEnabled(False)
        self.progress.setRange(0,0)
        self.status.setText("Calculating compensation and independently checking serialized coordinates...")
        self.worker=ReviewWorker(filename,self.snapshot,self)
        self.worker.result.connect(self.show_result)
        self.worker.failed.connect(self.show_error)
        self.worker.finished.connect(self.finished_review)
        self.worker.start()

    def show_result(self,review):
        self.review=review
        self.plot.review=review
        self.plot.update()
        p=review.preview
        self.status.setText(f"Readback passed | {review.original_moves} → {p.output_moves} moves | "
            f"{p.cut_segments} cutting segments | {review.arc_count} arcs expanded\n"
            f"Arc XY bound {review.max_arc_xy_error_mm*1000:.3f} µm | "
            f"Corrected Z range {p.z_min:.3f} to {p.z_max:.3f} mm | "
            f"Correction {review.min_correction_mm*1000:.1f} to {review.max_correction_mm*1000:.1f} µm | "
            f"Model error {review.max_depth_error_mm*1000:.3f} µm\n"
            f"Plot: first {len(review.profile)} cutting segments; checked all {p.cut_segments}. "
            "Offline only, not machining approval.")

    def show_error(self,message):
        self.status.setText("Compensation rejected: "+message)

    def finished_review(self):
        worker=self.worker
        self.worker=None
        worker.deleteLater()
        self.source_button.setEnabled(True)
        self.close_button.setEnabled(True)
        self.export_button.setEnabled(self.review is not None)
        self.view_3d.setEnabled(self.review is not None)
        self.simulate.setEnabled(self.review is not None)
        self.progress.setRange(0,1)
        self.progress.setValue(int(self.review is not None))

    def show_3d(self):
        if self.worker is None and self.review is not None:
            from pcb_studio.presentation.height_map_dialog import HeightMapDialog
            HeightMapDialog(self.snapshot,self,review=self.review).exec()

    def show_simulation(self):
        if self.worker is None and self.review is not None:
            from pcb_studio.presentation.autolevel_simulation_dialog import SimulationDialog
            SimulationDialog(self.snapshot,self.review,self).exec()

    def export(self):
        if self.worker is not None or self.review is None:
            return
        filename,_=QFileDialog.getSaveFileName(self,"Save offline compensation",
            self.source_path.stem+".autolevel.txt","Comment-only preview (*.txt)")
        if not filename:
            return
        path=Path(filename)
        if path.suffix.lower()!=".txt":
            path=path.with_suffix(".txt")
        try:
            if path.resolve()==self.source_path.resolve():
                raise ValueError("Cannot overwrite the source")
            # Exclusive creation also prevents accidental replacement of any existing file.
            with path.open("x",encoding="ascii",newline="\n") as stream:
                stream.write(self.review.preview.text)
        except (OSError,ValueError) as exc:
            self.status.setText("Export failed: "+str(exc))
            return
        self.status.setText(f"Comment-only preview saved: {path}. Original unchanged.")

    def done(self,result):
        if self.worker is None:
            super().done(result)

    def closeEvent(self,event):
        if self.worker is not None:
            event.ignore()
        else:
            super().closeEvent(event)
