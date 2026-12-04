"""Native GPU inspection using the canonical BoardWidget's source coordinates.

No picking uses rounded display buffers. The camera inverse is computed in
float64; all measurement and origin rules are shared with the CPU board.
"""
from math import floor,log10,isfinite
import numpy as np
from PySide6.QtCore import QObject,QEvent,Qt,QTimer
from pcb_studio.presentation.viewport import grid_values


def camera_mapping(rect,size):
    x,y,w,h=map(float,rect)
    sw,sh=map(float,size)
    if not all(isfinite(v) for v in (x,y,w,h,sw,sh)) or min(w,h,sw,sh)<=0:
        raise ValueError("Invalid OpenGL view")
    scale=min(sw/w,sh/h)
    return (x+w/2,y+h/2,sw,sh,scale)


def local_at(pixel,mapping):
    cx,cy,w,h,s=mapping
    return (cx+(pixel[0]-w/2)/s,cy-(pixel[1]-h/2)/s)


def pixel_at(xy,mapping):
    cx,cy,w,h,s=mapping
    return (w/2+(xy[0]-cx)*s,h/2-(xy[1]-cy)*s)


class GPUInspection(QObject):
    def __init__(self,gpu,board):
        super().__init__(gpu.native)
        from vispy import scene
        self.gpu=gpu
        self.board=board
        self.closed=False
        self.consumed=set()
        self.snap=None
        self.grid=scene.visuals.Line(pos=np.zeros((2,2),np.float32),connect="segments",
                                     color="#34475b",method="gl",parent=gpu.view.scene)
        self.axes=scene.visuals.Line(pos=np.zeros((2,2),np.float32),connect="segments",
                                     color="#56e0b2",method="gl",parent=gpu.view.scene)
        self.line=scene.visuals.Line(pos=np.zeros((2,2),np.float32),color="#80d8ff",
                                     method="gl",parent=gpu.view.scene)
        self.points=scene.visuals.Markers(parent=gpu.view.scene)
        self.target=scene.visuals.Markers(parent=gpu.view.scene)
        self.grid.order=-10
        for i,visual in enumerate((self.axes,self.line,self.points,self.target)):
            visual.order=len(gpu.batches)+10+i
        for visual in (self.grid,self.axes,self.line,self.points,self.target):
            visual.set_gl_state(depth_test=False,blend=True,blend_func=("src_alpha","one_minus_src_alpha"))
            visual.visible=False
        self.grid_key=None
        self.original_callback=gpu.view.camera.lod_callback
        gpu.view.camera.lod_callback=self.camera_changed
        gpu.native.setMouseTracking(True)
        gpu.native.installEventFilter(self)
        self.refresh()

    def mapping(self):
        r=self.gpu.view.camera.rect
        return camera_mapping((r.left,r.bottom,r.width,r.height),self.gpu.view.size)

    def work_at(self,pixel):
        return tuple(float(a+b) for a,b in zip(local_at(pixel,self.mapping()),self.gpu.center))

    def source_at(self,pixel):
        return self.board.work_frame.to_board(self.work_at(pixel))

    def pixel_for_source(self,xy):
        work=self.board.work_frame.to_work(xy)
        return pixel_at(tuple(float(a-b) for a,b in zip(work,self.gpu.center)),self.mapping())

    def local_source(self,points):
        return (np.asarray([self.board.work_frame.to_work(p) for p in points],dtype=np.float64)
                -self.gpu.center).astype(np.float32)

    def candidate(self,pixel,free=False):
        return self.board.snap_origin(self.source_at(pixel),10/self.mapping()[-1],free)

    def camera_changed(self):
        if self.original_callback is not None:
            self.original_callback()
        self.refresh()

    def refresh(self):
        if self.closed:
            return
        try:
            mapping=self.mapping()
        except ValueError:
            return
        cx,cy,w,h,scale=mapping
        if not self.board.picking_origin:
            self.snap=None
        key=(*mapping,self.board.show_grid)
        if key!=self.grid_key:
            self.grid_key=key
            lo=local_at((0,h),mapping)
            hi=local_at((w,0),mapping)
            ox,oy=map(float,self.gpu.center)
            lines=[]
            axes=[]
            target=60/scale
            if isfinite(target) and 1e-12<=target<=1e12:
                power=10**floor(log10(target))
                step=next(v*power for v in (1,2,5,10) if v*power>=target)
                if self.board.show_grid:
                    for x in grid_values(lo[0]+ox,hi[0]+ox,step):
                        lines.extend(((x-ox,lo[1]),(x-ox,hi[1])))
                    for y in grid_values(lo[1]+oy,hi[1]+oy,step):
                        lines.extend(((lo[0],y-oy),(hi[0],y-oy)))
            if lo[0]<=-ox<=hi[0]:
                axes.extend(((-ox,lo[1]),(-ox,hi[1])))
            if lo[1]<=-oy<=hi[1]:
                axes.extend(((lo[0],-oy),(hi[0],-oy)))
            for visual,segments in ((self.grid,lines),(self.axes,axes)):
                if segments:
                    visual.set_data(pos=np.asarray(segments,dtype=np.float32))
                visual.visible=bool(segments)
        pts=self.board.measure_points
        self.points.visible=bool(pts)
        self.line.visible=len(pts)==2
        if pts:
            pos=self.local_source(pts)
            self.points.set_data(pos,face_color="#80d8ff",edge_color="#80d8ff",size=7)
            if len(pts)==2:
                self.line.set_data(pos=pos)
        self.target.visible=self.snap is not None
        if self.snap is not None:
            self.target.set_data(self.local_source([self.snap]),face_color=(0,0,0,0),
                                 edge_color="#69b9ff",size=14)
        if self.board.picking_origin or self.board.measuring:
            self.gpu.native.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.gpu.native.unsetCursor()
        self.gpu.canvas.update()

    def eventFilter(self,obj,event):
        if self.closed:
            return False
        kind=event.type()
        if kind==QEvent.Type.Leave:
            self.snap=None
            self.board.cursor_changed.emit("Cursor: —")
            self.refresh()
            return False
        if kind not in (QEvent.Type.MouseMove,QEvent.Type.MouseButtonPress,
                        QEvent.Type.MouseButtonRelease,QEvent.Type.MouseButtonDblClick):
            return False
        p=event.position()
        pixel=(p.x(),p.y())
        free=bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        try:
            if kind==QEvent.Type.MouseMove:
                self.board.cursor_changed.emit("Work X %.3f  Y %.3f mm" % self.work_at(pixel))
                if self.board.picking_origin:
                    self.snap=self.candidate(pixel,free)
                    self.refresh()
                return bool(self.consumed)
            button=event.button()
            if kind==QEvent.Type.MouseButtonRelease:
                if button in self.consumed:
                    self.consumed.discard(button)
                    return True
                return False
            if self.board.picking_origin and button==Qt.MouseButton.RightButton:
                self.consumed.add(button)
                self.board.origin_cancelled.emit()
                return True
            if button==Qt.MouseButton.LeftButton and (self.board.picking_origin or self.board.measuring):
                self.consumed.add(button)
                if kind==QEvent.Type.MouseButtonDblClick:
                    return True
                if self.board.picking_origin:
                    xy=self.candidate(pixel,free)
                    # Rebuilding the native scene inside its input event is
                    # unsafe. Defer and ignore obsolete view callbacks.
                    QTimer.singleShot(0,lambda:self.commit_origin(xy))
                else:
                    self.board.measure_at(self.source_at(pixel))
                    self.refresh()
                return True
        except ValueError:
            return False
        return False

    def commit_origin(self,xy):
        if not self.closed and self.board.picking_origin:
            self.board.origin_picked.emit(xy)
            self.board.cursor_changed.emit("Work X 0.000  Y 0.000 mm")

    def close(self):
        self.closed=True
        self.gpu.native.removeEventFilter(self)
        self.gpu.view.camera.lod_callback=self.original_callback
