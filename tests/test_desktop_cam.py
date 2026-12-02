import json
from dataclasses import replace
import pytest
pytest.importorskip("PySide6")
pytest.importorskip("shapely")
pytest.importorskip("gerbonara")
from PySide6.QtCore import Qt
from pcb_studio.presentation.cam_dialog import CamDialog
from test_desktop_preview import app,window
from test_desktop_import import load

SETTINGS=dict(side="bottom",diameter=0.15,target=0.15,passes=1,overlap=0.2,
              cutter=1,stock_margin=3,tab_anchors=((15,0),(30,10),(15,20),(0,10)),tab_width=2)


def test_plan_export_and_overlay(window,app,tmp_path):
    assert load(window)
    assert window.plan_cam.isEnabled() and not window.save_cam.isEnabled()
    assert window.generate_cam(**SETTINGS),window.message.text()
    assert window.save_cam.isEnabled()
    data=window.cam_geometry
    assert [s["operation"] for s in data["stages"]]==["isolation","drill","cutout_external"]
    assert data["stages"][1]["feature_count"]==2
    assert len(data["tab_gaps"])==4
    assert not data["manufacturing_ready"]
    assert window.board.cam is data
    app.processEvents()
    assert not window.grab().isNull()
    item=window.tree.topLevelItem(0).child(3)
    item.setCheckState(0,Qt.CheckState.Unchecked)
    assert ("cam",0) in window.board.hidden_layers
    p=tmp_path/"demo.cam.json"
    window.write_cam_json(p)
    assert json.loads(p.read_text())["format"]=="offline-cam-geometry"
    with pytest.raises(ValueError):
        window.write_cam_json(tmp_path/"bad.nc")


def test_dual_side_explicit_selection(window):
    assert load(window)
    project=window.project
    window.set_project(replace(project,copper=(replace(project.copper[0],side="top"),project.copper[0])))
    dialog=CamDialog(window.project)
    assert dialog.selection()["side"] is None
    assert not dialog.generate_button.isEnabled()
    assert not dialog.both_button.isHidden()
    dialog.accept()
    assert dialog.result()==0
    dialog.side.setCurrentIndex(dialog.side.findData("bottom"))
    assert dialog.generate_button.isEnabled()
    dialog.side.setCurrentIndex(0)
    assert not dialog.generate_button.isEnabled()
    assert not window.generate_cam(**(SETTINGS|{"side":None}))
    assert window.generate_cam(**SETTINGS),window.message.text()
    assert ("copper",0) in window.board.hidden_layers
    assert len(window.project.copper)==2
    assert window.cam_geometry["side"]=="bottom"
    dialog.close()


def test_single_face_dialog_keeps_default_and_hides_both(window):
    assert load(window)
    dialog=CamDialog(window.project)
    assert dialog.selection()["side"]=="bottom"
    assert dialog.generate_button.isEnabled()
    assert dialog.both_button.isHidden()
    dialog.plan_both()
    assert dialog.result()==0
    dialog.close()


@pytest.mark.parametrize("configured",[False,True])
def test_both_faces_routes_to_existing_double_cam(window,monkeypatch,configured):
    assert load(window)
    project=window.project
    window.set_project(replace(project,copper=(replace(project.copper[0],side="top"),project.copper[0])))
    calls=[]
    registration=object()
    if configured:
        window.registration=registration
    def choose_both(dialog):
        dialog.plan_both()
        return dialog.result()
    def setup():
        calls.append("setup")
        window.registration=registration
    monkeypatch.setattr(CamDialog,"exec",choose_both)
    monkeypatch.setattr(window,"open_double_side_setup",setup)
    monkeypatch.setattr(window,"open_double_cam",lambda:calls.append("double"))
    monkeypatch.setattr(window,"start_cam",lambda **kw:pytest.fail("Single-face planner must not run"))
    window.open_cam()
    assert calls==(["double"] if configured else ["setup","double"])


def test_both_faces_cancelled_setup_does_not_plan(window,monkeypatch):
    assert load(window)
    project=window.project
    window.set_project(replace(project,copper=(replace(project.copper[0],side="top"),project.copper[0])))
    assert window.registration is None
    monkeypatch.setattr(CamDialog,"exec",lambda self:CamDialog.PLAN_BOTH)
    calls=[]
    monkeypatch.setattr(window,"open_double_side_setup",lambda:calls.append("cancelled"))
    monkeypatch.setattr(window,"open_double_cam",lambda:pytest.fail("No registration"))
    monkeypatch.setattr(window,"start_cam",lambda **kw:pytest.fail("Single-face planner must not run"))
    window.open_cam()
    assert calls==["cancelled"]


def test_failed_plan_preserves_preview_and_reimport_clears(window):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    old=window.cam_geometry
    assert not window.generate_cam(**(SETTINGS|{"stock_margin":0}))
    assert window.cam_geometry is old
    assert load(window)
    assert window.cam_geometry is None
    assert not window.save_cam.isEnabled()


def test_no_tabs_diagnostic(window):
    assert load(window)
    assert window.generate_cam(**(SETTINGS|{"tab_anchors":()}))
    assert any(d["code"]=="no_external_tabs" for d in window.cam_geometry["diagnostics"])


