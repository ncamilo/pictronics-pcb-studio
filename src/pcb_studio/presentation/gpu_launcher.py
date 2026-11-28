"""Launch the optional GPU experiment out of process to protect the CPU UI."""
from importlib.util import find_spec
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from PySide6.QtCore import QProcess,Qt
from PySide6.QtWidgets import QApplication,QDialog,QVBoxLayout,QLabel,QPushButton
from pcb_studio.presentation.gpu_preview import write_snapshot


def open_gpu_snapshot(window):
    if find_spec("vispy") is None:
        return 'GPU preview unavailable: install optional dependencies with pip install -e ".[gpu]". QPainter remains active.'
    if QApplication.platformName() in ("offscreen","minimal"):
        return "GPU preview requires a native windowing backend. QPainter remains active."
    paths=tuple(p for i,s in enumerate(window.cam_geometry["stages"])
                if s["operation"]=="isolation" and ("cam",i) not in window.board.hidden_layers
                for p in s["paths"])
    try:
        with TemporaryDirectory(prefix="pcb-gpu-preview-") as temp:
            snapshot=Path(temp)/"isolation.npz"
            write_snapshot(snapshot,paths,window.work_frame)
            dialog=QDialog(window)
            dialog.setWindowTitle("Experimental GPU preview")
            dialog.setWindowModality(Qt.WindowModality.WindowModal)
            layout=QVBoxLayout(dialog)
            label=QLabel("Separate OpenGL window: isolation centerlines only.\nClose the GPU window to return to the complete QPainter view.")
            label.setWordWrap(True)
            layout.addWidget(label)
            close=QPushButton("Stop GPU preview")
            close.clicked.connect(dialog.reject)
            layout.addWidget(close)
            process=QProcess(dialog)
            process.setProgram(sys.executable)
            process.setArguments(["-m","pcb_studio.presentation.gpu_preview",str(snapshot)])
            process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
            process.finished.connect(lambda *_: dialog.accept())
            process.start()
            if not process.waitForStarted(3000):
                return "GPU preview could not start. QPainter remains active."
            stopped=False
            try:
                if process.state()!=QProcess.ProcessState.NotRunning:
                    dialog.exec()
            finally:
                if process.state()!=QProcess.ProcessState.NotRunning:
                    stopped=True
                    process.kill()
                    process.waitForFinished(3000)
            if stopped:
                return "GPU preview closed. QPainter remains active."
            if process.exitStatus()!=QProcess.ExitStatus.NormalExit or process.exitCode()!=0:
                details=bytes(process.readAllStandardOutput()).decode(errors="replace").strip().splitlines()
                return "GPU preview failed; QPainter remains active. "+(details[-1][:250] if details else "OpenGL initialization or rendering failure.")
            return "GPU preview closed. QPainter remains active."
    except (OSError,ValueError,RuntimeError) as exc:
        return f"GPU preview unavailable: {exc}. QPainter remains active."
