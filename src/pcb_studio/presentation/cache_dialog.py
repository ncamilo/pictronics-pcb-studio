"""Inspect and clear disposable local geometry caches."""
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QProgressBar, QMessageBox,
)
from pcb_studio.infrastructure.cam import project_cache as cache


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
        self.notice=QLabel("Only disposable cache files are removed. Projects, Gerbers and NC exports are preserved.")
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        for widget in (self.state,self.path,self.storage,self.usage,self.stats,self.notice):
            layout.addWidget(widget)
        row=QHBoxLayout()
        self.folder_button=QPushButton("Open folder")
        self.folder_button.clicked.connect(self.open_folder)
        self.refresh_button=QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh)
        self.clear_button=QPushButton("Clear cache")
        self.clear_button.clicked.connect(self.confirm_clear)
        self.close_button=QPushButton("Close")
        self.close_button.clicked.connect(self.accept)
        for button in (self.folder_button,self.refresh_button,self.clear_button,self.close_button):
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