def test_embedded_gpu_unavailable_preserves_board(window,app,monkeypatch):
    from pcb_studio.presentation import embedded_gpu
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    source=window.cam_geometry
    def unavailable(*a,**kw):
        raise RuntimeError("test native context unavailable")
    monkeypatch.setattr(embedded_gpu,"EmbeddedGPUView",unavailable)
    from pcb_studio.presentation.graphics_policy import Capabilities
    window._graphics_checked=True
    window._graphics_caps=Capabilities("4.5","test hardware","test vendor",0.01)
    window.graphics_mode.setCurrentIndex(2)
    from test_desktop_tasks import wait_until
    wait_until(lambda:not window.busy)
    assert window.views.currentWidget() is window.board
    assert window.graphics_mode.currentData()=="gpu"
    assert window.cam_geometry is source and window._gpu_view is None
    assert "QPainter remains active" in window.message.text()


def test_auto_small_cam_and_stale_probe_result(window,monkeypatch):
    from pcb_studio.presentation.graphics_policy import Capabilities
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    source=window.cam_geometry
    calls=[]
    monkeypatch.setattr(window.graphics_probe,"start",lambda:calls.append("probe"))
    window.graphics_mode.setCurrentIndex(1)
    assert not calls and "Small CAM" in window.graphics_status.text()
    window.graphics_mode.setCurrentIndex(2)
    assert calls==["probe"] and "Checking OpenGL" in window.graphics_status.text()
    window.graphics_mode.setCurrentIndex(0)
    window.graphics_probe_finished(Capabilities("4.5","test hardware","test vendor",0.01),"passed")
    assert window._gpu_view is None and window.views.currentWidget() is window.board
    assert window.graphics_mode.currentData()=="cpu" and window.cam_geometry is source


def test_gpu_failed_probe_remains_cpu(window,monkeypatch):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    monkeypatch.setattr(window.graphics_probe,"start",
                        lambda:window.graphics_probe_finished(None,"test probe failed"))
    window.graphics_mode.setCurrentIndex(2)
    assert window._graphics_checked and window._gpu_view is None
    assert "test probe failed" in window.graphics_status.text()
    assert window.views.currentWidget() is window.board


def test_cpu_profiles_keep_canonical_cam_and_work_frame(window,app):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    assert window.board.isolation_raster_mode=="thin_noaa"
    source=window.cam_geometry
    job=window.cam_job
    frame=window.work_frame
    viewport=window.board.viewport
    for i,mode in ((1,"polyline"),(2,"path"),(0,"thin_noaa")):
        window.cpu_profile.setCurrentIndex(i)
        app.processEvents()
        assert window.board.isolation_raster_mode==mode
        assert not window.board.grab().isNull()
        assert window.cam_geometry is source and window.cam_job is job
        assert window.work_frame==frame and window.board.viewport is viewport


def test_gpu_worker_responsive_and_cpu_override(window,monkeypatch):
    from threading import Event,get_ident
    from PySide6.QtCore import QTimer
    from pcb_studio.presentation import gpu_prepare,embedded_gpu
    from pcb_studio.presentation.graphics_policy import Capabilities
    from test_desktop_tasks import wait_until
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    source=window.cam_geometry
    entered,release=Event(),Event()
    main=get_ident()
    calls=[]
    def prepare(*a,diagnostic=None,**kw):
        calls.append(get_ident())
        diagnostic("gpu_copper_mesh",side="bottom",polygons=144)
        entered.set()
        if not release.wait(5):
            raise RuntimeError("test release timed out")
        return object()
    def attach(*a,**kw):
        raise AssertionError("Obsolete GPU scene must not be attached")
    monkeypatch.setattr(gpu_prepare,"prepare_graphics",prepare)
    monkeypatch.setattr(embedded_gpu,"EmbeddedGPUView",attach)
    window._graphics_checked=True
    window._graphics_caps=Capabilities("4.5","test hardware","vendor",0.01)
    window.graphics_mode.setCurrentIndex(2)
    try:
        wait_until(lambda:entered.is_set() and "Triangulating" in window.task_status.text())
        assert window.busy and window.task_progress.maximum()==0
        assert calls[0]!=main
        assert window.views.currentWidget() is window.board
        assert window.graphics_mode.isEnabled() and not window.import_button.isEnabled()
        ticks=[]
        QTimer.singleShot(20,lambda:ticks.append(True))
        wait_until(lambda:bool(ticks))
        window.graphics_mode.setCurrentIndex(0)
    finally:
        release.set()
        wait_until(lambda:not window.busy)
    assert window._gpu_view is None and window.cam_geometry is source
    assert window.views.currentWidget() is window.board
    assert "obsolete" in window.task_status.text()


def test_gpu_worker_discards_stale_frame_and_retries(window,monkeypatch):
    from threading import Event,get_ident
    from pcb_studio.presentation import gpu_prepare
    from pcb_studio.presentation.graphics_policy import Capabilities
    from pcb_studio.domain.work_frame import WorkFrame
    from test_desktop_tasks import wait_until
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    entered,release=Event(),Event()
    calls=[]
    attached=[]
    def prepare(project,cam,frame,hidden,*,diagnostic=None):
        calls.append(frame)
        if len(calls)==1:
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test release timed out")
        return frame
    def attach(result):
        attached.append((result,get_ident()))
    monkeypatch.setattr(gpu_prepare,"prepare_graphics",prepare)
    monkeypatch.setattr(window,"install_gpu_view",attach)
    window._graphics_checked=True
    window._graphics_caps=Capabilities("4.5","test hardware","vendor",0.01)
    window.graphics_mode.setCurrentIndex(2)
    try:
        wait_until(entered.is_set)
        new=WorkFrame((10.,20.),"x")
        window.set_work_frame(new)
    finally:
        release.set()
        wait_until(lambda:not window.busy)
    assert len(calls)==2 and calls[-1]==new
    assert attached==[(new,get_ident())]
    assert window.task_progress.value()==100
