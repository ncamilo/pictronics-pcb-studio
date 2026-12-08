"""Inspect and clear disposable local geometry caches."""
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QProgressBar, QMessageBox, QFileDialog,
)
from pcb_studio.infrastructure.cam import project_cache as cache
from pcb_studio.infrastructure.persistence import performance
import sqlite3


class CacheDialog(QDialog):
    def __init__(self,hits=0,misses=0,parent=None):
        super().__init__(parent)
        self.setWindowTitle("Pictronics PCB Studio — Cache Manager")
        self.resize(540,320)
        self.hits,self.misses=hits,misses
        layout=QVBoxLayout(self)
        self.state=QLabel()
        self.path=QLabel()
        self.path.setTextFormat(Qt.TextFormat.PlainText)
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.path.setWordWrap(True)
        self.storage=QLabel()
        self.usage=QProgressBar()
        self.usage.setRange(0,100)
        self.stats=QLabel()
        self.stats.setWordWrap(True)
        self.history=QLabel()
        self.history.setWordWrap(True)
        self.history.setTextFormat(Qt.TextFormat.PlainText)
        self.notice=QLabel("Only disposable cache files are removed. Projects, Gerbers, NC exports and performance history are preserved.")
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        for widget in (self.state,self.path,self.storage,self.usage,self.stats,self.history,self.notice):
            layout.addWidget(widget)
        row=QHBoxLayout()
        self.folder_button=QPushButton("Open folder")
        self.folder_button.clicked.connect(self.open_folder)
        self.refresh_button=QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        self.clear_button=QPushButton("Clear cache")
        self.clear_button.clicked.connect(self.confirm_clear)
        self.export_button=QPushButton("Export timing CSV")
        self.export_button.clicked.connect(self.export_history)
        self.close_button=QPushButton("Close")
        self.close_button.clicked.connect(self.accept)
        for button in (self.folder_button,self.refresh_button,self.clear_button,self.export_button,self.close_button):
            row.addWidget(button)
        layout.addLayout(row)
        self.refresh()

    def refresh(self):
        root=cache.configured_cache_directory()
        enabled=cache.cache_directory() is not None
        self.state.setText(f"Cache {'enabled' if enabled else 'disabled (environment)'} | Schema v{cache.CACHE_SCHEMA}")
        self.path.setText(str(root))
        self.folder_button.setEnabled(root.is_dir())
        try:
            count,size=cache.cache_inventory()
            self.storage.setText(f"{count} entries | {size/1048576:.2f} MiB / {cache.MAX_TOTAL/1048576:.0f} MiB")
            self.usage.setValue(min(100,int(100*size/cache.MAX_TOTAL)))
            self.clear_button.setEnabled(count>0)
        except OSError as exc:
            self.storage.setText("Cache inventory unavailable")
            self.usage.setValue(0)
            self.clear_button.setEnabled(False)
            self.notice.setText(str(exc))
        total=self.hits+self.misses
        rate=f"{100*self.hits/total:.1f}%" if total else "—"
        self.stats.setText(f"Direct CAM cache, this session: {self.hits} hits / {self.misses} misses | Hit rate: {rate}")

        try:
            records=performance.read_history()
            self.export_button.setEnabled(bool(records))
            latest=records[0] if records else None
            text=f"Local performance history: {len(records)}/{performance.MAX_RECORDS} runs"
            if latest:
                text+=f" | Latest: {latest['operation']} / {latest['outcome']} / {latest['total_s']:.2f} s"
                face_times=[f"{face.title()} {latest[face+'_isolation_s']:.2f} s"
                            for face in ("top","bottom") if latest[face+"_isolation_s"] is not None]
                if face_times:
                    text+=" | Isolation: "+", ".join(face_times)
                elif latest["operation"]=="Double-sided CAM" and latest["cache_status"]=="Double CAM cache hit":
                    text+=" | Cache hit; no new isolation calculation"
            self.history.setText(text)
        except (OSError,sqlite3.Error,ValueError,TypeError):
            self.history.setText("Performance history unavailable")
            self.export_button.setEnabled(False)

    def export_history(self):
        path,_=QFileDialog.getSaveFileName(self,"Export local performance history",
                                            "pcb-studio-performance.csv","CSV (*.csv)")
        if path:
            try:
                count=performance.export_csv(path)
                self.notice.setText(f"Exported {count} performance records.")
            except (OSError,sqlite3.Error,ValueError,TypeError) as exc:
                self.notice.setText(f"Performance export failed: {exc}")

    def open_folder(self):
        root=cache.configured_cache_directory()
        if root.is_dir() and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(root.absolute()))):
            self.notice.setText("Could not open cache folder")

    def confirm_clear(self):
        answer=QMessageBox.question(self,"Clear local cache?",
            "Remove disposable cache files? The next import or CAM run may take longer.",
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer==QMessageBox.StandardButton.Yes:
            removed,errors=cache.clear_cache()
            self.refresh()
            self.notice.setText(f"Removed {removed} cache entries."+
                (f" {len(errors)} errors: {errors[0]}" if errors else ""))
