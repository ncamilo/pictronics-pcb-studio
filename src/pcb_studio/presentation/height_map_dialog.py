"""Qt raster 3D preview. No OpenGL dependency and no CNC commands."""
from math import sin,cos,radians
from PySide6.QtCore import Qt,QPointF,QRectF
from PySide6.QtGui import QPainter,QColor,QPen,QPolygonF
from PySide6.QtWidgets import (QWidget,QDialog,QVBoxLayout,QHBoxLayout,QLabel,QSlider,QPushButton,
    QFileDialog,QMessageBox,QCheckBox)
from pcb_studio.domain.height_map_file import load_map

class SurfaceView(QWidget):
    def __init__(self,snapshot,parent=None,*,review=None):
        super().__init__(parent)
        self.snapshot=snapshot
        self.review=review
        self.show_original=True
        self.show_compensated=True
        self.map=snapshot.height_map()
        self.azimuth=-35
        self.elevation=40
        self.exaggeration=100
        self.setMinimumSize(480,350)

    def paintEvent(self,event):
        p=QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillRect(self.rect(),QColor("#101925"))
            g=self.map.grid
            lo,hi,_=self.map.stats()
            zmid=(lo+hi)/2
            xm,ym=(g.x[0]+g.x[-1])/2,(g.y[0]+g.y[-1])/2
            a,e=radians(self.azimuth),radians(self.elevation)
            def project(x,y,z):
                x,y,z=x-xm,y-ym,(z-zmid)*self.exaggeration
                u=x*cos(a)-y*sin(a)
                v=x*sin(a)+y*cos(a)
                return u,v*sin(e)-z*cos(e),v*cos(e)+z*sin(e)
            pts={(r,c):project(x,y,self.map.samples[r,c])
                 for r,y in enumerate(g.y) for c,x in enumerate(g.x)}
            paths=[]
            if self.review is not None:
                for span in self.review.profile:
                    if self.show_original:
                        paths.append(("#ef797d",project(*span.start_xy,span.original_z),
                                      project(*span.end_xy,span.original_z)))
                    if self.show_compensated:
                        paths.append(("#56e0b2",project(*span.start_xy,span.start_z),
                                      project(*span.end_xy,span.end_z)))
            fit=list(pts.values())+[v for _,a,b in paths for v in (a,b)]
            us=[v[0] for v in fit]
            vs=[v[1] for v in fit]
            umin,umax,vmin,vmax=min(us),max(us),min(vs),max(vs)
            uc,vc=(umin+umax)/2,(vmin+vmax)/2
            scale=min(max(1,self.width()-100)/max(umax-umin,1e-9),
                      max(1,self.height()-115)/max(vmax-vmin,1e-9))
            def screen(v):
                return QPointF(self.width()/2+(v[0]-uc)*scale,
                    (self.height()-35)/2+(v[1]-vc)*scale)
            # Precompute projections; painter's ordering is a preview, not a metrology model.
            projected={k:screen(v) for k,v in pts.items()}
            faces=[]
            for r in range(len(g.y)-1):
                for c in range(len(g.x)-1):
                    ids=((r,c),(r,c+1),(r+1,c+1),(r+1,c))
                    faces.append((sum(pts[k][2] for k in ids)/4,ids))
            for _,ids in sorted(faces):
                z=sum(self.map.samples[k] for k in ids)/4
                f=(z-lo)/(hi-lo) if hi>lo else .5
                p.setBrush(QColor.fromHsvF(.63*(1-f),.65,.72))
                p.setPen(QPen(QColor("#c0cbd7"),.7))
                p.drawPolygon(QPolygonF([projected[k] for k in ids]))
            p.setPen(QPen(QColor("#ffffff"),2))
            for v in projected.values():
                p.drawPoint(v)
            # Always-visible engineering overlay, not a hidden-surface or collision model.
            for color in ("#ef797d","#56e0b2"):
                p.setPen(QPen(QColor(color),1.5))
                for name,a,b in paths:
                    if name==color:
                        p.drawLine(screen(a),screen(b))
            p.setPen(QColor("#e7edf6"))
            for k,label in (((0,0),f"X {g.x[0]:g}, Y {g.y[0]:g}"),
                            ((0,len(g.x)-1),f"X {g.x[-1]:g}"),
                            ((len(g.y)-1,0),f"Y {g.y[-1]:g}")):
                v=projected[k]
                p.drawText(v+QPointF(5,-8),label)
            bar=QRectF(35,self.height()-31,self.width()-70,9)
            for i in range(100):
                p.fillRect(QRectF(bar.x()+bar.width()*i/100,bar.y(),bar.width()/100+1,9),
                           QColor.fromHsvF(.63*(1-i/99),.65,.72))
            p.drawText(QPointF(35,self.height()-7),f"{lo*1000:.1f} µm")
            p.drawText(QRectF(35,self.height()-22,self.width()-70,22),
                       Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignBottom,f"{hi*1000:.1f} µm")
        finally:
            p.end()

