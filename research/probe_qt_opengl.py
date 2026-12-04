"""Diagnose Qt native GL context separately from VisPy shaders."""
import json
from PySide6.QtGui import QGuiApplication, QOpenGLContext, QOffscreenSurface
from PySide6.QtCore import qVersion

def main():
    app=QGuiApplication([])
    context=QOpenGLContext()
    if not context.create() or not context.isValid():
        raise RuntimeError("Qt could not create an OpenGL context")
    surface=QOffscreenSurface()
    surface.setFormat(context.format())
    surface.create()
    if not surface.isValid() or not context.makeCurrent(surface):
        raise RuntimeError("Qt could not make its GL context current")
    try:
        fmt=context.format()
        print("QT OPENGL PROBE "+json.dumps(dict(qt_version=qVersion(),
              platform=app.platformName(),major=fmt.majorVersion(),
              minor=fmt.minorVersion(),is_gles=context.isOpenGLES())),flush=True)
    finally:
        context.doneCurrent()
        surface.destroy()

if __name__=="__main__":
    main()
