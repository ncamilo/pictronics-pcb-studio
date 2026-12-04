"""One offline operation at a time; widgets remain on the GUI thread."""
from PySide6.QtCore import QThread, Signal
from time import perf_counter
from pcb_studio.infrastructure.persistence.performance import PHASES


class TaskWorker(QThread):
    progress = Signal(str)

    def __init__(self, task, parent=None):
        super().__init__(parent)
        self.task = task
        self.result = None
        self.error = None
        self.seconds = 0.0
        self.metrics = {}
        self._isolation_face = None
        self.cache_status = None

    def report(self,message):
        if message=="Planning top isolation":
            self._isolation_face="top"
        elif message=="Planning bottom isolation and shared drilling/cutout":
            self._isolation_face="bottom"
        label,sep,value=message.partition(": ")
        if sep and label in PHASES and value.endswith(" s"):
            try:
                key=PHASES[label]
                seconds=float(value[:-2])
                if key=="isolation_s" and self._isolation_face is not None:
                    self.metrics[self._isolation_face+"_isolation_s"]=seconds
                    self.metrics[key]=sum(self.metrics.get(face+"_isolation_s",0.0)
                                          for face in ("top","bottom"))
                else:
                    self.metrics[key]=seconds
            except ValueError:
                pass
        if message.startswith(("Local cache hit","Cache miss","Project cache unavailable")):
            self.cache_status=message.split(" — ")[0]
        elif message.startswith(("Local import cache hit","Import cache miss","Import cache unavailable")):
            # Opening a project can miss the CAM cache but hit the import
            # cache. Preserve the outer project status rather than overwrite it.
            if self.cache_status not in ("Local cache hit","Cache miss","Project cache unavailable"):
                self.cache_status=message.split(" — ")[0]
        self.progress.emit(message)

    def run(self):
        start=perf_counter()
        try:
            self.result = self.task(self.report)
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__
        finally:
            self.seconds=perf_counter()-start
