"""Native GL integration; only the explicit Mesa workflow runs this test."""
import pytest
pytest.importorskip("vispy")
pytest.importorskip("PySide6")
import os
if os.environ.get("QT_QPA_PLATFORM")!="xcb" or not os.environ.get("DISPLAY"):
    pytest.skip("requires native Xvfb OpenGL context",allow_module_level=True)
from PySide6.QtCore import Qt
from pcb_studio.domain.work_frame import WorkFrame
from test_desktop_preview import app,window
from test_desktop_import import load
from test_desktop_cam import SETTINGS
from test_desktop_tasks import wait_until


def test_embedded_gpu_switch_fit_layers_frame_and_inspection(window,app):
    assert load(window)
    assert window.generate_cam(**SETTINGS),window.message.text()
    source=window.cam_geometry
    original=window.cam_job
    window.graphics_mode.setCurrentIndex(2)
    wait_until(lambda:window._graphics_checked and not window.busy)
    assert window._gpu_view is not None,window.graphics_status.text()
    app.processEvents()
    assert window.graphics_mode.currentData()=="gpu",window.message.text()
    gpu=window._gpu_view
    assert window.views.currentWidget() is gpu.native
    assert gpu.native.isValid()
    assert gpu.canvas.render().size>0
    assert window.grid.isEnabled()
    gpu.view.camera.rect=(0,0,1,1)
    window.fit.click()
    r=gpu.view.camera.rect
    assert (r.left,r.bottom,r.width,r.height)==pytest.approx(gpu.fit_rect)
    root=window.tree.topLevelItem(0)
    root.child(0).setCheckState(0,Qt.CheckState.Unchecked)
    wait_until(lambda:not window.busy)
    app.processEvents()
    assert window._gpu_view is not None,window.message.text()
    assert ("copper",0) in window._gpu_view.hidden
    assert all(b.style!="bottom" for b in window._gpu_view.batches)
    window.set_work_frame(WorkFrame((30,20),"x"))
    wait_until(lambda:not window.busy)
    app.processEvents()
    assert window._gpu_view is not None,window.message.text()
    assert window._gpu_view.frame==window.work_frame
    window.measure.click()
    assert window.views.currentWidget() is window._gpu_view.native
    assert window.graphics_mode.currentData()=="gpu" and window.board.measuring
    assert window.cam_geometry is source and window.cam_job is original
    window.measure.click()
    window.graphics_mode.setCurrentIndex(0)
    assert window._gpu_view is None and window.views.currentWidget() is window.board


def test_native_gpu_inspection_events(window,app):
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    window.graphics_mode.setCurrentIndex(2)
    wait_until(lambda:window._graphics_checked and not window.busy)
    assert window._gpu_view is not None,window.graphics_status.text()
    app.processEvents()
    gpu=window._gpu_view
    assert gpu is not None,window.message.text()
    ins=gpu.inspection
    # Compare the analytic double-precision inverse with the native camera.
    local=ins.local_source([(15.,10.)])[0]
    native=gpu.view.scene.node_transform(gpu.canvas.scene).map((*local,0,1))
    assert ins.pixel_for_source((15.,10.))==pytest.approx(tuple(native[:2]/native[3]),abs=0.01)
    assert ins.source_at(ins.pixel_for_source((15.,10.)))==pytest.approx((15.,10.))
    window.grid.click()
    assert not ins.grid.visible
    window.grid.click()
    assert ins.grid.visible
    def click(xy,mod=Qt.KeyboardModifier.NoModifier,button=Qt.MouseButton.LeftButton):
        p=ins.pixel_for_source(xy)
        QTest.mouseClick(gpu.native,button,mod,QPoint(round(p[0]),round(p[1])))
        app.processEvents()
    window.measure.click()
    click((10.,10.))
    click((20.,10.))
    assert len(window.board.measure_points)==2 and ins.line.visible
    assert "Distance" in window.measurement.text()
    assert window.board.measure_points[0]==pytest.approx((10.,10.),abs=0.2)
    assert window.board.measure_points[1]==pytest.approx((20.,10.),abs=0.2)
    window.measure.click()
    window.pick_zero.click()
    click((15.,10.),button=Qt.MouseButton.RightButton)
    assert not window.pick_zero.isChecked()
    window.pick_zero.click()
    click((0.,0.))
    wait_until(lambda:not window.busy)
    assert window.work_frame.origin==(0.,0.)
    assert not window.pick_zero.isChecked()
    assert window._gpu_view is not None and window.views.currentWidget() is window._gpu_view.native
    assert window._gpu_view is not gpu
