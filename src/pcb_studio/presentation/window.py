"""Offline desktop workstation. No physical machine actions."""
from pathlib import Path
import json
from time import monotonic
from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QSlider,
    QComboBox, QCheckBox, QTreeWidget, QTreeWidgetItem, QSplitter, QFrame, QStackedWidget, QDialog, QFileDialog, QProgressBar,
    QScrollArea, QSizePolicy, QLayout, QMessageBox,
)
from pcb_studio.application.machine_service import MachineService
from pcb_studio.presentation.toolpath_widget import ToolpathWidget
from pcb_studio.presentation.board_widget import BoardWidget
from pcb_studio.presentation.import_dialog import ImportDialog
from pcb_studio.presentation.cam_dialog import CamDialog
from pcb_studio.presentation.nc_dialog import NcDialog
from pcb_studio.domain.work_frame import WorkFrame,corner_frame
from pcb_studio.domain.pcb import BoardOutline, PanelOutline, outline_boards
from pcb_studio.presentation.work_frame_dialog import WorkFrameDialog
from pcb_studio.presentation.double_side_dialog import DoubleSideDialog
from pcb_studio.presentation.double_cam_dialog import DoubleCamDialog, DoubleCamPanel
from pcb_studio.presentation.task_worker import TaskWorker
from pcb_studio.presentation.offline_tasks import import_inputs, write_geometry, write_double_geometry, repair_project_outline


def _scroll_row(row,parent):
    """A toolbar may scroll horizontally without enlarging the main window."""
    content=QWidget()
    row.setContentsMargins(0,0,0,0)
    content.setLayout(row)
    scroll=QScrollArea(parent)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setWidget(content)
    scroll.setMinimumWidth(0)
    scroll.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
    scroll.setFixedHeight(content.sizeHint().height()+scroll.horizontalScrollBar().sizeHint().height()+2)
    return scroll


def _demo_loader():
    from pcb_studio.infrastructure.cam.demo import build_demo
    return build_demo(Path(__file__).resolve().parents[3]/"examples"/"synthetic_board")


