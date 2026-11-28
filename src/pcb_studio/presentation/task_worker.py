"""One offline operation at a time; widgets remain on the GUI thread."""
from PySide6.QtCore import QThread, Signal


class TaskWorker(QThread):
    progress = Signal(str)

    def __init__(self, task, parent=None):
        super().__init__(parent)
        self.task = task
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self.task(self.progress.emit)
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__
