"""Original neutral source-identification artwork, not third-party trademarks."""
from PySide6.QtCore import Qt,QRectF,QPointF
from PySide6.QtGui import QColor,QFont,QPainter,QPen,QPixmap

# Distinct Studio-local artwork. Names are descriptive identifiers only.
_MARKS={
    "EasyEDA":("#2765a2","EDA"),
    "KiCad":("#365b97","Ki"),
    "Altium Designer":("#795e35","AD"),
    "EAGLE":("#89504e","E"),
    "Proteus":("#246d69","P"),
    "OrCAD":("#704c88","OC"),
    "Cadence":("#675b55","C"),
}

def cad_identity_pixmap(name):
    """Create a DPI-independent-style circuit badge at 2x resolution."""
    color,mark=_MARKS.get(name,("#606a75","?"))
    image=QPixmap(152,96)
    image.fill(Qt.GlobalColor.transparent)
    painter=QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(QRectF(1,1,150,94),13,13)
        painter.setPen(QPen(QColor("#ffffff"),2.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # Original circuit traces, intentionally not mimicking vendor logos.
        for x in (20,34,118,132):
            painter.drawEllipse(QPointF(x,17),3,3)
            painter.drawLine(QPointF(x,20),QPointF(x,30))
            painter.drawEllipse(QPointF(x,79),3,3)
            painter.drawLine(QPointF(x,76),QPointF(x,66))
        painter.drawRoundedRect(QRectF(38,23,76,50),7,7)
        font=QFont()
        font.setBold(True)
        font.setPixelSize(23)
        painter.setFont(font)
        painter.drawText(QRectF(38,23,76,50),Qt.AlignmentFlag.AlignCenter,mark)
    finally:
        painter.end()
    image.setDevicePixelRatio(2.0)
    return image
