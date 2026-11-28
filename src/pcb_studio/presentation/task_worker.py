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
        self.cache_status = None

    def report(self,message):
        label,sep,value=message.partition(": ")
        if sep and label in PHASES and value.endswith(" s"):
            try:
                self.metrics[PHASES[label]]=float(value[:-2])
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
