"""Explicitly opt-in native VisPy child for the offline Studio."""
from importlib.util import find_spec
from PySide6.QtWidgets import QApplication
from pcb_studio.presentation.gpu_board import make_board_canvas
from pcb_studio.presentation.gpu_prepare import prepare_graphics


class EmbeddedGPUView:
    def __init__(self,stack,project,cam,frame,hidden,*,board,diagnostic=None,prepared=None):
        phase=diagnostic or (lambda *a,**kw:None)
        phase('gpu_dependencies')
        if find_spec("vispy") is None:
            raise RuntimeError('install optional dependencies with pip install -e ".[gpu]"')
        if QApplication.platformName() in ("offscreen","minimal"):
            raise RuntimeError("a native windowing backend is required")
        self.stack=stack
        self.canvas=None
        self.native=None
        self.inspection=None
        self.frame=frame
        self.hidden=frozenset(hidden)
        if prepared is None:
            prepared=prepare_graphics(project,cam,frame,self.hidden,diagnostic=diagnostic)
        self.batches,self.center,self.error,lods=prepared
        try:
            phase('gpu_canvas_creation')
            self.canvas,self.view,self.controllers,self.update_lod=make_board_canvas(
                self.batches,self.center,error=self.error,parent=stack,show=False,diagnostic=diagnostic,prepared_lods=lods)
            phase('gpu_native_widget')
            self.native=self.canvas.native
            stack.addWidget(self.native)
            stack.setCurrentWidget(self.native)
            self.native.show()
            if not self.native.isValid():
                raise RuntimeError("Qt OpenGL widget has no valid native context")
            phase('gpu_first_capture')
            self.update_lod()
            image=self.canvas.render()
            if image.ndim!=3 or image.size==0:
                raise RuntimeError("OpenGL framebuffer capture failed")
            r=self.view.camera.rect
            self.fit_rect=(r.left,r.bottom,r.width,r.height)
            # Match the CPU fit bounds, including the work origin and stock.
            if board.viewport is not None:
                a,b,c,d=board.viewport.bounds
                self.fit_rect=(a-float(self.center[0]),b-float(self.center[1]),c-a,d-b)
            phase('gpu_inspection')
            from pcb_studio.presentation.gpu_inspection import GPUInspection
            self.inspection=GPUInspection(self,board)
            self.fit()
            phase('gpu_embedded_ready')
        except Exception:
            self.close()
            raise

    def fit(self):
        self.view.camera.rect=self.fit_rect
        self.update_lod()

    def close(self):
        canvas,native=self.canvas,self.native
        if self.inspection is not None:
            self.inspection.close()
            self.inspection=None
        self.canvas=self.native=None
        if native is not None:
            self.stack.removeWidget(native)
        if canvas is not None:
            canvas.close()
        if native is not None:
            native.deleteLater()
