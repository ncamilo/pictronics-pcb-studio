"""Offline nominal two-sided fixture preview; never changes a work frame."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QFormLayout, QLabel,
                               QComboBox, QDoubleSpinBox, QDialogButtonBox, QWidget)
from pcb_studio.domain.work_frame import RegistrationSettings


class RegistrationPreview(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(350, 220)
        self.stock = self.board = self.plan = None
        self.side = "top"

    def set_geometry(self, board, stock, plan, side):
        self.board, self.stock, self.plan, self.side = board, stock, plan, side
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#182638"))
        if self.plan is None:
            p.setPen(QColor("#e5edf6"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Invalid fixture dimensions")
            return
        frame = self.plan.top if self.side == "top" else self.plan.bottom
        _, _, w, h = frame.bounds(self.stock)
        scale = min((self.width()-48)/w, (self.height()-48)/h)
        left, bottom = (self.width()-w*scale)/2, (self.height()+h*scale)/2

        def point(xy):
            return QPointF(left+xy[0]*scale, bottom-xy[1]*scale)

        def rect(bounds):
            a,b,c,d = frame.bounds(bounds)
            return QRectF(point((a,d)), point((c,b)))

        p.setPen(QPen(QColor("#b79861"), 1.5))
        p.setBrush(QColor("#534936"))
        p.drawRect(rect(self.stock))
        p.setPen(QPen(QColor("#9ab7a5"), 1.5))
        p.setBrush(QColor("#304c43"))
        p.drawRect(rect(self.board))
        p.setPen(QColor("#e5edf6"))
        p.drawText(rect(self.board), Qt.AlignmentFlag.AlignCenter, self.side.upper()+" board bounds")
        p.setPen(QPen(QColor("#69b9ff"), 1, Qt.PenStyle.DashLine))
        if self.plan.mirror == "x":
            p.drawLine(point((w/2,0)), point((w/2,h)))
        else:
            p.drawLine(point((0,h/2)), point((w,h/2)))
        p.setPen(QPen(QColor("#182638"), 1))
        p.setBrush(QColor("#69b9ff"))
        radius = self.plan.pin_diameter_mm*scale/2
        for pin in self.plan.pin_centers_work:
            p.drawEllipse(point(pin),radius,radius)
        p.setPen(QPen(QColor("#ffffff"), 1))
        p.drawLine(point((0,0))+QPointF(-6,0),point((0,0))+QPointF(6,0))
        p.drawLine(point((0,0))+QPointF(0,-6),point((0,0))+QPointF(0,6))
        p.drawText(point((0,0))+QPointF(8,15),"X0 Y0")


class DoubleSideDialog(QDialog):
    """Inspect a symmetric stock fixture, with explicit independent margins."""
    def __init__(self, board_bounds, parent=None, *, stock_bounds=None, settings=None):
        super().__init__(parent)
        self.setWindowTitle("Double-Sided Setup (offline)")
        self.board_bounds = tuple(board_bounds)
        self.plan = None
        self.stock_bounds = None
        layout = QVBoxLayout(self)
        note = QLabel("Nominal registration only. Board bounds are schematic, not copper. "
                      "Measure the actual stock and verify clamps, cutter clearance and pin fit. "
                      "Saving stores fixture settings only; it does not change CAM, machine zero or export NC.")
        note.setWordWrap(True)
        layout.addWidget(note)
        form = QFormLayout()
        self.axis = QComboBox()
        self.axis.addItem("Reverse X / flip about Y-parallel axis", "x")
        self.axis.addItem("Reverse Y / flip about X-parallel axis", "y")
        self.side = QComboBox()
        self.side.addItem("Top", "top")
        self.side.addItem("Bottom (reflected)", "bottom")
        self.margins = []
        a,b,c,d = self.board_bounds
        initial = (10.,10.,10.,10.) if stock_bounds is None else (
            a-stock_bounds[0], b-stock_bounds[1], stock_bounds[2]-c, stock_bounds[3]-d)
        if settings is not None:
            initial = settings.margins
            self.axis.setCurrentIndex(self.axis.findData(settings.mirror))
        for label, value in zip(("Left margin (mm)", "Bottom margin (mm)",
                                 "Right margin (mm)", "Top margin (mm)"), initial):
            spin = self.number(value, 0., 10000.)
            self.margins.append(spin)
            form.addRow(label,spin)
        self.pin = self.number(settings.pin_diameter_mm if settings else 3.,0.01,100.)
        self.clearance = self.number(settings.clearance_mm if settings else 1.,0.,100.)
        for label, widget in (("Flip axis",self.axis),("Preview face",self.side),
                              ("Nominal pin diameter (mm)",self.pin),
                              ("Minimum edge clearance (mm)",self.clearance)):
            form.addRow(label,widget)
        layout.addLayout(form)
        self.preview = RegistrationPreview()
        layout.addWidget(self.preview)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        for spin in (*self.margins,self.pin,self.clearance):
            spin.valueChanged.connect(self.refresh)
        self.axis.currentIndexChanged.connect(self.refresh)
        self.side.currentIndexChanged.connect(self.refresh)
        self.refresh()

    @staticmethod
    def number(value, minimum, maximum):
        spin = QDoubleSpinBox()
        spin.setDecimals(6)
        spin.setRange(minimum,maximum)
        spin.setValue(value)
        return spin

    def selection(self):
        settings=RegistrationSettings(tuple(spin.value() for spin in self.margins),
                                      self.axis.currentData(),self.pin.value(),self.clearance.value())
        settings.plan(self.board_bounds)
        return settings

    def accept(self):
        if self.plan is not None:
            super().accept()

    def refresh(self,*_):
        self.stock_bounds = None
        try:
            settings=self.selection()
            self.stock_bounds=settings.stock_bounds(self.board_bounds)
            self.plan=settings.plan(self.board_bounds)
        except ValueError as exc:
            self.plan = None
            self.summary.setText(str(exc))
        else:
            w = self.stock_bounds[2]-self.stock_bounds[0]
            h = self.stock_bounds[3]-self.stock_bounds[1]
            pins = "; ".join(f"({x:.3f}, {y:.3f})" for x,y in self.plan.pin_centers_work)
            self.summary.setText(f"Stock: {w:.3f} × {h:.3f} mm | Pins in work XY: {pins} mm\n"
                                 "Nominal only — physical alignment and tool clearance not verified.")
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(self.plan is not None)
        self.preview.set_geometry(self.board_bounds,self.stock_bounds,self.plan,self.side.currentData())
