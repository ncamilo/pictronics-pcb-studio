"""Offline Autolevel planning and manually entered heights. No CNC connection."""
from PySide6.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QGridLayout,QLabel,
    QDoubleSpinBox,QPushButton,QTableWidget,QTableWidgetItem,QMessageBox)
from PySide6.QtGui import QColor
from pcb_studio.domain.autolevel import plan_grid,HeightMap

class AutolevelDialog(QDialog):
    def __init__(self,parent=None):
        super().__init__(parent)
        self.setWindowTitle("Autolevel — OFFLINE grid / height map")
        self.resize(850,620)
        self.height_map=None
        self.invalid=set()
        layout=QVBoxLayout(self)
        note=QLabel("OFFLINE ONLY — Direct PCB contact (0 mm). Enter Z heights in the existing "
                    "work coordinate system. Example bounds are not verified machine clearance. "
                    "No serial commands, automatic motion or G54 changes.")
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
        self.result=QLabel("No evaluated point.")
        self.result.setWordWrap(True)
        layout.addWidget(self.result)
        close=QPushButton("Close")
        close.clicked.connect(self.reject)
        layout.addWidget(close)
        self.update_summary()

    @staticmethod
    def field(value,low,high):
        spin=QDoubleSpinBox()
        spin.setDecimals(3)
        spin.setRange(low,high)
        spin.setValue(value)
        return spin

    def build_grid(self):
        try:
            grid=plan_grid(*(v.value() for v in self.bounds))
        except ValueError as exc:
            self.result.setText(str(exc))
            return
        if self.height_map is not None and self.height_map.samples:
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
        self.evaluate.setEnabled(hm is not None and hm.complete and not self.invalid)
        self.result.setText("No evaluated point.")
        if hm is None:
            return
        g=hm.grid
        text=f"{len(g.x)} × {len(g.y)} = {g.count} points | {len(hm.samples)}/{g.count} entered | serpentine scan order"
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
            h=self.height_map.interpolate(x,y)
            corrected=self.height_map.compensated_z(x,y,z)
            self.result.setText(f"Interpolated surface Z={h:.3f} mm; compensated Z={corrected:.3f} mm (offline only).")
        except ValueError as exc:
            self.result.setText(str(exc))