class StudioWindow(QWidget):
    def __init__(self, service, demo_loader=None):
        super().__init__()
        self.service=service
        self._worker=None
        self._gpu_view=None
        self._double_panel=None
        self._double_nc_folder=None
        self._gpu_worker=None
        self._gpu_request=None
        self._graphics_checked=False
        self._graphics_caps=None
        self._graphics_reason='Not tested'
        self._graphics_failed=False
        self._task_apply=None
        self._task_name=''
        self._task_started=0.0
        self._cam_cache_hits=0
        self._cam_cache_misses=0
        self._task_timer=QTimer(self)
        self._task_timer.setInterval(200)
        self._task_timer.timeout.connect(self.update_task_clock)
        self.demo_loader=demo_loader or _demo_loader
        self.data=None
        self.project=None
        self.cam_geometry=None
        self.cam_job=None
        self.project_sources=[]
        self.registration=None
        self.double_cam_job=None
        self.double_simulation=None
        self.double_cam_settings=None
        self.nc_settings=None
        self.work_frame=WorkFrame()
        self.setWindowTitle("Pictronics PCB Studio — Offline workstation")
        self.resize(1120,760)
        self.setStyleSheet("""
            QWidget { background: #101a27; color: #e5edf6; font-size: 13px; }
            QLabel { background: transparent; }
            QFrame#panel, QTreeWidget { background: #1c2b3d; border: 1px solid #33465c; border-radius: 5px; }
            QPushButton, QComboBox { background: #293e54; padding: 7px; border: 1px solid #526981; border-radius: 4px; }
            QPushButton:disabled { color: #718196; background: #1c2b3d; }
            QCheckBox { spacing: 7px; }
            QCheckBox::indicator { width: 16px; height: 16px; border: 1px solid #bed3e8; border-radius: 3px; background: #293e54; }
            QCheckBox::indicator:checked { background: #1387d0; border: 2px solid #ffffff; }
            QTreeWidget::item { padding: 5px; }
            QHeaderView::section { background: #26384c; padding: 4px; }
        """)
        layout=QVBoxLayout(self)
        title=QLabel("Pictronics PCB Studio  /  CAM preview")
        title.setStyleSheet("font-size: 22px; font-weight: bold; padding: 6px;")
        layout.addWidget(title)
        bar=QHBoxLayout()
        self.load=QPushButton("Load synthetic board")
        self.load.clicked.connect(self.load_demo)
        bar.addWidget(self.load)
        self.import_button=QPushButton("Import PCB files")
        self.import_button.clicked.connect(self.open_import)
        bar.addWidget(self.import_button)
        self.open_project_button=QPushButton("Open project")
        self.open_project_button.clicked.connect(self.open_project_dialog)
        bar.addWidget(self.open_project_button)
        self.save_project_button=QPushButton("Save project")
        self.save_project_button.clicked.connect(self.save_project_dialog)
        bar.addWidget(self.save_project_button)
        self.repair_outline_button=QPushButton("Repair board outline")
        self.repair_outline_button.clicked.connect(self.open_outline_repair)
        self.repair_outline_button.hide()
        bar.addWidget(self.repair_outline_button)
        self.plan_cam=QPushButton("Plan CAM preview")
        self.plan_cam.clicked.connect(self.open_cam)
        bar.addWidget(self.plan_cam)
        self.save_cam=QPushButton("Export CAM JSON")
        self.save_cam.clicked.connect(self.export_cam)
        bar.addWidget(self.save_cam)
        self.save_nc=QPushButton("Export NC preview")
        self.save_nc.clicked.connect(self.open_nc)
        bar.addWidget(self.save_nc)
        self.compensate_cam_button=QPushButton("CAM → Autolevel (offline)")
        self.compensate_cam_button.clicked.connect(self.open_cam_autolevel)
        bar.addWidget(self.compensate_cam_button)
        bar.addStretch()
        layout.addWidget(QLabel("OFFLINE ONLY  |  Hardware disabled"))
        self.toolbar_scroll=_scroll_row(bar,self)
        layout.addWidget(self.toolbar_scroll)
        split=QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        self.tree=QTreeWidget()
        self.tree.setMinimumWidth(160)
        self.tree.setHeaderLabels(["Project / CAM stages"])
        split.addWidget(self.tree)
        self.canvas=ToolpathWidget()
        self.board=BoardWidget()
        self.views=QStackedWidget()
        self.views.addWidget(self.canvas)
        self.views.addWidget(self.board)
        split.addWidget(self.views)
        self.tree.itemChanged.connect(self.layer_changed)
        panel=QFrame()
        panel.setObjectName("panel")
        right=QVBoxLayout(panel)
        right.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        right.setAlignment(Qt.AlignmentFlag.AlignTop)
        right.addWidget(QLabel("SIMULATED TOOL POSITION"))
        self.coords=QLabel("X  —\nY  —\nZ  —")
        self.coords.setStyleSheet("font-family: monospace; font-size: 20px; color: #69b9ff; padding: 8px;")
        right.addWidget(self.coords)
        self.detail=QLabel("No preview loaded")
        self.detail.setWordWrap(True)
        right.addWidget(self.detail)
        self.diagnostics=QLabel("Diagnostics: —")
        self.diagnostics.setWordWrap(True)
        right.addWidget(self.diagnostics)
        right.addWidget(QLabel("MACHINE SIMULATOR"))
        self.status=QLabel(service.status().state.value)
        right.addWidget(self.status)
        connect=QPushButton("Connect simulator")
        disconnect=QPushButton("Disconnect simulator")
        connect.clicked.connect(lambda: self.status.setText(service.connect().state.value))
        disconnect.clicked.connect(lambda: self.status.setText(service.disconnect().state.value))
        right.addWidget(connect)
        right.addWidget(disconnect)
        self.grbl_center=QPushButton("GRBL Control Center (virtual)")
        self.grbl_center.clicked.connect(self.open_grbl_center)
        self.machine_profile_snapshot=None
        self.machine_profile_button=QPushButton("Machine Profile / Limits")
        self.machine_profile_button.clicked.connect(self.open_machine_profile)
        right.addWidget(self.machine_profile_button)
        self.grbl_inspector_button=QPushButton("GRBL USB Inspector (queries only)")
        self.grbl_inspector_button.clicked.connect(self.open_grbl_inspector)
        right.addWidget(self.grbl_inspector_button)
        self.grbl_monitor_button=QPushButton("Machine Control / Autolevel")
        self.grbl_monitor_button.setToolTip("Connect, home, jog, set work zero and perform physical Autolevel with the existing USB monitor.")
        self.grbl_monitor_button.clicked.connect(self.open_grbl_monitor)
        right.addWidget(self.grbl_monitor_button)
        self.saved_height_map_button=QPushButton("View saved height map — OFFLINE")
        self.saved_height_map_button.clicked.connect(self.view_saved_height_map)
        right.addWidget(self.saved_height_map_button)
        right.addWidget(self.grbl_center)
        # Keep the sidebar's full natural height inside a separately scrolling
        # viewport. It must never impose that height on the main window.
        self.sidebar=QScrollArea()
        self.sidebar.setObjectName("controlSidebar")
        self.sidebar.setWidgetResizable(True)
        self.sidebar.setFrameShape(QFrame.Shape.NoFrame)
        self.sidebar.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.sidebar.setMinimumWidth(290)
        self.sidebar.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Ignored)
        split.addWidget(self.sidebar)
        split.setStretchFactor(0,0)
        split.setStretchFactor(1,1)
        split.setStretchFactor(2,0)
        layout.addWidget(split,1)
        self.inspect_bar=QFrame()
        inspect_layout=QVBoxLayout(self.inspect_bar)
        inspect_layout.setContentsMargins(0,0,0,0)
        inspect_layout.setSpacing(3)
        inspect=QHBoxLayout()
        # Attach after populating so the height uses the actual controls.
        self.fit=QPushButton("Fit to View")
        self.fit.clicked.connect(self.fit_board_view)
        self.work_setup=QPushButton("Work XY setup")
        self.work_setup.clicked.connect(self.open_work_frame)
        self.double_side_setup=QPushButton("Double-Sided Setup")
        self.double_side_setup.clicked.connect(self.open_double_side_setup)
        self.double_side_setup.setToolTip("Offline fixture preview; no changes to CAM or work XY")
        self.plan_double_cam=QPushButton("Plan Double-Sided CAM")
        self.plan_double_cam.clicked.connect(self.open_double_cam)
        self.view_double_cam=QPushButton("View Double-Sided CAM")
        self.view_double_cam.clicked.connect(self.open_double_cam_preview)
        self.export_double_nc=QPushButton("Export Double-Sided NC Preview")
        self.export_double_nc.clicked.connect(self.open_double_nc)
        self.export_double_nc.hide() # unified main Export NC button
        self.load_double_sim=QPushButton("Verify / Load NC")
        self.load_double_sim.clicked.connect(self.open_double_simulation)
        self.play_double_sim=QPushButton("View / Play NC")
        self.play_double_sim.clicked.connect(self.show_double_simulation)
        self.pick_zero=QPushButton("Pick XY zero")
        self.pick_zero.setCheckable(True)
        self.pick_zero.toggled.connect(self.board.set_pick_origin)
        self.pick_zero.toggled.connect(self.update_gpu_inspection)
        self.board.origin_picked.connect(self.pick_work_origin)
        self.board.origin_cancelled.connect(lambda:self.pick_zero.setChecked(False))
        self.pick_zero.setToolTip('Click near a board or stock corner/center to snap; Shift+click for free selection; right click cancels')
        self.work_label=QLabel("Work XY: original")
        self.work_label.setWordWrap(True)
        right.insertWidget(3,self.work_label)
        self.tab_count=QLabel("Tabs: CAM not planned")
        right.insertWidget(4,self.tab_count)
        self.graphics_mode=QComboBox()
        for label,mode in (("CPU / QPainter","cpu"),("Automatic (experimental)","auto"),("GPU / OpenGL (experimental)","gpu")):
            self.graphics_mode.addItem(label,mode)
        self.graphics_mode.setToolTip("CPU is the startup default. Auto and GPU opt in to native OpenGL; driver crashes remain possible.")
        self.graphics_mode.currentIndexChanged.connect(self.graphics_mode_changed)
        self.cpu_profile=QComboBox()
        for label,mode in (("CPU: Performance (1 px)","thin_noaa"),("CPU: Quality (AA)","polyline"),
                           ("CPU: Original (AA)","path")):
            self.cpu_profile.addItem(label,mode)
        self.cpu_profile.setToolTip("Display-only isolation strokes. Performance uses one physical pixel; Quality preserves the thicker antialiased stroke. Does not change CAM or NC.")
        self.cpu_profile.currentIndexChanged.connect(self.cpu_profile_changed)
        self.board.isolation_raster_mode=self.cpu_profile.currentData()
        self.graphics_status=QLabel("Active: QPainter")
        self.graphics_status.setWordWrap(True)
        self.copper_view=QComboBox()
        for label,mode in (("All Layers","all"),("Top View","top"),("Bottom View","bottom"),("Custom visibility","custom")):
            self.copper_view.addItem(label,mode)
        self.copper_view.model().item(3).setEnabled(False)
        self.copper_view.setToolTip("Copper visibility only; does not change orientation, work zero, mirror or CAM. Drill, outline and CAM visibility remain independent.")
        self.copper_view.activated.connect(self.apply_copper_view)
        right.addWidget(QLabel("PCB / DOUBLE-SIDED CAM"))
        right.addWidget(self.copper_view)
        # Keep the complete dual-face workflow visible above the work area.
        dual_row=QHBoxLayout()
        self.back_to_pcb=QPushButton("PCB / single-face view")
        self.back_to_pcb.clicked.connect(self.show_pcb_view)
        for button in (self.back_to_pcb,self.double_side_setup,self.plan_double_cam,
                       self.view_double_cam,self.load_double_sim,self.play_double_sim):
            dual_row.addWidget(button)
        dual_row.addStretch()
        self.double_toolbar=_scroll_row(dual_row,self)
        layout.insertWidget(3,self.double_toolbar)
        self.double_toolbar.hide()
        right.addWidget(QLabel("GRAPHICS"))
        right.addWidget(self.graphics_mode)
        right.addWidget(self.cpu_profile)
        right.addWidget(self.graphics_status)
        # Use natural font/style-dependent widget heights, including at high
        # DPI. Word-wrapped diagnostics can grow and are scrollable.
        for index in range(right.count()):
            widget=right.itemAt(index).widget()
            if widget is not None:
                policy=widget.sizePolicy()
                policy.setVerticalPolicy(QSizePolicy.Policy.Minimum)
                widget.setSizePolicy(policy)
        self.tab_count.setWordWrap(True)
        self.sidebar.setWidget(panel)
        split.setSizes([205,600,315])
        from pcb_studio.presentation.graphics_controller import GraphicsProbe
        self.graphics_probe=GraphicsProbe(self)
        self.graphics_probe.completed.connect(self.graphics_probe_finished)
        self.gpu_preview=QPushButton("GPU preview (experimental)")
        self.gpu_preview.clicked.connect(self.open_gpu_preview)
        self.gpu_preview.setToolTip("Separate read-only board/CAM snapshot; requires optional VisPy/OpenGL")
        self.grid=QCheckBox("Grid")
        self.grid.setChecked(True)
        self.grid.toggled.connect(self.board.set_grid)
        self.grid.toggled.connect(self.update_gpu_inspection)
        self.measure=QCheckBox("Measure")
        self.measure.toggled.connect(self.board.set_measure)
        self.measure.toggled.connect(self.update_gpu_inspection)
        self.cursor=QLabel("Cursor: —")
        self.measurement=QLabel("Measurement: —")
        self.board.cursor_changed.connect(self.cursor.setText)
        self.board.measurement_changed.connect(self.measurement.setText)
        for widget in (self.fit,self.work_setup,self.pick_zero,self.grid,self.measure,self.gpu_preview):
            inspect.addWidget(widget)
        inspect.addStretch()
        inspect_layout.addWidget(_scroll_row(inspect,self.inspect_bar))
        # Keep changing coordinate strings from expanding the minimum width of
        # the button row (especially after importing a board).
        readouts=QHBoxLayout()
        for widget in (self.cursor,self.measurement):
            widget.setWordWrap(True)
            readouts.addWidget(widget,1)
        inspect_layout.addLayout(readouts)
        layout.addWidget(self.inspect_bar)
        self.inspect_bar.hide()
        controls=QHBoxLayout()
        self.previous=QPushButton("Previous")
        self.next=QPushButton("Next")
        self.slider=QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0,0)
        self.previous.clicked.connect(lambda: self.slider.setValue(self.slider.value()-1))
        self.next.clicked.connect(lambda: self.slider.setValue(self.slider.value()+1))
        self.slider.valueChanged.connect(self.refresh)
        self.stage=QComboBox()
        self.stage.addItem("All stages",None)
        self.stage.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.stage.setMinimumContentsLength(14)
        self.stage.currentIndexChanged.connect(self.refresh)
        self.rapid=QCheckBox("Rapid travel")
        self.rapid.setChecked(True)
        self.rapid.toggled.connect(self.refresh)
        for widget in (self.previous,self.slider,self.next,self.stage,self.rapid):
            controls.addWidget(widget)
        controls.setStretch(1,1)
        self.playback_controls=QWidget()
        controls.setContentsMargins(0,0,0,0)
        self.playback_controls.setLayout(controls)
        layout.addWidget(self.playback_controls)
        self.message=QLabel("Ready to load offline demonstration.")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        task_row=QHBoxLayout()
        self.task_status=QLabel("Ready")
        self.task_status.setWordWrap(True)
        self.task_progress=QProgressBar()
        self.task_progress.setRange(0,100)
        self.task_progress.setValue(0)
        self.task_progress.setTextVisible(False)
        self.task_progress.setMinimumWidth(170)
        self.task_progress.setMaximumWidth(250)
        self.task_progress.setStyleSheet("QProgressBar { border: 1px solid #526981; border-radius: 3px; background: #1c2b3d; } QProgressBar::chunk { background: #56e0b2; }")
        self.task_elapsed=QLabel("")
        task_row.addWidget(self.task_status,1)
        task_row.addWidget(self.task_progress)
        task_row.addWidget(self.task_elapsed)
        self.cache_manager=QPushButton("Cache Manager")
        self.cache_manager.clicked.connect(self.open_cache_manager)
        task_row.addWidget(self.cache_manager)
        layout.addLayout(task_row)
        self.refresh()

    @property
    def busy(self):
        return self._worker is not None or self._gpu_worker is not None

    def start_task(self,name,task,apply):
        """Start from the GUI thread; install results only after worker exit."""
        if self.busy:
            return False
        self.leave_gpu_view()
        self.pick_zero.setChecked(False)
        self._task_name=name
        self._task_apply=apply
        self._task_started=monotonic()
        self.task_status.setText(f"{name}: starting...")
        self.task_progress.setRange(0,0)
        self.update_task_clock()
        worker=TaskWorker(task,self)
        self._worker=worker
        worker.progress.connect(self.show_task_progress,Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self.finish_task,Qt.ConnectionType.QueuedConnection)
        self._task_timer.start()
        self.refresh()
        worker.start()
        return True

    @Slot(str)
    def show_task_progress(self,phase):
        if self.busy:
            self.task_status.setText(f"{self._task_name}: {phase}")
            if self._task_name=="CAM Autolevel" and phase.startswith("Compensating"):
                self.task_progress.setRange(0,0)
            if self._task_name in ("NC export","Double-sided NC export","CAM Autolevel") and phase.startswith("NC progress "):
                number=phase.split("%",1)[0].removeprefix("NC progress ")
                if number.isdigit():
                    self.task_progress.setRange(0,100)
                    self.task_progress.setValue(min(100,int(number)))

    @Slot()
    def update_task_clock(self):
        self.task_elapsed.setText(f"{monotonic()-self._task_started:.1f} s")

    @Slot()
    def finish_task(self):
        worker=self._worker
        if worker is None:
            return
        # finished can be emitted before native thread-local cleanup ends.
        # Join before publishing results or allowing another task/window close.
        worker.wait()
        error=worker.error
        view_started=monotonic()
        try:
            if error is None:
                self.task_status.setText(f"{self._task_name}: updating view...")
                self._task_apply(worker.result)
        except Exception as exc:
            error=str(exc) or type(exc).__name__
        view_seconds=monotonic()-view_started
        self._task_timer.stop()
        self.update_task_clock()
        total_seconds=monotonic()-self._task_started
        if self._task_name in ("Import","CAM","Project open","Project save","NC export","CAM JSON export"):
            from pcb_studio.infrastructure.persistence.performance import record_run
            outcome="failed" if error is not None else "complete"
            cache_status=worker.cache_status
            counts={}
            if error is None and self._task_name in ("CAM","Project open"):
                if self._task_name=="CAM":
                    cache_status=worker.result[2]
                if self.cam_job is not None:
                    codes={d.code for d in self.cam_job.diagnostics}
                    if "no_isolation_paths" in codes:
                        outcome="no_isolation"
                    elif codes & {"isolation_pass_rejected","isolation_tool_rejected"}:
                        outcome="partial"
                    counts=dict(stages=len(self.cam_job.stages),
                                isolation_paths=sum(s.feature_count for s in self.cam_job.stages
                                                    if s.operation=="isolation"))
            record_run(operation=self._task_name,outcome=outcome,cache_status=cache_status,
                       worker_s=worker.seconds,view_update_s=view_seconds if error is None else None,
                       total_s=total_seconds,**worker.metrics,**counts)
        elif self._task_name=="Double-sided CAM":
            from pcb_studio.infrastructure.persistence.performance import record_run
            job=self.double_cam_job if error is None else None
            counts=dict(stages=sum(len(p.stages) for p in job.phases),
                        isolation_paths=sum(s.feature_count for p in job.phases for s in p.stages
                                            if s.operation=="isolation")) if job is not None else {}
            outcome=("failed" if error is not None else
                     "partial" if job is not None and not job.isolation_complete else "complete")
            record_run(operation=self._task_name,outcome=outcome,
                       cache_status=worker.result[1] if job is not None else None,
                       worker_s=worker.seconds,view_update_s=view_seconds if error is None else None,
                       total_s=total_seconds,**worker.metrics,**counts)
            if error is None:
                self.message.setText(self.message.text()+f" | View update {view_seconds:.2f} s")
        self.task_progress.setRange(0,100)
        self.task_progress.setValue(0 if error is not None else 100)
        if error is not None:
            self.message.setText(f"{self._task_name} failed: {error}")
            self.task_status.setText(f"{self._task_name}: failed")
        else:
            self.task_status.setText(f"{self._task_name}: complete")
        self._worker=None
        self._task_apply=None
        worker.deleteLater()
        self.refresh()
        if error is None:
            self.apply_graphics_mode()

    def fit_board_view(self):
        if self._gpu_view is not None:
            self._gpu_view.fit()
        else:
            self.board.fit_view()

    def update_gpu_inspection(self,*_):
        if self._gpu_view is not None:
            self._gpu_view.inspection.refresh()

    def leave_gpu_view(self):
        view=self._gpu_view
        self._gpu_view=None
        if view is not None:
            self.views.setCurrentWidget(self.board)
            view.close()
        self.graphics_status.setText("Active: QPainter")
        self.grid.setEnabled(True)
        if view is not None:
            self.cursor.setText("Cursor: —")

    def cpu_profile_changed(self,*_):
        self.board.isolation_raster_mode=self.cpu_profile.currentData()
        self.board.update()

    def graphics_mode_changed(self,*_):
        self.leave_gpu_view()
        self._graphics_failed=False
        if self._gpu_worker is not None:
            self.graphics_status.setText("Active: QPainter | Waiting for current preparation to finish")
        self.apply_graphics_mode()

    def graphics_probe_finished(self,caps,reason):
        self._graphics_checked=True
        self._graphics_caps=caps
        self._graphics_reason=reason
        self.apply_graphics_mode()

    def apply_graphics_mode(self):
        from pcb_studio.presentation.graphics_policy import select_renderer
        if self.busy or self.project is None or self.cam_geometry is None or self.double_view_active():
            return
        mode=self.graphics_mode.currentData()
        count=sum(len(p) for s in self.cam_geometry["stages"] if s["operation"]=="isolation"
                  for p in s["paths"])
        decision,reason=select_renderer(mode,count,self._graphics_caps)
        if decision=="probe" and self._graphics_checked:
            decision,reason="cpu",self._graphics_reason
        if decision=="probe":
            self.graphics_status.setText("Active: QPainter | Checking OpenGL…")
            self.graphics_probe.start()
            return
        if decision=="cpu" or self._graphics_failed:
            self.leave_gpu_view()
            self.graphics_status.setText("Active: QPainter | "+("OpenGL scene failed; reselect mode to retry" if self._graphics_failed else reason))
            return
        if self._gpu_view is not None:
            return
        # Capture the exact current scene on the GUI thread. Worker receives
        # only read-only source geometry and value objects, never a QWidget.
        project,cam,frame,hidden=self.project,self.cam_geometry,self.work_frame,frozenset(self.board.hidden_layers)
        self._gpu_request=(project,cam,frame,hidden,mode)
        from pcb_studio.presentation.gpu_prepare import prepare_graphics,progress_label
        def task(report):
            return prepare_graphics(project,cam,frame,hidden,
                                    diagnostic=lambda name,**kw:report(progress_label(name,kw)))
        self._task_name="OpenGL preparation"
        self._task_started=monotonic()
        self.task_status.setText("OpenGL preparation: starting...")
        self.task_progress.setRange(0,0)
        self.graphics_status.setText("Active: QPainter | Preparing OpenGL…")
        self.update_task_clock()
        worker=TaskWorker(task,self)
        self._gpu_worker=worker
        worker.progress.connect(self.show_task_progress,Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(self.finish_gpu_preparation,Qt.ConnectionType.QueuedConnection)
        self._task_timer.start()
        self.refresh()
        worker.start()

    @Slot()
    def finish_gpu_preparation(self):
        worker=self._gpu_worker
        if worker is None:
            return
        project,cam,frame,hidden,mode=self._gpu_request
        valid=(self.project is project and self.cam_geometry is cam and
               self.work_frame==frame and frozenset(self.board.hidden_layers)==hidden
               and self.graphics_mode.currentData()==mode)
        error=worker.error
        try:
            if valid and error is None:
                # Native canvas, widgets and GL context must stay on the GUI thread.
                self.task_status.setText("OpenGL preparation: creating native context...")
                self.task_status.repaint()
                self.task_progress.repaint()
                self.install_gpu_view(worker.result)
        except Exception as exc:
            error=str(exc) or type(exc).__name__
        finally:
            self._task_timer.stop()
            self.update_task_clock()
            self._gpu_worker=None
            self._gpu_request=None
            worker.deleteLater()
            self.task_progress.setRange(0,100)
            self.task_progress.setValue(100 if valid and error is None else 0)
            self.refresh()
        if not valid:
            self.task_status.setText("OpenGL preparation: obsolete result discarded")
            self.apply_graphics_mode()
        elif error is not None:
            self.gpu_activation_failed(error)
            self.task_status.setText("OpenGL preparation: failed")
        else:
            self.task_status.setText("OpenGL preparation: complete")

    def install_gpu_view(self,prepared):
        from pcb_studio.presentation.embedded_gpu import EmbeddedGPUView
        self._gpu_view=EmbeddedGPUView(self.views,self.project,self.cam_geometry,
                                       self.work_frame,self.board.hidden_layers,
                                       board=self.board,prepared=prepared)
        self.graphics_status.setText("Active: OpenGL | "+self._graphics_caps.renderer[:100])
        self.grid.setEnabled(True)
        self.cursor.setText("Work X —  Y —")
        self.update_gpu_inspection()
        self.message.setText("Experimental embedded OpenGL | OFFLINE ONLY")

    def gpu_activation_failed(self,exc):
        self.leave_gpu_view()
        self._graphics_failed=True
        self.graphics_status.setText("Active: QPainter | OpenGL scene failed")
        self.message.setText(f"OpenGL unavailable: {exc}. QPainter remains active.")

    def sync_gpu_view(self):
        if self._gpu_worker is not None:
            # Completion compares the current request and discards stale results.
            return
        if self._gpu_view is not None:
            # A new scene captures all layer visibility and the current frame.
            # Never leave an obsolete scene visible after a project change.
            self.leave_gpu_view()
            self.apply_graphics_mode()

    def open_gpu_preview(self):
        if self.busy or self.cam_geometry is None:
            return
        from pcb_studio.presentation.gpu_launcher import open_gpu_snapshot
        self.message.setText(open_gpu_snapshot(self))

    def open_cache_manager(self):
        if self.busy:
            return
        from pcb_studio.presentation.cache_dialog import CacheDialog
        CacheDialog(self._cam_cache_hits,self._cam_cache_misses,self).exec()

    def closeEvent(self,event):
        if self.busy:
            self.task_status.setText(f"{self._task_name}: working — close after completion")
            event.ignore()
        else:
            self.graphics_probe.close()
            self.leave_gpu_view()
            super().closeEvent(event)

    def load_demo(self):
        try:
            data=self.demo_loader()
        except Exception as exc:
            self.message.setText(f"Demo load failed: {exc}. Install CAM dependencies and use a source checkout.")
            return
        self.set_preview(data)

    def set_preview(self,data):
        self.clear_double_preview()
        self.leave_gpu_view()
        self.project=None
        self.cam_geometry=None
        self.cam_job=None
        self.project_sources=[]
        self.registration=None
        self.double_cam_job=None
        self.double_simulation=None
        self.double_cam_settings=None
        self.nc_settings=None
        self.work_frame=WorkFrame()
        self.work_label.setText("Work XY: demo coordinates")
        self.tab_count.setText("Tabs: demo")
        self.inspect_bar.hide()
        self.views.setCurrentWidget(self.canvas)
        self.data=data
        self.canvas.set_data(data)
        self.tree.clear()
        root=QTreeWidgetItem(self.tree,[data["name"]])
        self.stage.blockSignals(True)
        self.stage.clear()
        self.stage.addItem("All stages",None)
        for i,s in enumerate(data["stages"]):
            item=QTreeWidgetItem(root,[f'{s["label"]} / {s["tool"]}'])
            item.setForeground(0,QColor(s["color"]))
            self.stage.addItem(s["label"],i)
        root.setExpanded(True)
        self.stage.blockSignals(False)
        self.slider.setRange(0,len(data["events"]))
        self.slider.setValue(len(data["events"]))
        self.diagnostics.setText("Diagnostics:\n"+("\n".join(data["diagnostics"]) or "None reported"))
        self.message.setText(f'{data["moves"]} movements | Nominal centerlines only | Not manufacturing-ready')
        self.refresh()

    def open_import(self):
        dialog=ImportDialog(self)
        settings=None
        try:
            if dialog.exec()==QDialog.DialogCode.Accepted:
                settings=dialog.selection()
        finally:
            # Release reviewed bytes and Qt children after each modal session.
            # ImportDialog defers rejection until its scan worker has stopped.
            dialog.deleteLater()
        if settings is not None:
            self.start_import(**settings)

    def start_import(self,**settings):
        return self.start_task("Import",lambda report:import_inputs(report,**settings),self.apply_import)

    def apply_import(self,result):
        project,sources=result
        self.set_project(project)
        self.project_sources=sources
        self.refresh()

    def can_repair_outline(self):
        return (not self.busy and self.project is not None and self.project.outline is None
                and bool(self.project.open_outline_paths) and bool(self.project.outline_gaps_mm)
                and any(s["role"]=="outline" for s in self.project_sources))

    def open_outline_repair(self):
        if not self.can_repair_outline():
            return
        gaps=self.project.outline_gaps_mm
        answer=QMessageBox.question(self,"Repair board outline",
            f"{len(gaps)} unambiguous gaps detected. Largest: {max(gaps):.6f} mm.\n"
            "Join matching endpoints at their midpoint (maximum gap 0.025 mm). "
            "Original files and work XY will be preserved. Review the derived contour before fabrication.",
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer==QMessageBox.StandardButton.Yes:
            self.start_outline_repair()

    def start_outline_repair(self):
        if not self.can_repair_outline():
            return False
        project,sources,frame=self.project,self.project_sources,self.work_frame
        hidden=frozenset(self.board.hidden_layers)
        def apply(result):
            self.apply_import(result)
            self.set_work_frame(frame)
            self.board.hidden_layers=set(hidden)
            self.tree.blockSignals(True)
            root=self.tree.topLevelItem(0)
            for i in range(root.childCount()):
                item=root.child(i)
                key=item.data(0,Qt.ItemDataRole.UserRole)
                item.setCheckState(0,Qt.CheckState.Unchecked if key in hidden else Qt.CheckState.Checked)
            self.tree.blockSignals(False)
            self.sync_copper_view()
            self.board.update()
            self.message.setText("Board outline repaired | Work XY preserved | Review before offline CAM")
        return self.start_task("Outline repair",lambda report:repair_project_outline(report,project,sources),apply)

    def import_files(self, *, name, top="", bottom="", outline="", drills=(), repair_outline=False, archive=""):
        try:
            result=import_inputs(None,name=name,top=top,bottom=bottom,outline=outline,drills=drills,repair_outline=repair_outline,archive=archive)
        except Exception as exc:
            self.message.setText(f"Import failed: {exc}")
            return False
        self.apply_import(result)
        return True

    def set_project(self,project):
        self.clear_double_preview()
        self.leave_gpu_view()
        self.data=None
        self.project=project
        self.project_sources=[]
        self.registration=None
        self.double_cam_job=None
        self.double_simulation=None
        self.double_cam_settings=None
        self.nc_settings=None
        self.tab_count.setText("Tabs: CAM not planned")
        self.cam_geometry=None
        self.cam_job=None
        self.measure.setChecked(False)
        self.pick_zero.setChecked(False)
        self.board.set_project(project)
        self.set_work_frame(corner_frame(self.outline_bounds()) if project.outline else WorkFrame())
        self.inspect_bar.show()
        self.views.setCurrentWidget(self.board)
        self.tree.blockSignals(True)
        self.tree.clear()
        root=QTreeWidgetItem(self.tree,[project.name])
        entries=[(("copper",i),f"{layer.side.title()} copper / {len(layer.polygons)} polygons")
                 for i,layer in enumerate(project.copper)]
        entries += [(("drill",i),f"Drill layer / {len(layer.drills)} holes / {len(layer.slots)} slots")
                    for i,layer in enumerate(project.drills)]
        if project.outline:
            label=f"Panel outline / {len(project.outline.boards)} boards" if isinstance(project.outline,PanelOutline) else "Board outline"
            entries.append((("outline",0),label))
        elif project.open_outline_paths:
            entries.append((("outline",0),"Open outline — CAM blocked"))
        for key,label in entries:
            item=QTreeWidgetItem(root,[label])
            item.setData(0,Qt.ItemDataRole.UserRole,key)
            item.setCheckState(0,Qt.CheckState.Checked)
        root.setExpanded(True)
        self.tree.blockSignals(False)
        self.sync_copper_view()
        self.slider.setRange(0,0)
        self.stage.clear()
        self.stage.addItem("No CAM plan",None)
        self.coords.setText("X  —\nY  —\nZ  —")
        self.detail.setText("Imported geometry only")
        self.diagnostics.setText("CAM not planned"+("\nOutline not supplied" if project.outline is None else ""))
        if isinstance(project.outline,PanelOutline):
            self.detail.setText(f"Panel: {len(project.outline.boards)} boards")
            self.diagnostics.setText("CAM not planned | Use Plan CAM preview for all boards")
            self.message.setText("Panel imported | No toolpaths generated | OFFLINE ONLY")
        else:
            self.message.setText("Import complete | No toolpaths generated | Not manufacturing-ready")
        if project.open_outline_paths:
            gaps=", ".join(f"{g:.6f}" for g in project.outline_gaps_mm)
            self.diagnostics.setText(f"Open outline gaps (mm): {gaps}. CAM blocked. Use Repair board outline to plan offline.")
            self.message.setText("PCB imported with open outline | CAM blocked | Review diagnostics")
        elif getattr(project.outline,"repair_gaps_mm",()):
            gaps=", ".join(f"{g:.6f}" for g in project.outline.repair_gaps_mm)
            self.diagnostics.setText(f"Approved endpoint corrections (mm): {gaps}. Derived outline; review before fabrication.")
            self.message.setText("PCB imported with approved outline correction | OFFLINE ONLY")
        self.refresh()

    def outline_bounds(self):
        xs,ys=zip(*(xy for board in outline_boards(self.project.outline) for xy in board.exterior))
        return min(xs),min(ys),max(xs),max(ys)

    def inspection_bounds(self):
        """Nominal XY references only; never authorize CAM from an open profile."""
        if self.project is None:
            return None
        if self.project.outline is not None:
            return self.outline_bounds()
        if self.project.open_outline_paths:
            xs,ys=zip(*(xy for chain in self.project.open_outline_paths for xy in chain))
            return min(xs),min(ys),max(xs),max(ys)
        return None

    def can_set_inspection_origin(self):
        return (not self.busy and not self.double_view_active()
                and self.board.viewport is not None and self.inspection_bounds() is not None)

    def set_work_frame(self,frame):
        self.work_frame=frame
        self.board.set_work_frame(frame)
        x,y=frame.origin
        self.work_label.setText(f"Work X0 Y0 = source ({x:.3f}, {y:.3f}) mm | Mirror: {frame.mirror}")
        self.sync_gpu_view()

    def pick_work_origin(self,xy):
        self.pick_zero.setChecked(False)
        if not self.can_set_inspection_origin():
            return
        self.set_work_frame(WorkFrame(tuple(xy),self.work_frame.mirror))
        self.message.setText("Selected point is provisional work X0 Y0 | Open outline | CAM blocked"
                             if self.project.outline is None else
                             "Selected point is work X0 Y0 | View refitted | Re-export JSON and NC")

    def open_work_frame(self):
        if not self.can_set_inspection_origin():
            return
        stock=tuple(self.cam_geometry["stock_bounds"]) if self.cam_geometry else None
        dialog=WorkFrameDialog(self.inspection_bounds(),stock,self.work_frame,self)
        if self.project.outline is None:
            dialog.setWindowTitle("Work XY setup — provisional open outline (offline)")
        if dialog.exec()==QDialog.DialogCode.Accepted:
            self.set_work_frame(dialog.selection())
            self.message.setText("Provisional work XY updated | Open outline | CAM blocked"
                                 if self.project.outline is None else
                                 "Work XY updated | View refitted | Re-export JSON and NC")

    def can_plan_double_side(self):
        return (not self.busy and self.project is not None and self.project.outline is not None
                and {layer.side for layer in self.project.copper}=={"top","bottom"})

    def open_double_side_setup(self):
        if not self.can_plan_double_side():
            return
        stock=tuple(self.cam_geometry["stock_bounds"]) if self.cam_geometry else None
        dialog=DoubleSideDialog(self.outline_bounds(),self,stock_bounds=stock,settings=self.registration)
        if dialog.exec()==QDialog.DialogCode.Accepted:
            settings=dialog.selection()
            if settings!=self.registration:
                self.clear_double_preview()
                self.double_cam_job=None
                self.double_simulation=None
                self.double_cam_settings=None
            self.registration=settings
            self.refresh()
            self.message.setText("Nominal fixture configured | Save project to retain | Work XY and CAM unchanged")

    def open_double_cam(self):
        if not self.can_plan_double_side() or self.registration is None:
            return
        try:
            dialog=DoubleCamDialog(self.project,self.registration,self,settings=self.double_cam_settings)
        except ValueError as exc:
            self.message.setText(f"Double-sided CAM editor: {exc}")
            return
        if dialog.exec()==QDialog.DialogCode.Accepted:
            self.start_double_cam(**dialog.selection())

    def start_double_cam(self,**settings):
        if not self.can_plan_double_side() or self.registration is None:
            return False
        from pcb_studio.infrastructure.cam.double_side_cache import DoubleCamSettings, plan_cached_double_cam
        try:
            recipe=DoubleCamSettings(**settings)
        except (ValueError,TypeError) as exc:
            self.message.setText(f"Double-sided CAM settings failed: {exc}")
            return False
        project,registration,sources=self.project,self.registration,self.project_sources
        # A failed replan must not leave a previous plan looking current.
        self.clear_double_preview()
        self.double_cam_job=None
        self.double_simulation=None
        self.double_cam_settings=None
        return self.start_task("Double-sided CAM",
            lambda report:plan_cached_double_cam(project,sources,registration,recipe,progress=report),
            lambda result:self.apply_double_cam(result,recipe))

    def apply_double_cam(self,result,recipe):
        job,cache_status,seconds=result
        self.double_cam_job=job
        self.double_cam_settings=recipe
        status="planned" if job.isolation_complete else "incomplete — review rejected isolation"
        message=f"Double-sided CAM {status} | {cache_status} | {seconds:.2f} s | OFFLINE ONLY"
        try:
            self.show_double_preview()
        except Exception as exc:
            message+=f" | Preview unavailable: {exc}. Plan retained; use View Double-Sided CAM to retry."
        self.message.setText(message)
        self.refresh()

    def double_view_active(self):
        return self._double_panel is not None and self.views.currentWidget() is self._double_panel

    def clear_double_preview(self):
        self._double_nc_folder=None
        panel=self._double_panel
        if panel is not None:
            if self.double_view_active():
                self.views.setCurrentWidget(self.board)
                self.inspect_bar.setVisible(self.project is not None)
                self.restore_pcb_status()
            self._double_panel=None
            self.views.removeWidget(panel)
            panel.deleteLater()

    def restore_pcb_status(self):
        x,y=self.work_frame.origin
        self.work_label.setText(f"Work X0 Y0 = source ({x:.3f}, {y:.3f}) mm | Mirror: {self.work_frame.mirror}")
        if self.cam_geometry is None:
            self.detail.setText("Imported geometry only")
            self.diagnostics.setText("CAM not planned for single-face view")
            self.tab_count.setText("Tabs: single-face CAM not planned")
        else:
            data=self.cam_geometry
            self.detail.setText(f'CAM geometry / {data["side"]} / {len(data["stages"])} stages')
            self.diagnostics.setText("Diagnostics:\n"+("\n".join(
                f'{d["code"]}: {d["detail"]}' for d in data["diagnostics"]) or "None reported"))
            count=len(data["tab_gaps"])
            self.tab_count.setText(f'Tabs: {count} | {data["settings"]["tab_width_mm"]:g} mm each'
                                   if count else 'Tabs: 0 — NO HOLDING TABS')
        self.graphics_status.setText("Active: QPainter")

    def show_pcb_view(self):
        if self.busy or self.project is None:
            return
        self.views.setCurrentWidget(self.board)
        self.inspect_bar.show()
        self.restore_pcb_status()
        self.refresh()
        self.apply_graphics_mode()

    def show_double_preview(self):
        if self.double_cam_job is None:
            return
        self.leave_gpu_view()
        if self._double_panel is None:
            panel=DoubleCamPanel(self.project,self.double_cam_job,self.views)
            self.views.addWidget(panel)
            self._double_panel=panel
            panel.phase.currentIndexChanged.connect(self.update_double_frame_label)
        self.views.setCurrentWidget(self._double_panel)
        self.update_double_frame_label()
        self.inspect_bar.hide()
        job=self.double_cam_job
        self.detail.setText("Double-sided CAM / separate fixture phases")
        self.diagnostics.setText(f"{len(job.diagnostics)} CAM diagnostics — see Diagnostics in the phase view.")
        self.tab_count.setText(f"Double CAM tabs: {len(job.bottom_job.cutout.tab_gaps)}")
        self.graphics_status.setText("Active: QPainter | Double-sided fixture preview")
        self.refresh()

    def update_double_frame_label(self,*_):
        if self.double_view_active() and self.double_cam_job is not None:
            phase=self.double_cam_job.phases[self._double_panel.phase.currentIndex()]
            x,y=phase.frame.origin
            self.work_label.setText(f"{phase.face.upper()} fixture XY | source zero ({x:.3f}, {y:.3f}) mm | Mirror: {phase.frame.mirror}")

    def open_double_cam_preview(self):
        if self.busy or self.double_cam_job is None:
            return
        try:
            self.show_double_preview()
        except Exception as exc:
            self.message.setText(f"Double-sided preview unavailable: {exc} | Plan retained")

    def open_cam(self):
        if self.project is None or self.project.outline is None:
            return
        dialog=CamDialog(self.project,self,frame=self.work_frame)
        if self.cam_geometry is not None:
            s=self.cam_geometry['settings']
            dialog.side.setCurrentIndex(dialog.side.findData(self.cam_geometry['side']))
            dialog.diameter.setValue(s['effective_isolation_diameter_mm'])
            dialog.target.setValue(s['target_width_mm'])
            dialog.passes.setValue(s['passes'])
            dialog.mode.setCurrentIndex(dialog.mode.findData(s.get('isolation_mode','legacy')))
            dialog.overlap.setValue(s['overlap']*100)
            dialog.cutter.setValue(s['cutout_diameter_mm'])
            dialog.margin.setValue(s['stock_margin_mm'])
            dialog.width.setValue(s['tab_width_mm'])
            dialog.anchors.setText('; '.join(f'{x!r},{y!r}' for x,y in s['tab_anchors']))
        result=dialog.exec()
        if result==CamDialog.PLAN_BOTH:
            if not self.can_plan_double_side():
                return
            if self.registration is None:
                self.open_double_side_setup()
            if self.registration is not None:
                self.open_double_cam()
            return
        if result==QDialog.DialogCode.Accepted:
            try:
                settings=dialog.selection()
            except ValueError as exc:
                self.message.setText(f"CAM settings failed: {exc}")
                return
            self.start_cam(residual_workers=dialog.residual_worker_selection(),**settings)

    def start_cam(self,*,residual_workers=1,**settings):
        from pcb_studio.infrastructure.cam.project_file import plan_cached_cam
        project,sources=self.project,self.project_sources
        return self.start_task("CAM",lambda report:plan_cached_cam(project,sources,progress=report,
                               residual_workers=residual_workers,**settings),
                               lambda result:self.apply_cached_cam(result,residual_workers=residual_workers))

    def generate_cam(self,*,residual_workers=1,**settings):
        try:
            from pcb_studio.infrastructure.cam.project_file import plan_cached_cam
            result=plan_cached_cam(self.project,self.project_sources,residual_workers=residual_workers,**settings)
        except Exception as exc:
            self.message.setText(f"CAM preview failed: {exc}")
            return False
        self.apply_cached_cam(result,residual_workers=residual_workers)
        return True

    def apply_cached_cam(self,result,*,residual_workers=1):
        cam,job,status,seconds=result
        self.apply_cam(cam,job)
        if status=="CAM cache hit":
            self._cam_cache_hits+=1
        elif status.startswith("CAM cache "):
            self._cam_cache_misses+=1
        detail=(" | Cached geometry; no CAM recalculation" if status=="CAM cache hit" else
                f" | Residual workers: {residual_workers}")
        self.message.setText(self.message.text()+f" | {status} | Worker {seconds:.2f} s"+detail)

    def apply_cam(self,result,job):
        self.leave_gpu_view()
        self.views.setCurrentWidget(self.board)
        self.inspect_bar.show()
        if self.cam_geometry and self.cam_geometry['side']!=result['side']:
            # Explicitly select reflection again for the new side.
            self.set_work_frame(WorkFrame(self.work_frame.origin))
        self.cam_geometry=result
        self.cam_job=job
        self.nc_settings=None
        count=len(result['tab_gaps'])
        self.tab_count.setText(f'Tabs: {count} | {result["settings"]["tab_width_mm"]:g} mm each' if count else 'Tabs: 0 — NO HOLDING TABS')
        self.tab_count.setStyleSheet('color: #ff668c; font-weight: bold;')
        self.board.set_cam(result)
        root=self.tree.topLevelItem(0)
        self.tree.blockSignals(True)
        for i in reversed(range(root.childCount())):
            key=root.child(i).data(0,Qt.ItemDataRole.UserRole)
            if key and key[0]=="cam":
                root.takeChild(i)
        for i,s in enumerate(result["stages"]):
            item=QTreeWidgetItem(root,[f'{s["operation"]} / {s["diameter_mm"]:g} mm / {s["feature_count"]}'])
            item.setData(0,Qt.ItemDataRole.UserRole,("cam",i))
            item.setCheckState(0,Qt.CheckState.Checked)
        # Hide the opposite copper layer, not its underlying data.
        for i,layer in enumerate(self.project.copper):
            key=("copper",i)
            if layer.side!=result["side"]:
                self.board.hidden_layers.add(key)
            else:
                self.board.hidden_layers.discard(key)
            root.child(i).setCheckState(0,Qt.CheckState.Unchecked if key in self.board.hidden_layers else Qt.CheckState.Checked)
        root.setExpanded(True)
        self.tree.blockSignals(False)
        self.sync_copper_view()
        self.board.update()
        self.detail.setText(f'CAM geometry / {result["side"]} / {len(result["stages"])} stages')
        self.diagnostics.setText("Diagnostics:\n"+("\n".join(f'{d["code"]}: {d["detail"]}' for d in result["diagnostics"]) or "None reported"))
        codes={d["code"] for d in result["diagnostics"]}
        status=("CAM preview failed — no isolation paths" if "no_isolation_paths" in codes else
                "CAM preview partial — rejected isolation pass/tool" if codes & {"isolation_pass_rejected","isolation_tool_rejected"} else
                "CAM preview complete with diagnostics" if codes else "CAM preview complete")
        self.message.setText(f'{status} | {count} holding tabs | residual {result["isolation_residual_mm2"]:.4f} mm2 | OFFLINE ONLY')
        self.refresh()
        self.apply_graphics_mode()
        return True

    def write_cam_json(self,path):
        if self.cam_geometry is None:
            raise ValueError("No CAM preview")
        if not str(path).lower().endswith(".cam.json"):
            raise ValueError("Use .cam.json for offline geometry")
        write_geometry(path,self.cam_geometry,self.work_frame)

    def export_cam(self):
        if self.busy:
            return
        if self.double_view_active():
            job=self.double_cam_job
            if job is None:
                return
            path,_=QFileDialog.getSaveFileName(self,"Export both faces (offline)","double-preview.cam.json","CAM geometry (*.cam.json)")
            if path:
                path=path if path.lower().endswith(".cam.json") else path+".cam.json"
                self.start_task("CAM JSON export",lambda report:write_double_geometry(path,job,report),
                    lambda _:self.message.setText("Double-sided CAM JSON exported | Both faces and fixture frames | Not G-code"))
            return
        if self.cam_geometry is None:
            return
        path,_=QFileDialog.getSaveFileName(self,"Export offline CAM geometry","preview.cam.json","CAM geometry (*.cam.json)")
        if path:
            path=path if path.lower().endswith(".cam.json") else path+".cam.json"
            data,frame=self.cam_geometry,self.work_frame
            def task(report):
                report("Transforming and writing CAM JSON")
                write_geometry(path,data,frame)
            self.start_task("CAM JSON export",task,
                lambda _:self.message.setText("CAM JSON exported | Not G-code or a machine program"))

    def view_saved_height_map(self):
        if not self.busy:
            from pcb_studio.presentation.height_map_dialog import open_saved_map
            open_saved_map(self)

    def open_autolevel(self):
        if self.busy:
            return
        from pcb_studio.presentation.autolevel_dialog import AutolevelDialog
        bounds=self.work_frame.bounds(self.outline_bounds()) if self.project is not None and self.project.outline is not None else None
        AutolevelDialog(self,outline_bounds=bounds).exec()

    def open_grbl_monitor(self):
        if self.busy:
            return
        from pcb_studio.presentation.grbl_monitor_dialog import GrblMonitorDialog
        dialog=GrblMonitorDialog(self)
        if dialog.exec()==QDialog.DialogCode.Accepted and dialog.settings:
            self.machine_profile_snapshot=("GRBL controller",dialog.settings)
            self.open_machine_profile()

    def open_grbl_inspector(self):
        if self.busy:
            return
        from pcb_studio.presentation.grbl_inspector_dialog import GrblInspectorDialog
        dialog=GrblInspectorDialog(self)
        if dialog.exec()==QDialog.DialogCode.Accepted and dialog.inspection is not None:
            self.machine_profile_snapshot=("GRBL controller "+dialog.inspection.port,dialog.inspection.settings)
            self.open_machine_profile()

    def open_machine_profile(self):
        if self.busy:
            return
        from pcb_studio.presentation.machine_profile_dialog import MachineProfileDialog
        dialog=MachineProfileDialog(self.double_simulation,self,snapshot=self.machine_profile_snapshot)
        if dialog.exec()==QDialog.DialogCode.Accepted:
            self.machine_profile_snapshot=dialog.snapshot()

    def open_grbl_center(self):
        if self.busy:
            return
        from pcb_studio.presentation.grbl_control_center import GrblControlCenter
        GrblControlCenter(self).exec()

    def open_double_simulation(self):
        if self.busy or self.double_cam_job is None:
            return
        directory=QFileDialog.getExistingDirectory(self,"Select exported double-sided NC preview folder",
                                                  str(self._double_nc_folder or ""))
        if directory:
            self.start_double_simulation(directory)

    def start_double_simulation(self,directory):
        if self.busy or self.double_cam_job is None or not self.double_cam_job.isolation_complete:
            return False
        from pcb_studio.infrastructure.cam.double_side_simulation import load_double_simulation
        job=self.double_cam_job
        self.double_simulation=None
        return self.start_task("Double-sided NC verification",
            lambda report:load_double_simulation(directory,job,progress=report),
            self.apply_double_simulation)

    def apply_double_simulation(self,simulation):
        self.double_simulation=simulation
        self.message.setText("NC readback verified | Play Verified NC Simulation | OFFLINE ONLY")

    def show_double_simulation(self):
        if self.busy or self.double_simulation is None or self.double_cam_job is None:
            return
        from pcb_studio.presentation.double_sim_dialog import DoubleSimulationDialog
        DoubleSimulationDialog(self.project,self.double_cam_job,self.double_simulation,self).exec()

    def open_double_nc(self):
        if self.busy or self.double_cam_job is None or not self.double_cam_job.isolation_complete:
            return
        from pcb_studio.infrastructure.cam.double_side_nc import face_jobs
        try:
            top,bottom=face_jobs(self.double_cam_job)
            top_dialog=NcDialog(top,self,frame=self.double_cam_job.registration.top)
            top_dialog.setWindowTitle("Top isolation NC preview — DO NOT RUN")
            top_dialog.export_button.setText("Next: Bottom settings")
            if top_dialog.exec()!=QDialog.DialogCode.Accepted:
                return
            top_setup,top_settings=top_dialog.selection()
            bottom_dialog=NcDialog(bottom,self,frame=self.double_cam_job.registration.bottom)
            bottom_dialog.setWindowTitle("Bottom and shared NC previews — DO NOT RUN")
            bottom_dialog.thickness.setValue(top_setup.thickness_mm)
            bottom_dialog.thickness.setEnabled(False)
            if bottom_dialog.exec()!=QDialog.DialogCode.Accepted:
                return
            bottom_setup,bottom_settings=bottom_dialog.selection()
        except ValueError as exc:
            self.message.setText(f"Double-sided NC settings failed: {exc}")
            return
        directory=QFileDialog.getExistingDirectory(self,"Export double-sided offline NC previews")
        if directory:
            self.start_double_nc_export(directory,top_setup,top_settings,bottom_setup,bottom_settings)

    def start_double_nc_export(self,directory,top_setup,top_settings,bottom_setup,bottom_settings):
        if self.busy or self.double_cam_job is None or not self.double_cam_job.isolation_complete:
            return False
        from pcb_studio.infrastructure.cam.double_side_nc import export_double_side_nc
        job=self.double_cam_job
        self.double_simulation=None
        self._double_nc_folder=None
        top_settings,bottom_settings=tuple(top_settings),tuple(bottom_settings)
        return self.start_task("Double-sided NC export",
            lambda report:export_double_side_nc(directory,job,top_setup,top_settings,
                                                 bottom_setup,bottom_settings,progress=report),
            self.apply_double_nc_export)

    def apply_double_nc_export(self,folder):
        self._double_nc_folder=folder
        self.message.setText(f"NC previews saved: {folder} | Next: Verify / Load NC, then View / Play NC | DO NOT RUN")

    def open_cam_autolevel(self):
        if self.busy or self.cam_job is None:
            return
        from PySide6.QtWidgets import QInputDialog
        from pcb_studio.domain.height_map_file import load_map
        dialog=NcDialog(self.cam_job,self,frame=self.work_frame,saved=self.nc_settings,
                        arcs_available=self.project is not None)
        dialog.setWindowTitle("Autolevel — isolation process settings")
        dialog.export_button.setText("Next: select isolation stage")
        if dialog.exec()!=QDialog.DialogCode.Accepted:
            return
        try:
            setup,settings=dialog.selection()
        except ValueError as exc:
            self.message.setText("NC settings failed: "+str(exc))
            return
        indices=[i for i,s in enumerate(self.cam_job.stages) if s.operation=="isolation"]
        if not indices:
            return
        names=[f"Stage {i+1} — {self.cam_job.copper_side} isolation, {self.cam_job.stages[i].diameter_mm:g} mm" for i in indices]
        choice,ok=QInputDialog.getItem(self,"Isolation stage","Select tool/stage for offline compensation",names,0,False)
        if not ok:
            return
        filename,_=QFileDialog.getOpenFileName(self,"Select map of SAME PCB face, work origin and fixture",
                                               "","Height map (*.json)")
        if not filename:
            return
        try:
            snapshot=load_map(filename)
        except (ValueError,OSError) as exc:
            self.message.setText("Height map rejected: "+str(exc))
            return
        self.start_cam_autolevel(setup,settings,indices[names.index(choice)],snapshot,**dialog.interpolation_selection())

    def start_cam_autolevel(self,setup,settings,index,snapshot,*,interpolation="linear",arc_tolerance=.001):
        if self.busy or self.cam_job is None or self.cam_geometry is None:
            return False
        from pcb_studio.infrastructure.cam.autolevel_workflow import review_cam_stage
        try:
            options=self._nc_interpolation(interpolation,arc_tolerance)
        except ValueError as exc:
            self.message.setText("NC settings failed: "+str(exc))
            return False
        job,frame=self.cam_job,self.work_frame
        settings=tuple(settings)
        start=tuple(self.cam_geometry["stock_bounds"][:2])
        return self.start_task("CAM Autolevel",
            lambda report:review_cam_stage(job,setup,settings,index,snapshot,start_xy=start,frame=frame,
                                           progress=report,**options),
            self.apply_cam_autolevel)

    def apply_cam_autolevel(self,result):
        self.message.setText("CAM isolation compensated and checked — offline only.")
        # Present after finish_task releases the main-window busy state.
        QTimer.singleShot(0,lambda:self.show_cam_autolevel(result))

    def show_cam_autolevel(self,result):
        from pcb_studio.presentation.autolevel_review_dialog import CompensationDialog
        dialog=CompensationDialog(result.snapshot,self)
        dialog.set_cam_result(result)
        dialog.exec()

    def open_nc(self):
        if self.busy:
            return
        if self.double_view_active():
            self.open_double_nc()
            return
        if self.cam_job is None:
            return
        dialog=NcDialog(self.cam_job,self,frame=self.work_frame,saved=self.nc_settings,
                        arcs_available=self.project is not None)
        if dialog.exec()!=QDialog.DialogCode.Accepted:
            return
        try:
            setup,settings=dialog.selection()
        except ValueError as exc:
            self.message.setText(f"NC settings failed: {exc}")
            return
        directory=QFileDialog.getExistingDirectory(self,"Export offline NC previews to folder")
        if directory:
            self.start_nc_export(directory,setup,settings,**dialog.interpolation_selection())

    def _nc_interpolation(self,interpolation,arc_tolerance):
        if interpolation=="linear":
            return {}
        if interpolation!="arcs" or self.project is None:
            raise ValueError("Circular preview requires the imported PCB project")
        return dict(arc_project=self.project,arc_tolerance=arc_tolerance)

    def start_nc_export(self,directory,setup,settings,*,interpolation="linear",arc_tolerance=0.001):
        from pcb_studio.infrastructure.cam.nc_stage_preview import export_stage_nc
        if self.cam_job is None or self.busy:
            return False
        try:
            options=self._nc_interpolation(interpolation,arc_tolerance)
        except ValueError as exc:
            self.message.setText(f"NC settings failed: {exc}")
            return False
        job,frame=self.cam_job,self.work_frame
        start=tuple(self.cam_geometry["stock_bounds"][:2])
        settings=tuple(settings)
        def task(report):
            return export_stage_nc(directory,job,setup,settings,start_xy=start,frame=frame,progress=report,**options)
        return self.start_task("NC export",task,
            lambda folder:self.apply_nc_export(folder,setup,settings,interpolation=interpolation))

    def apply_nc_export(self,folder,setup,settings,*,interpolation="linear"):
        self.nc_settings=(setup,tuple(settings))
        mode="Experimental G1/G2/G3" if interpolation=="arcs" else "Linear G1"
        self.message.setText(f"Offline NC previews saved: {folder} | {mode} | DO NOT RUN ON CNC")

    def write_nc_previews(self,directory,setup,settings,*,interpolation="linear",arc_tolerance=0.001):
        try:
            from pcb_studio.infrastructure.cam.nc_stage_preview import export_stage_nc
            if self.cam_job is None:
                raise ValueError("No CAM geometry planned")
            folder=export_stage_nc(directory,self.cam_job,setup,settings,
                                  start_xy=tuple(self.cam_geometry["stock_bounds"][:2]),frame=self.work_frame,
                                  **self._nc_interpolation(interpolation,arc_tolerance))
        except Exception as exc:
            self.message.setText(f"NC preview failed: {exc}")
            return None
        self.apply_nc_export(folder,setup,settings,interpolation=interpolation)
        return folder

    def write_project(self,path):
        from pcb_studio.infrastructure.cam.project_file import save_project
        save_project(path,self.project,self.project_sources,self.work_frame,self.cam_geometry,self.nc_settings,job=self.cam_job,registration=self.registration,double_cam_settings=self.double_cam_settings)

    def read_project(self,path):
        try:
            from pcb_studio.infrastructure.cam.project_file import load_project
            result=load_project(path,with_cache_status=True,with_registration=True,with_double_cam=True)
        except Exception as exc:
            self.message.setText(f"Project open failed: {exc}")
            return False
        self.apply_restored_project(result)
        return True

    def start_open_project(self,path):
        from pcb_studio.infrastructure.cam.project_file import load_project
        return self.start_task('Project open',lambda report:load_project(path,progress=report,with_cache_status=True,with_registration=True,with_double_cam=True),self.apply_restored_project)

    def apply_restored_project(self,result):
        project,sources,frame,cam,job,nc,hit,registration,double_settings,double_job=result
        self.set_project(project)
        self.registration=registration
        self.double_cam_settings=double_settings
        self.double_cam_job=double_job
        self.project_sources=sources
        self.set_work_frame(frame)
        if cam is not None:
            self.apply_cam(cam,job)
        elif double_job is not None:
            self.apply_double_cam((double_job,"restored",0.0),double_settings)
        self.nc_settings=nc
        self.refresh()
        codes={d.code for d in job.diagnostics} if job is not None else set()
        warning=(" | CAM failed: no isolation paths" if "no_isolation_paths" in codes else
                 " | CAM partial: rejected isolation pass/tool" if codes & {"isolation_pass_rejected","isolation_tool_rejected"} else "")
        if "saved_nc_settings_discarded" in codes:
            warning+=" | Saved NC settings discarded; review tools"
        self.message.setText("Project restored | "+("Local cache hit" if hit else "Geometry/CAM recalculated")+warning+" | OFFLINE ONLY")

    def save_project_dialog(self):
        if not self.project_sources:
            return
        path,_=QFileDialog.getSaveFileName(self,"Save PCB project","project.pcbstudio.json","PCB Studio project (*.pcbstudio.json)")
        if path:
            from pcb_studio.infrastructure.cam.project_file import save_project
            path=path if path.lower().endswith(".pcbstudio.json") else path+".pcbstudio.json"
            args=(path,self.project,self.project_sources,self.work_frame,self.cam_geometry,self.nc_settings)
            job=self.cam_job
            registration=self.registration
            double_settings=self.double_cam_settings
            def task(report):
                report("Packing sources and writing project")
                save_project(*args,job=job,progress=report,registration=registration,double_cam_settings=double_settings)
            self.start_task("Project save",task,
                lambda _:self.message.setText("Project saved with embedded source files and settings"))

    def open_project_dialog(self):
        path,_=QFileDialog.getOpenFileName(self,"Open PCB project","","PCB Studio project (*.pcbstudio.json)")
        if path:
            self.start_open_project(path)

    def sync_copper_view(self):
        if self.project is None:
            return
        sides={layer.side for layer in self.project.copper}
        visible={layer.side for i,layer in enumerate(self.project.copper)
                 if ("copper",i) not in self.board.hidden_layers}
        self.copper_view.model().item(1).setEnabled("top" in sides)
        self.copper_view.model().item(2).setEnabled("bottom" in sides)
        mode="all" if visible==sides else next(iter(visible)) if len(visible)==1 else "custom"
        self.copper_view.setCurrentIndex(self.copper_view.findData(mode))

    def apply_copper_view(self,index):
        if self.project is None:
            return
        mode=self.copper_view.itemData(index)
        if mode not in ("all","top","bottom"):
            return
        if mode!="all" and not any(layer.side==mode for layer in self.project.copper):
            self.sync_copper_view()
            return
        root=self.tree.topLevelItem(0)
        previous=self.tree.blockSignals(True)
        try:
            for i in range(root.childCount()):
                item=root.child(i)
                key=item.data(0,Qt.ItemDataRole.UserRole)
                if not key or key[0]!="copper":
                    continue
                key=tuple(key)
                visible=mode=="all" or self.project.copper[key[1]].side==mode
                if visible:
                    self.board.hidden_layers.discard(key)
                else:
                    self.board.hidden_layers.add(key)
                item.setCheckState(0,Qt.CheckState.Checked if visible else Qt.CheckState.Unchecked)
        finally:
            self.tree.blockSignals(previous)
        self.sync_copper_view()
        self.board.update()
        self.sync_gpu_view()

    def layer_changed(self,item,column):
        if self.project is None:
            return
        key=item.data(0,Qt.ItemDataRole.UserRole)
        if key is not None:
            key=tuple(key)
            if item.checkState(0)==Qt.CheckState.Checked:
                self.board.hidden_layers.discard(key)
            else:
                self.board.hidden_layers.add(key)
            self.sync_copper_view()
            self.board.update()
            self.sync_gpu_view()

    def refresh(self,*_):
        self.grbl_center.setEnabled(not self.busy)
        self.machine_profile_button.setEnabled(not self.busy)
        self.grbl_inspector_button.setEnabled(not self.busy)
        self.grbl_monitor_button.setEnabled(not self.busy)
        self.saved_height_map_button.setEnabled(not self.busy)
        for button in (self.load,self.import_button,self.open_project_button,self.cache_manager):
            button.setEnabled(not self.busy)
        self.save_project_button.setEnabled(not self.busy and bool(self.project_sources))
        repairable=(self.project is not None and bool(self.project.open_outline_paths)
                    and bool(self.project.outline_gaps_mm))
        self.repair_outline_button.setVisible(repairable)
        self.repair_outline_button.setEnabled(self.can_repair_outline())
        can_origin=self.can_set_inspection_origin()
        self.work_setup.setEnabled(can_origin)
        self.plan_cam.setEnabled(not self.busy and self.project is not None and self.project.outline is not None)
        self.pick_zero.setEnabled(can_origin)
        if not can_origin and self.pick_zero.isChecked():
            self.pick_zero.setChecked(False)
        dual_active=self.double_view_active()
        self.double_toolbar.setVisible(self.project is not None and
            {layer.side for layer in self.project.copper}=={"top","bottom"})
        self.back_to_pcb.setEnabled(not self.busy and dual_active)
        self.tree.setEnabled(not dual_active)
        self.tree.setHeaderLabels(["PCB source layers (PCB view)" if dual_active else "Project / CAM stages"])
        self.playback_controls.setVisible(self.data is not None)
        self.save_cam.setText("Export CAM JSON (both)" if dual_active else "Export CAM JSON")
        self.save_nc.setText("Export NC preview (both)" if dual_active else "Export NC preview")
        self.save_cam.setEnabled(not self.busy and (self.double_cam_job is not None if dual_active else self.cam_geometry is not None))
        self.gpu_preview.setEnabled(not self.busy and not dual_active and self.cam_geometry is not None and
                                    any(s["operation"]=="isolation" for s in self.cam_geometry["stages"]))
        self.copper_view.setEnabled(not self.busy and not dual_active and self.project is not None)
        self.double_side_setup.setEnabled(self.can_plan_double_side())
        self.plan_double_cam.setEnabled(self.can_plan_double_side() and self.registration is not None)
        self.view_double_cam.setEnabled(not self.busy and self.double_cam_job is not None)
        self.export_double_nc.setEnabled(not self.busy and self.double_cam_job is not None
                                         and self.double_cam_job.isolation_complete)
        self.load_double_sim.setEnabled(self.export_double_nc.isEnabled())
        self.play_double_sim.setEnabled(not self.busy and self.double_simulation is not None)
        self.graphics_mode.setEnabled(not dual_active and self._worker is None and self.project is not None and self.cam_geometry is not None)
        self.cpu_profile.setEnabled(not dual_active and not self.busy and self.project is not None and self.cam_geometry is not None)
        nc_allowed=(self.cam_job is not None and
                    any(s.operation=="isolation" for s in self.cam_job.stages) and
                    not any(d.code in ("isolation_pass_rejected","isolation_tool_rejected")
                            for d in self.cam_job.diagnostics))
        self.save_nc.setEnabled(not self.busy and (self.export_double_nc.isEnabled() if dual_active else nc_allowed))
        self.compensate_cam_button.setEnabled(not self.busy and not dual_active and nc_allowed)
        self.compensate_cam_button.setToolTip("Double-sided Autolevel requires a separate verified height map per fixture face; not integrated yet." if dual_active else "Offline single-face CAM compensation")
        self.previous.setEnabled(self.data is not None and self.slider.value()>0)
        self.next.setEnabled(self.data is not None and self.slider.value()<self.slider.maximum())
        for control in (self.slider,self.stage,self.rapid):
            control.setEnabled(self.data is not None)
        if self.data is None:
            return
        n=self.slider.value()
        self.canvas.step=n
        self.canvas.stage_filter=self.stage.currentData()
        self.canvas.show_rapid=self.rapid.isChecked()
        e=self.data["events"][n-1] if n else None
        v=e["b"] if e else self.data["initial"]
        self.coords.setText("\n".join(f"{axis} {value:9.3f}" for axis,value in zip("XYZ",v)))
        label=self.data["stages"][e["stage"]]["label"]+" / "+e["kind"] if e else "Start"
        self.detail.setText(f'{n}/{len(self.data["events"])} events\n{label}')
        self.canvas.update()


def create_window(service: MachineService, demo_loader=None) -> QWidget:
    return StudioWindow(service,demo_loader)
