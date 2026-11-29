"""Experimental display-only raster alternatives. Default remains drawPath."""
from PySide6.QtCore import QLineF
from PySide6.QtGui import QPainter,QPen

RASTER_MODES=("path","path_noaa","thin_aa","thin_noaa","polyline","polyline_thin","lines_thin")


def draw_isolation(painter,path,mode):
    if mode not in RASTER_MODES:
        raise ValueError("Unknown isolation raster mode")
    if mode=="path":
        painter.drawPath(path)
        return
    painter.save()
    try:
        if mode in ("thin_aa","thin_noaa","polyline_thin","lines_thin"):
            pen=QPen(painter.pen())
            pen.setWidth(0) # cosmetic one device pixel at every DPI
            painter.setPen(pen)
        if mode in ("path_noaa","thin_noaa","polyline_thin","lines_thin"):
            painter.setRenderHint(QPainter.RenderHint.Antialiasing,False)
        if mode in ("polyline","polyline_thin","lines_thin"):
            # Each subpath stays independent. CAM paths contain only move/line
            # elements; explicitly closed paths already repeat the endpoint.
            for poly in path.toSubpathPolygons():
                if len(poly)<2:
                    continue
                if mode!="lines_thin":
                    painter.drawPolyline(poly)
                else:
                    for start in range(0,len(poly)-1,4096):
                        painter.drawLines([QLineF(poly[i],poly[i+1])
                            for i in range(start,min(start+4096,len(poly)-1))])
        else:
            painter.drawPath(path)
    finally:
        painter.restore()
