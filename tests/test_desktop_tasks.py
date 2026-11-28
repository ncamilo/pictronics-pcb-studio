"""GUI worker lifecycle and real offline operations."""
from threading import Event, get_ident
from time import monotonic
import pytest
pytest.importorskip("PySide6")
pytest.importorskip("shapely")
pytest.importorskip("gerbonara")
from PySide6.QtTest import QTest
from PySide6.QtCore import QTimer
from test_desktop_preview import app,window
from test_desktop_import import load,ROOT
from test_desktop_cam import SETTINGS
from test_nc_stage_preview import SETUP,PARAMS


def wait_until(predicate,timeout=20):
    deadline=monotonic()+timeout
    while not predicate() and monotonic()<deadline:
        QTest.qWait(20)
    assert predicate()


def test_worker_responsiveness_and_gui_completion(window):
    entered,release=Event(),Event()
    main=get_ident()
    calls=[]
    def task(report):
        calls.append(get_ident())
        report("Controlled long operation")
        entered.set()
        if not release.wait(5):
            raise ValueError("Test release timed out")
        return 42
    def apply(result):
        calls.extend((get_ident(),result))
    assert window.start_task("Test",task,apply)
    try:
        wait_until(lambda:entered.is_set() and "Controlled" in window.task_status.text())
        assert window.busy and window.task_progress.maximum()==0
        assert not window.import_button.isEnabled() and not window.load.isEnabled()
        assert not window.start_task("Second",task,apply)
        ticks=[]
        QTimer.singleShot(30,lambda:ticks.append(True))
        wait_until(lambda:bool(ticks))
        QTest.qWait(250)
        assert float(window.task_elapsed.text().split()[0])>0
        assert not window.close()
        assert window.isVisible()
    finally:
        release.set()
        wait_until(lambda:not window.busy)
    assert calls[0]!=main and calls[1:]==[main,42]
    assert window.task_progress.value()==100
    assert window.import_button.isEnabled()


def test_async_import_open_cam_export_and_failure(window,tmp_path):
    assert window.start_import(name="Async PCB",bottom=str(ROOT/"bottom.gbr"),
                               drills=(str(ROOT/"drills.drl"),),outline=str(ROOT/"outline.gbr"))
    wait_until(lambda:not window.busy)
    assert window.project.name=="Async PCB",window.message.text()
    assert window.task_progress.value()==100
    assert window.start_cam(**SETTINGS)
    wait_until(lambda:not window.busy)
    assert window.cam_job is not None,window.message.text()
    assert window.start_nc_export(tmp_path,SETUP,PARAMS)
    wait_until(lambda:not window.busy)
    assert window.nc_settings==(SETUP,PARAMS),window.message.text()
    assert list(tmp_path.glob("pcb-nc-preview-*"))
    path=tmp_path/"async.pcbstudio.json"
    window.write_project(path)
    assert load(window)
    assert window.start_open_project(path)
    wait_until(lambda:not window.busy)
    assert window.project.name=="Async PCB" and window.cam_job is not None
    old=window.project
    assert window.start_import(name="Invalid",bottom=str(tmp_path/"missing.gbr"))
    wait_until(lambda:not window.busy)
    assert window.project is old
    assert "Import failed" in window.message.text()
    assert window.task_progress.value()==0
    assert window.plan_cam.isEnabled()
