"""Local, unmodified CAD logos; factual text when no image is available."""
from pathlib import Path
from PySide6.QtCore import Qt,QRectF,QSize,QStandardPaths
from PySide6.QtGui import QImageReader,QPainter,QPixmap
from PySide6.QtSvg import QSvgRenderer

LOGO_SIZE=QSize(154,52)
_NAMES={"EasyEDA":"easyeda","KiCad":"kicad","Altium Designer":"altium",
        "EAGLE":"eagle","Proteus":"proteus","OrCAD":"orcad","Cadence":"cadence"}
_BUILTIN=Path(__file__).resolve().parents[1]/"resources"/"cad_logos"


def local_logo_directory():
    return Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation))/"Pictronics"/"PCB Studio"/"cad_logos"


def cad_logo_path(name,local_directory=None):
    key=_NAMES.get(name)
    if key is None:
        return None
    # KiCad official bundled mark is used unchanged as a link to its homepage.
    if name=="KiCad":
        path=_BUILTIN/"kicad.svg"
        if path.is_file():
            return path
    root=Path(local_directory) if local_directory is not None else local_logo_directory()
    for ext in (".png",".svg"):
        path=root/(key+ext)
        if path.is_file():
            return path
    return None


def cad_identity_pixmap(name,local_directory=None):
    """Fit unmodified logo on a white field, or return a null pixmap.
    
    No remote requests, archive content, invented logos or implicit vendor selection.
    """
    path=cad_logo_path(name,local_directory)
    if path is None:
        return QPixmap()
    try:
        if path.stat().st_size>2*1024*1024:
            return QPixmap()
        image=QPixmap(LOGO_SIZE*2)
        image.fill(Qt.GlobalColor.white)
        painter=QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            available=QSize(image.width()-20,image.height()-16)
            if path.suffix.lower()==".svg":
                renderer=QSvgRenderer(str(path))
                if not renderer.isValid() or renderer.defaultSize().isEmpty():
                    return QPixmap()
                size=renderer.defaultSize().scaled(available,Qt.AspectRatioMode.KeepAspectRatio)
                renderer.render(painter,QRectF((image.width()-size.width())/2,
                    (image.height()-size.height())/2,size.width(),size.height()))
            else:
                reader=QImageReader(str(path))
                size=reader.size()
                if not size.isValid() or size.width()*size.height()>16_000_000:
                    return QPixmap()
                reader.setScaledSize(size.scaled(available,Qt.AspectRatioMode.KeepAspectRatio))
                source=reader.read()
                if source.isNull():
                    return QPixmap()
                painter.drawImage((image.width()-source.width())//2,
                    (image.height()-source.height())//2,source)
        finally:
            painter.end()
        image.setDevicePixelRatio(2)
        return image
    except (OSError,ValueError):
        return QPixmap()
