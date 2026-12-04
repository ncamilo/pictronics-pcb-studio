"""Asynchronous Qt subprocess probe; native aborts stay out of Studio."""
import sys
from importlib.util import find_spec
from PySide6.QtCore import QObject,QProcess,QTimer,Signal
from PySide6.QtWidgets import QApplication
from pcb_studio.presentation.graphics_policy import parse_probe

class GraphicsProbe(QObject):
    completed=Signal(object,str)

    def __init__(self,parent=None):
        super().__init__(parent)
        self.process=QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_error)
        self.timer=QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.timeout)
        self.running=False

    def start(self):
        if self.running:
            return
        if find_spec("vispy") is None:
            self.completed.emit(None,'VisPy missing; install optional dependencies with pip install -e ".[gpu]"')
            return
        if QApplication.platformName() in ("offscreen","minimal"):
            self.completed.emit(None,"Native windowing backend unavailable")
            return
        self.process.readAllStandardOutput()
        self.running=True
        self.process.setProgram(sys.executable)
        self.process.setArguments(["-m","pcb_studio.presentation.graphics_probe"])
        self.timer.start(15000)
        self.process.start()

    def deliver(self,caps,reason):
        if self.running:
            self.running=False
            self.timer.stop()
            self.completed.emit(caps,reason)

    def finished(self,code,status):
        if not self.running:
            return
        output=bytes(self.process.readAllStandardOutput()).decode(errors="replace")
        if status!=QProcess.ExitStatus.NormalExit or code:
            self.deliver(None,f"OpenGL probe failed (exit {code})")
            return
        try:
            caps=parse_probe(output)
        except (ValueError,TypeError) as exc:
            self.deliver(None,str(exc))
        else:
            self.deliver(caps,"OpenGL probe passed")

    def process_error(self,error):
        if error==QProcess.ProcessError.FailedToStart:
            self.deliver(None,"OpenGL probe could not start")

    def timeout(self):
        if self.running:
            # Mark complete before killing; finished cannot deliver twice.
            self.process.kill()
            self.deliver(None,"OpenGL probe timed out")

    def close(self):
        self.running=False
        self.timer.stop()
        if self.process.state()!=QProcess.ProcessState.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1000)