class HeightMapDialog(QDialog):
    def __init__(self,snapshot,parent=None,*,review=None):
        super().__init__(parent)
        self.setWindowTitle("Measured PCB surface — OFFLINE 3D viewer" if review is None else
                            "Autolevel — OFFLINE 3D cutting trajectory")
        self.resize(780,550)
        self.surface=SurfaceView(snapshot,self,review=review)
        layout=QVBoxLayout(self)
        h=self.surface.map
        lo,hi,span=h.stats()
        info=QLabel(f"{h.grid.count} raw points | Z min {lo:.3f}, max {hi:.3f}, range {span:.3f} mm\n"
                    f"G54 at acquisition: {snapshot.g54} mm | {snapshot.completed_at}\n"
                    "Offline visualization only. XY in mm, Z legend in µm. No offset changes or motion.")
        if snapshot.synthetic:
            info.setText("SYNTHETIC DEMO — NOT A MEASUREMENT / NO PHYSICAL USE\n"+info.text())
        info.setWordWrap(True)
        layout.addWidget(info)
        layout.addWidget(self.surface,1)
        for name,attr,low,high in (("Rotation","azimuth",-180,180),("Elevation","elevation",15,80),
                                  ("Z exaggeration","exaggeration",1,300)):
            row=QHBoxLayout()
            label=QLabel(f"{name}: {getattr(self.surface,attr)}")
            slider=QSlider(Qt.Orientation.Horizontal)
            slider.setRange(low,high)
            slider.setValue(getattr(self.surface,attr))
            def change(value,key=attr,caption=name,target=label):
                setattr(self.surface,key,value)
                target.setText(f"{caption}: {value}")
                self.surface.update()
            slider.valueChanged.connect(change)
            row.addWidget(label)
            row.addWidget(slider,1)
            layout.addLayout(row)
        if review is None:
            compare=QPushButton("Compare original / compensated NC")
            compare.clicked.connect(self.compare_nc)
            layout.addWidget(compare)
        else:
            legend=QLabel(f"Cutting overlay: first {len(review.profile)} of {review.preview.cut_segments} "
                "checked segments. Red = nominal, green = corrected. Paths drawn above mesh for visibility; "
                "no rapid/plunge display, collision check or machining approval.")
            legend.setWordWrap(True)
            layout.addWidget(legend)
            row=QHBoxLayout()
            self.original_toggle=QCheckBox("Original (red)")
            self.corrected_toggle=QCheckBox("Compensated (green)")
            for widget,attr in ((self.original_toggle,"show_original"),(self.corrected_toggle,"show_compensated")):
                widget.setChecked(True)
                def toggle(value,key=attr):
                    setattr(self.surface,key,value)
                    self.surface.update()
                widget.toggled.connect(toggle)
                row.addWidget(widget)
            layout.addLayout(row)
        close=QPushButton("Close")
        close.clicked.connect(self.reject)
        layout.addWidget(close)

    def compare_nc(self):
        from pcb_studio.presentation.autolevel_review_dialog import CompensationDialog
        CompensationDialog(self.surface.snapshot,self).exec()

def open_saved_map(parent):
    filename,_=QFileDialog.getOpenFileName(parent,"Open saved surface (offline)","","Height map (*.json)")
    if not filename:
        return
    try:
        snapshot=load_map(filename)
    except (OSError,ValueError) as exc:
        QMessageBox.warning(parent,"Cannot open height map",str(exc))
        return
    HeightMapDialog(snapshot,parent).exec()
