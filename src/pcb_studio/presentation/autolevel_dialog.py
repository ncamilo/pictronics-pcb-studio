"""Offline Autolevel planning and manually entered heights. No CNC connection."""
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,
    QDoubleSpinBox,QPushButton,QTableWidget,QTableWidgetItem,QMessageBox,QSpinBox,QComboBox,QProgressBar,QAbstractItemView,QFileDialog)
from PySide6.QtGui import QColor
from collections import deque
from datetime import datetime,timezone
from pathlib import Path
from pcb_studio.domain.autolevel import plan_grid,plan_grid_counts,HeightMap,ScanPlan

class AutolevelDialog(QDialog):
    def __init__(self,parent=None,*,outline_bounds=None):
        super().__init__(parent)
        self.setWindowTitle("Autolevel — OFFLINE grid / height map")
        self.resize(850,620)
        self.height_map=None
        self.invalid=set()
        self.outline_bounds=outline_bounds
        layout=QVBoxLayout(self)
        note=QLabel("OFFLINE ONLY — Direct PCB contact (0 mm). Enter Z heights in the existing "
                    "work coordinate system. Example bounds are not verified machine clearance. "
                    "No serial commands, automatic motion or G54 changes. For physical measurement, close this window "
                    "and use Machine Control / LIVE Autolevel in the main window.")
        note.setWordWrap(True)
        layout.addWidget(note)
        inputs=QGridLayout()
        self.bounds=[]
        for i,(name,value) in enumerate((("X min",0),("X max",20),("Y min",0),("Y max",20),("Max spacing",5))):
            spin=self.field(value, .1 if i==4 else -10000,10000)
            inputs.addWidget(QLabel(name+" (mm)"),0,i)
            inputs.addWidget(spin,1,i)
            self.bounds.append(spin)
        layout.addLayout(inputs)
        config=QGridLayout()
        self.grid_mode=QComboBox()
        self.grid_mode.addItems(("Maximum spacing","Independent X/Y counts"))
        self.x_count=QSpinBox()
        self.y_count=QSpinBox()
        for spin in (self.x_count,self.y_count):
            spin.setRange(2,1000)
            spin.setValue(5)
        self.z_min=self.field(-2,-10000,10000)
        self.z_min.setToolTip("Absolute work-coordinate limit; -2 means 2 mm below estimated work Z0.")
        self.z_safe=self.field(1,-10000,10000)
        self.z_safe.setToolTip("Absolute work-coordinate clearance height, not a fixed retract distance.")
        self.probe_feed=self.field(10,.1,500)
        for i,(name,widget) in enumerate((("Grid mode",self.grid_mode),("N X",self.x_count),
                ("N Y",self.y_count),("Z min below zero (mm)",self.z_min),("Safe work Z (mm)",self.z_safe),
                ("Probe feed (mm/min)",self.probe_feed))):
            config.addWidget(QLabel(name),0,i)
            config.addWidget(widget,1,i)
        layout.addLayout(config)
        travel=QGridLayout()
        self.start_corner=QComboBox()
        for label,key in (("X min / Y min","min-min"),("X max / Y min","max-min"),
                          ("X min / Y max","min-max"),("X max / Y max","max-max")):
            self.start_corner.addItem(label,key)
        self.xy_feed=self.field(1000,.1,10000)
        self.retract_feed=self.field(300,.1,10000)
        self.first_point=QLabel("Generate a grid to show exact first XY.")
        for i,(label,widget) in enumerate((("Start at",self.start_corner),
                ("XY travel (mm/min)",self.xy_feed),("Z retract (mm/min)",self.retract_feed))):
            travel.addWidget(QLabel(label),0,i)
            travel.addWidget(widget,1,i)
        travel.addWidget(self.first_point,2,0,1,3)
        layout.addLayout(travel)
        actions=QHBoxLayout()
        self.margins=QPushButton("Margins from PCB outline")
        self.margins.setEnabled(outline_bounds is not None)
        self.margins.clicked.connect(self.load_margins)
        self.perimeter=QPushButton("Scan margins — preview only")
        self.perimeter.clicked.connect(self.preview_margins)
        self.scan_plan=QPushButton("Scan — preview only")
        self.scan_plan.clicked.connect(self.preview_scan)
        self.bcnc_example=QPushButton("bCNC example preset")
        self.bcnc_example.clicked.connect(self.load_bcnc_example)
        for button in (self.margins,self.perimeter,self.scan_plan,self.bcnc_example):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.generate=QPushButton("Generate / replace grid")
        self.generate.clicked.connect(self.build_grid)
        layout.addWidget(self.generate)
        self.info=QLabel("Generate a grid, then enter measured signed Z heights; blanks are not zero.")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.table=QTableWidget()
        self.table.cellChanged.connect(self.sample_changed)
        layout.addWidget(self.table,1)
        row=QHBoxLayout()
        self.query_x=self.field(0,-10000,10000)
        self.query_y=self.field(0,-10000,10000)
        self.program_z=self.field(-.1,-10000,10000)
        for name,spin in (("X",self.query_x),("Y",self.query_y),("Programmed Z",self.program_z)):
            row.addWidget(QLabel(name+" (mm)"))
            row.addWidget(spin)
        self.evaluate=QPushButton("Evaluate compensation")
        self.evaluate.clicked.connect(self.evaluate_point)
        row.addWidget(self.evaluate)
        layout.addLayout(row)
        actions=QHBoxLayout()
        self.map_zero=QPushButton("Zero map at entered XY")
        self.map_zero.clicked.connect(self.zero_map)
        self.absolute_map=QPushButton("Use original work Z")
        self.absolute_map.clicked.connect(self.clear_reference)
        self.clear_map=QPushButton("Clear measurements")
        self.clear_map.clicked.connect(self.clear_samples)
        for button in (self.map_zero,self.absolute_map,self.clear_map):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.result=QLabel("No evaluated point.")
        self.result.setWordWrap(True)
        layout.addWidget(self.result)
        self.close_button=QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        layout.addWidget(self.close_button)
        self.grid_mode.currentIndexChanged.connect(self.update_mode)
        self.start_corner.currentIndexChanged.connect(self.update_scan_order)
        self.grid_mode.currentIndexChanged.connect(self.update_scan_order)
        for widget in (*self.bounds,self.x_count,self.y_count,self.z_min,self.z_safe,self.probe_feed,self.xy_feed,self.retract_feed):
            widget.valueChanged.connect(self.update_scan_order)
        self.update_mode()
        self.update_summary()

    @staticmethod
    def field(value,low,high):
        spin=QDoubleSpinBox()
        spin.setDecimals(3)
        spin.setRange(low,high)
        spin.setValue(value)
        return spin

    def update_mode(self,*_):
        counts=self.grid_mode.currentIndex()==1
        self.bounds[4].setEnabled(not counts)
        self.x_count.setEnabled(counts)
        self.y_count.setEnabled(counts)

    def load_bcnc_example(self):
        # Reference screenshot; not an approved physical machine configuration.
        self.grid_mode.setCurrentIndex(1)
        for widget,value in zip(self.bounds,(0,160,0,150,5)):
            widget.setValue(value)
        self.x_count.setValue(10)
        self.y_count.setValue(10)
        self.z_min.setValue(-2)
        self.z_safe.setValue(2)
        self.probe_feed.setValue(5)
        self.xy_feed.setValue(1000)
        self.retract_feed.setValue(300)
        self.start_corner.setCurrentIndex(0)
        self.result.setText("bCNC example loaded: 160 x 150 mm, 10 x 10, Z -2 / +2, probe 5. "
                            "Studio travel feeds 1000 / 300. Review actual board and generate grid.")

    def load_margins(self):
        if self.outline_bounds is None:
            return
        a,b,c,d=self.outline_bounds
        for spin,value in zip(self.bounds,(a,c,b,d)):
            spin.setValue(value)
        self.result.setText("PCB outline bounds in work frame loaded; review copper coverage and clamps. Generate grid to apply.")

    def current_plan(self):
        if self.height_map is None:
            raise ValueError("Generate grid first")
        g=self.height_map.grid
        # Never silently use a previous grid after editing its bounds or density.
        if g!=self.requested_grid():
            raise ValueError("Grid parameters changed; generate the new grid first")
        return self.plan_for_grid(g)

    def plan_for_grid(self,g):
        return ScanPlan(g,self.z_min.value(),self.z_safe.value(),self.probe_feed.value(),
                        self.xy_feed.value(),self.retract_feed.value(),self.start_corner.currentData())

    def update_scan_order(self,*_):
        try:
            plan=self.current_plan()
        except ValueError as exc:
            self.first_point.setText(str(exc))
            self.result.setText(str(exc))
            return
        x,y=plan.first_xy
        self.first_point.setText(f"First contact XY: ({x:.3f}, {y:.3f}) mm in work coordinates")
        # Tooltips are item data too: avoid emitting cellChanged and
        # invalidating the map reference when only the scan order changes.
        self.table.blockSignals(True)
        try:
            for order,(r,c) in enumerate(plan.scan_indices(),1):
                self.table.item(r,c).setToolTip(f"Planned scan point {order}: X={plan.grid.x[c]:.3f}, Y={plan.grid.y[r]:.3f}")
        finally:
            self.table.blockSignals(False)
        self.result.setText("Scan parameters updated; measurements unchanged.")

    def requested_grid(self):
        values=[v.value() for v in self.bounds]
        if self.grid_mode.currentIndex()==1:
            return plan_grid_counts(*values[:4],self.x_count.value(),self.y_count.value())
        return plan_grid(*values)

    def preview_margins(self):
        try:
            p=self.current_plan()
            self.result.setText("OFFLINE perimeter at safe Z: "+" → ".join(
                f"({x:.3f}, {y:.3f}, {z:.3f})" for x,y,z in p.perimeter()))
        except ValueError as exc:
            self.result.setText(str(exc))

    def preview_scan(self):
        try:
            p=self.current_plan()
            self.result.setText(f"OFFLINE scan: {p.grid.count} points; XY path {p.nominal_xy_mm():.3f} mm; "
                f"first XY {p.first_xy}; safe Z {p.z_safe:.3f}, probe limit {p.z_min:.3f}, "
                f"max descent {p.max_probe_travel:.3f} mm; XY / retract / probe feeds "
                f"{p.xy_feed:g} / {p.retract_feed:g} / {p.probe_feed:g} mm/min. "
                f"Full-depth constant-speed budget {p.full_depth_seconds()/60:.2f} min (excluding positioning and overhead). "
                "Initial lift to safe Z required. Each probe must confirm contact before retract/next XY. "
                "No physical clearance verified; no commands sent.")
        except ValueError as exc:
            self.result.setText(str(exc))

    def zero_map(self):
        try:
            self.current_plan()
            z=self.height_map.set_zero(self.query_x.value(),self.query_y.value())
            self.update_summary()
            self.result.setText(f"Map-only reference Z={z:.3f} mm. G54 unchanged.")
        except ValueError as exc:
            self.result.setText(str(exc))

    def clear_reference(self):
        if self.height_map is not None:
            self.height_map.clear_zero()
            self.update_summary()

    def clear_samples(self):
        if self.height_map is None:
            return
        if QMessageBox.question(self,"Clear measurements","Discard all map samples?",
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes:
            return
        self.height_map=HeightMap(self.height_map.grid)
        self.invalid.clear()
        self.table.blockSignals(True)
        try:
            for r,c in self.height_map.grid.scan_indices():
                self.table.item(r,c).setText("")
        finally:
            self.table.blockSignals(False)
        self.update_summary()

    def build_grid(self,force=False):
        try:
            grid=self.requested_grid()
        except ValueError as exc:
            self.result.setText(str(exc))
            return
        if not force and self.height_map is not None and self.height_map.samples:
            answer=QMessageBox.question(self,"Replace grid","Discard the current manually entered samples?",
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
            if answer!=QMessageBox.StandardButton.Yes:
                return
        self.height_map=HeightMap(grid)
        self.invalid.clear()
        self.table.blockSignals(True)
        try:
            self.table.clear()
            self.table.setRowCount(len(grid.y))
            self.table.setColumnCount(len(grid.x))
            self.table.setHorizontalHeaderLabels([f"X {x:.3f}" for x in grid.x])
            self.table.setVerticalHeaderLabels([f"Y {y:.3f}" for y in grid.y])
            for order,(r,c) in enumerate(grid.scan_indices(),1):
                item=QTableWidgetItem("")
                item.setToolTip(f"Planned scan point {order}: X={grid.x[c]:.3f}, Y={grid.y[r]:.3f}")
                self.table.setItem(r,c,item)
        finally:
            self.table.blockSignals(False)
        self.query_x.setValue(grid.x[0])
        self.query_y.setValue(grid.y[0])
        self.update_summary()
        self.update_scan_order()

    def sample_changed(self,r,c):
        if self.height_map is None:
            return
        item=self.table.item(r,c)
        raw=item.text().strip().replace(",",".")
        try:
            self.height_map.set_sample(r,c,None if not raw else float(raw))
            self.invalid.discard((r,c))
        except ValueError:
            self.height_map.set_sample(r,c,None)
            self.invalid.add((r,c))
        self.update_summary()

    def update_summary(self):
        hm=self.height_map
        ready=hm is not None and hm.complete and not self.invalid
        self.evaluate.setEnabled(ready)
        self.map_zero.setEnabled(ready)
        self.absolute_map.setEnabled(hm is not None and hm.reference is not None)
        self.clear_map.setEnabled(hm is not None)
        self.perimeter.setEnabled(hm is not None)
        self.scan_plan.setEnabled(hm is not None)
        self.result.setText("No evaluated point.")
        if hm is None:
            return
        g=hm.grid
        text=f"{len(g.x)} × {len(g.y)} = {g.count} points | {len(hm.samples)}/{g.count} entered | serpentine scan order"
        text+=f" | Step X {(g.x[-1]-g.x[0])/(len(g.x)-1):.3f}, Y {(g.y[-1]-g.y[0])/(len(g.y)-1):.3f} mm"
        if hm.reference is not None:
            text+=f" | Map reference {hm.reference[2]:.3f} mm"
        if self.invalid:
            text+=f" | {len(self.invalid)} invalid cells"
        stats=hm.stats()
        if stats:
            text+=f" | Z min {stats[0]:.3f}, max {stats[1]:.3f}, variation {stats[2]:.3f} mm"
        self.info.setText(text)
        self.table.blockSignals(True)
        try:
            for r,c in g.scan_indices():
                item=self.table.item(r,c)
                if (r,c) in self.invalid:
                    color=QColor("#92483b")
                elif (r,c) not in hm.samples:
                    color=QColor("#293e54")
                else:
                    lo,hi,_=stats
                    f=(hm.samples[r,c]-lo)/(hi-lo) if hi>lo else .5
                    color=QColor.fromHsvF(.63*(1-f),.65,.58)
                item.setBackground(color)
                item.setForeground(QColor("#ffffff"))
        finally:
            self.table.blockSignals(False)

    def evaluate_point(self):
        if not self.evaluate.isEnabled():
            return
        try:
            x,y,z=self.query_x.value(),self.query_y.value(),self.program_z.value()
            self.current_plan()
            h=self.height_map.correction(x,y)
            corrected=self.height_map.compensated_z(x,y,z)
            self.result.setText(f"Interpolated surface Z={h:.3f} mm; compensated Z={corrected:.3f} mm (offline only).")
        except ValueError as exc:
            self.result.setText(str(exc))


class LiveAutolevelDialog(AutolevelDialog):
    """One existing MonitorWorker owns serial; this window never opens a port."""
    def __init__(self,monitor):
        super().__init__(monitor)
        self.monitor=monitor
        self.running=False
        self.baseline=None
        self.baseline_plan=None
        self.baseline_number=None
        self.history=deque(maxlen=50)
        self.scan_number=0
        self.active_plan=None
        self.setWindowTitle("Autolevel — supervised direct PCB contact")
        self.layout().itemAt(0).widget().setText(
            "Direct PCB contact (0 mm). Secure PCB/tool, verify copper coverage and clearance including clamps. "
            "Keep spindle isolated and emergency stop accessible. G54 unchanged; no automatic retry.")
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.capture=QPushButton("Use current work XY as first corner")
        self.capture.clicked.connect(self.capture_start)
        self.small=QPushButton("Small test — 20 x 20 / 3 x 3")
        self.small.clicked.connect(self.small_test)
        self.scan_plan.hide()
        self.perimeter.setText("Preview margins (no motion)")
        self.table.setMinimumHeight(145)
        self.run_scan=QPushButton("SCAN — measure PCB")
        self.run_scan.clicked.connect(self.start_scan)
        self.run_scan.setStyleSheet("QPushButton:enabled { background: #17664f; color: white; font-weight: bold; }")
        self.abort_scan=QPushButton("Abort scan")
        self.abort_scan.clicked.connect(self.cancel_scan)
        row=QHBoxLayout()
        for button in (self.capture,self.small,self.run_scan,self.abort_scan):
            row.addWidget(button)
        self.layout().insertLayout(self.layout().count()-1,row)
        self.position_hint=QLabel("")
        self.position_hint.setWordWrap(True)
        self.layout().insertWidget(self.layout().count()-2,self.position_hint)
        self.progress=QProgressBar()
        self.layout().insertWidget(self.layout().count()-1,self.progress)
        self.live_status=QLabel("No physical measurement yet.")
        self.live_status.setWordWrap(True)
        self.layout().insertWidget(self.layout().count()-1,self.live_status)
        self.repeat_status=QLabel("First complete scan becomes the repeatability reference for this window.")
        self.repeat_status.setWordWrap(True)
        self.layout().insertWidget(self.layout().count()-1,self.repeat_status)
        history_row=QHBoxLayout()
        self.reset_reference_button=QPushButton("Reset repeatability reference")
        self.reset_reference_button.clicked.connect(self.reset_reference)
        self.export_history_button=QPushButton("Export scans CSV")
        self.export_history_button.clicked.connect(self.export_history)
        self.history_status=QLabel("History: 0 complete scans")
        for widget in (self.reset_reference_button,self.export_history_button,self.history_status):
            history_row.addWidget(widget)
        self.layout().insertLayout(self.layout().count()-1,history_row)
        map_row=QHBoxLayout()
        self.view_surface=QPushButton("3D — last complete scan")
        self.view_surface.clicked.connect(self.show_surface)
        self.save_surface=QPushButton("Save last complete map")
        self.save_surface.clicked.connect(self.save_height_map)
        for widget in (self.view_surface,self.save_surface):
            map_row.addWidget(widget)
        self.layout().insertLayout(self.layout().count()-1,map_row)
        for widget in (*self.bounds,self.x_count,self.y_count,self.z_min,self.z_safe,self.probe_feed,self.xy_feed,self.retract_feed):
            widget.valueChanged.connect(self.refresh_live)
        for widget in (self.grid_mode,self.start_corner):
            widget.currentIndexChanged.connect(self.refresh_live)
        self.small_test()
        self.refresh_live()

    def small_test(self):
        self.grid_mode.setCurrentIndex(1)
        for spin,v in zip(self.bounds,(0,20,0,20,10)):
            spin.setValue(v)
        self.x_count.setValue(3)
        self.y_count.setValue(3)
        self.z_min.setValue(-2)
        self.z_safe.setValue(1)
        self.probe_feed.setValue(5)
        self.xy_feed.setValue(1000)
        self.retract_feed.setValue(300)
        self.start_corner.setCurrentIndex(0)
        self.build_grid()
        self.refresh_live()

    def work_snapshot(self):
        m=self.monitor
        r=m.last_reading
        wco=m.coordinate_tracker.wco
        if r is None or r.status.mpos is None or wco is None:
            raise ValueError("Wait for a reported WCO; current work position unavailable")
        return r.status.mpos,wco,tuple(a-b for a,b in zip(r.status.mpos,wco))

    def capture_start(self):
        try:
            _,_,w=self.work_snapshot()
            width=self.bounds[1].value()-self.bounds[0].value()
            height=self.bounds[3].value()-self.bounds[2].value()
            if min(width,height)<=0:
                raise ValueError("Positive scan dimensions required")
            for spin,v in zip(self.bounds,(w[0],w[0]+width,w[1],w[1]+height)):
                spin.setValue(v)
            self.start_corner.setCurrentIndex(0)
            self.build_grid()
        except ValueError as exc:
            self.live_status.setText(str(exc))

    def reset_reference(self):
        if self.running:
            return
        self.baseline=None
        self.baseline_plan=None
        self.baseline_number=None
        self.repeat_status.setText("Reference reset. Next complete scan becomes the new reference; history retained.")
        self.refresh_live()

    def clear_samples(self):
        if self.running:
            return
        old=self.height_map
        super().clear_samples()
        if self.height_map is not old:
            self.reset_reference()

    def export_history(self):
        if self.running or not self.history:
            return
        from pcb_studio.infrastructure.cnc.grbl_autolevel import scan_history_csv
        filename,_=QFileDialog.getSaveFileName(self,"Export raw scans", "autolevel-scans.csv","CSV (*.csv)")
        if not filename:
            return
        try:
            Path(filename).write_text(scan_history_csv(self.history),encoding="utf-8-sig",newline="")
        except (OSError,ValueError) as exc:
            self.live_status.setText("Export failed: "+str(exc))
            return
        self.live_status.setText(f"Exported {len(self.history)} complete scans to {filename}. G54 unchanged.")

    def show_surface(self):
        if self.running or not self.history:
            return
        from pcb_studio.domain.height_map_file import from_record
        from pcb_studio.presentation.height_map_dialog import HeightMapDialog
        try:
            snapshot=from_record(self.history[-1])
        except ValueError as exc:
            self.live_status.setText("Cannot display map: "+str(exc))
            return
        HeightMapDialog(snapshot,self).exec()

    def save_height_map(self):
        if self.running or not self.history:
            return
        from pcb_studio.domain.height_map_file import from_record,save_map
        filename,_=QFileDialog.getSaveFileName(self,"Save raw measured map","pcb-height-map.json","Height map (*.json)")
        if not filename:
            return
        try:
            save_map(filename,from_record(self.history[-1]))
        except (OSError,ValueError) as exc:
            self.live_status.setText("Save failed: "+str(exc))
            return
        self.live_status.setText("Raw map saved for offline viewing. G54 unchanged.")

    def refresh_live(self,*_):
        m=self.monitor
        ready=not self.running and m.autolevel_button.isEnabled() and m.worker is not None
        self.run_scan.setEnabled(ready)
        self.capture.setEnabled(ready)
        self.reset_reference_button.setEnabled(not self.running and self.baseline is not None)
        self.export_history_button.setEnabled(not self.running and bool(self.history))
        self.view_surface.setEnabled(not self.running and bool(self.history))
        self.save_surface.setEnabled(not self.running and bool(self.history))
        self.history_status.setText(f"History: {len(self.history)} complete scans (last 50; export before closing)")
        self.run_scan.setToolTip("Click to measure directly after verifying setup, probe and physical clearance. Session authorization and controller checks remain required.")
        try:
            _,_,w=self.work_snapshot()
            self.position_hint.setText(f"Current work XYZ: ({w[0]:.3f}, {w[1]:.3f}, {w[2]:.3f}) mm. "
                f"Allowed start Z: {self.z_min.value():g} to {self.z_safe.value()+10:g} mm. "
                "Check setup and clearance before clicking SCAN.")
        except ValueError as exc:
            self.position_hint.setText(str(exc))
        self.abort_scan.setEnabled(self.running and m.worker is not None and not m.worker.scan_abort.is_set())
        self.close_button.setEnabled(not self.running)
        for widget in (*self.bounds,self.grid_mode,self.x_count,self.y_count,self.start_corner,
                       self.z_min,self.z_safe,self.probe_feed,self.xy_feed,self.retract_feed,
                       self.generate,self.small,self.bcnc_example,self.perimeter,self.scan_plan,
                       self.clear_map,self.map_zero,self.absolute_map,self.evaluate):
            widget.setEnabled(not self.running)
        if not self.running:
            self.update_mode()
            self.margins.setEnabled(self.outline_bounds is not None)
            complete=self.height_map is not None and self.height_map.complete
            self.evaluate.setEnabled(complete)
            self.map_zero.setEnabled(complete)
            self.absolute_map.setEnabled(complete and self.height_map.reference is not None)
        else:
            self.margins.setEnabled(False)

    def start_scan(self):
        if not self.run_scan.isEnabled():
            return
        m=self.monitor
        try:
            plan=self.plan_for_grid(self.requested_grid())
            start,g54,w=self.work_snapshot()
            failures=plan.check_machine(m.jog_envelope,g54)
            if failures:
                raise ValueError("; ".join(failures))
            if not 0<plan.max_probe_travel<=10 or not 1<=plan.probe_feed<=20:
                raise ValueError("Initial live limits: descent <=10 mm; probe feed 1–20 mm/min")
            if not plan.grid.x[0]-.025<=w[0]<=plan.grid.x[-1]+.025 or not plan.grid.y[0]-.025<=w[1]<=plan.grid.y[-1]+.025:
                raise ValueError("Jog inside grid before scan")
            if not plan.z_min<=w[2]<=plan.z_safe+10:
                raise ValueError(f"Current work Z={w[2]:.3f} mm. Jog to between {plan.z_min:g} and {plan.z_safe+10:g} mm before Scan.")
        except ValueError as exc:
            self.live_status.setText(str(exc))
            return
        if self.height_map is None or self.height_map.grid!=plan.grid:
            self.build_grid(force=True)
        if not self.run_scan.isEnabled():
            return
        if not m.worker.request_scan(plan,g54,start):
            self.live_status.setText("Worker busy; no scan requested.")
            return
        m.console.appendPlainText(f"Autolevel watchdog: {plan.effective_point_timeout_s:g} s per point; "
                                  f"{plan.effective_scan_timeout_s:g} s total (automatic).")
        self.running=True
        self.active_plan=plan
        m.scanning=True
        m.last_probe=None
        self.height_map=HeightMap(plan.grid)
        self.invalid.clear()
        self.table.blockSignals(True)
        try:
            for r,c in plan.grid.scan_indices():
                self.table.item(r,c).setText("")
        finally:
            self.table.blockSignals(False)
        self.progress.setRange(0,plan.grid.count)
        self.progress.setValue(0)
        self.live_status.setText("Scan in progress — G54 unchanged.")
        self.update_summary()
        m.refresh()

    def record_sample(self,sample,n,total):
        if not self.running:
            return
        self.height_map.set_sample(sample.row,sample.column,sample.height)
        self.table.blockSignals(True)
        try:
            self.table.item(sample.row,sample.column).setText(f"{sample.height:.3f}")
        finally:
            self.table.blockSignals(False)
        self.progress.setValue(n)
        self.update_summary()
        self.live_status.setText(f"{n}/{total} verified points; last Z={sample.height:.3f} mm")
        self.refresh_live()

    def finish_scan(self,outcome):
        self.running=False
        if outcome.complete:
            self.height_map=outcome.height_map()
            self.live_status.setText("Scan complete; safe Z confirmed; G54 unchanged.")
            from pcb_studio.infrastructure.cnc.grbl_autolevel import repeatability,ScanRecord
            self.scan_number+=1
            if self.baseline is None or self.baseline_plan!=self.active_plan or self.baseline.g54!=outcome.g54:
                self.baseline=outcome
                self.baseline_plan=self.active_plan
                self.baseline_number=self.scan_number
                self.repeat_status.setText(f"Reference scan stored (#{self.baseline_number}). Repeat with same fixture, tool and settings.")
            else:
                peak,rms,bias=repeatability(self.baseline,outcome)
                self.repeat_status.setText(f"Vs reference #{self.baseline_number}: maximum difference {peak*1000:.1f} µm; RMS {rms*1000:.1f} µm; mean {bias*1000:.1f} µm")
            self.history.append(ScanRecord(self.scan_number,datetime.now(timezone.utc).isoformat(),
                                           self.active_plan,outcome,self.baseline_number))
        else:
            self.live_status.setText("Scan incomplete: "+outcome.reason+". No automatic retract or next point. Verify physical position.")
            self.baseline=None
            self.baseline_plan=None
            self.baseline_number=None
            self.repeat_status.setText("Incomplete scan; repeatability reference cleared.")
            self.height_map=HeightMap(outcome.grid)
            for sample in outcome.samples:
                self.height_map.set_sample(sample.row,sample.column,sample.height)
        self.update_summary()
        self.refresh_live()

    def fail_scan(self,message):
        self.running=False
        self.baseline=None
        self.baseline_plan=None
        self.baseline_number=None
        self.repeat_status.setText("Repeatability reference invalidated by controller event.")
        if self.active_plan is not None:
            self.height_map=HeightMap(self.active_plan.grid)
            self.table.blockSignals(True)
            try:
                for r,c in self.active_plan.grid.scan_indices():
                    self.table.item(r,c).setText("")
            finally:
                self.table.blockSignals(False)
        self.live_status.setText(message+" — verify physical stop; no automatic resume.")
        self.update_summary()
        self.refresh_live()

    def cancel_scan(self):
        if self.running and self.monitor.worker is not None:
            self.monitor.worker.scan_abort.set()
            self.live_status.setText("Abort requested; physical stop not confirmed.")
            self.refresh_live()

    def done(self,result):
        if not self.running:
            super().done(result)

    def closeEvent(self,event):
        if self.running:
            event.ignore()
        else:
            super().closeEvent(event)
