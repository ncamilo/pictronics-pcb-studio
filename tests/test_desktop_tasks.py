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


def test_persistent_performance_history(window,tmp_path,monkeypatch):
    import csv
    from pcb_studio.infrastructure.persistence import performance as perf
    from pcb_studio.presentation.cache_dialog import CacheDialog
    monkeypatch.setenv("PCB_STUDIO_CACHE_DIR",str(tmp_path/"cache"))
    monkeypatch.delenv("PCB_STUDIO_DISABLE_CACHE",raising=False)
    monkeypatch.delenv("PCB_STUDIO_DISABLE_PERF_HISTORY",raising=False)
    assert window.start_import(name="private name",bottom=str(ROOT/"bottom.gbr"),
                               drills=(str(ROOT/"drills.drl"),),outline=str(ROOT/"outline.gbr"))
    wait_until(lambda:not window.busy)
    for _ in range(2):
        assert window.start_cam(**SETTINGS)
        wait_until(lambda:not window.busy)
    rows=perf.read_history()
    assert [r["operation"] for r in rows]==["CAM","CAM","Import"]
    assert rows[0]["cache_status"]=="CAM cache hit"
    assert rows[0]["isolation_s"] is None
    assert rows[1]["isolation_s"] is not None
    assert rows[0]["isolation_paths"]==rows[1]["isolation_paths"]>0
    assert all(r["worker_s"]>=0 and r["view_update_s"]>=0 for r in rows)
    assert rows[0]["cam_cache_s"] is not None
    assert "private name" not in str(rows)
    dialog=CacheDialog(parent=window)
    assert "3/" in dialog.history.text() and dialog.export_button.isEnabled()
    dialog.close()
    target=tmp_path/"history.csv"
    assert perf.export_csv(target)==3
    with target.open(encoding="utf-8-sig",newline="") as stream:
        assert len(list(csv.DictReader(stream)))==3
    from pcb_studio.infrastructure.cam.project_cache import clear_cache
    clear_cache()
    assert len(perf.read_history())==3
    monkeypatch.setenv("PCB_STUDIO_DISABLE_PERF_HISTORY","1")
    assert not perf.record_run(operation="CAM")
    assert len(perf.read_history())==3


def test_history_limit_and_failed_task(window,monkeypatch,tmp_path):
    from pcb_studio.infrastructure.persistence import performance as perf
    monkeypatch.setattr(perf,"MAX_RECORDS",2)
    for i in range(3):
        assert perf.record_run(operation="Import",total_s=i)
    assert [r["total_s"] for r in perf.read_history()]==[2,1]
    assert window.start_import(name="bad",bottom=str(tmp_path/"missing.gbr"))
    wait_until(lambda:not window.busy)
    latest=perf.read_history()[0]
    assert latest["outcome"]=="failed" and latest["view_update_s"] is None
    assert latest["isolation_paths"] is None


def test_project_cache_status_not_overwritten_by_import_hit(window,tmp_path,monkeypatch):
    import json
    from pcb_studio.infrastructure.persistence import performance as perf
    monkeypatch.setenv("PCB_STUDIO_CACHE_DIR",str(tmp_path/"cache"))
    monkeypatch.delenv("PCB_STUDIO_DISABLE_CACHE",raising=False)
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    path=tmp_path/"project.pcbstudio.json"
    window.write_project(path)
    archive=json.loads(path.read_text())
    archive["cam"]["tab_anchors"]=[]
    path.write_text(json.dumps(archive))
    assert window.start_open_project(path)
    wait_until(lambda:not window.busy)
    latest=perf.read_history()[0]
    assert latest["operation"]=="Project open"
    assert latest["cache_status"]=="Cache miss"
    assert latest["project_cache_s"] is not None
    assert latest["import_cache_s"] is not None
    assert latest["isolation_s"] is not None


def test_async_circular_export(window,tmp_path):
    import json
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    assert window.start_nc_export(tmp_path,SETUP,PARAMS,interpolation="arcs")
    wait_until(lambda:not window.busy)
    assert window.task_progress.value()==100,window.message.text()
    folder=next(tmp_path.glob("pcb-nc-preview-*"))
    manifest=json.loads((folder/"manifest.json").read_text())
    assert manifest["interpolation"]=="experimental_arcs"
    assert manifest["stages"][0]["arc_commands"]>0
    assert "Experimental G1/G2/G3" in window.message.text()


def test_double_cam_async_and_phase_preview(window,tmp_path,app,monkeypatch):
    from pcb_studio.domain.work_frame import RegistrationSettings
    from pcb_studio.presentation import double_cam_dialog as dc
    from pcb_studio.presentation import window as module
    top=tmp_path/"top.gbr"
    top.write_bytes((ROOT/"bottom.gbr").read_bytes())
    assert load(window,top=str(top))
    assert not window.plan_double_cam.isEnabled()
    assert not window.view_double_cam.isEnabled()
    settings=RegistrationSettings((10.,)*4,"x",3.,1.)
    window.registration=settings
    window.refresh()
    assert window.plan_double_cam.isEnabled()
    dialog=dc.DoubleCamDialog(window.project,settings)
    dialog.top.diameter.setValue(.4)
    dialog.top.target.setValue(.4)
    dialog.bottom.diameter.setValue(.3)
    dialog.bottom.target.setValue(.3)
    dialog.anchors.setText("15,0; 30,10; 15,20; 0,10")
    args=dialog.selection()
    assert args["top_tools"][0].diameter_mm==.4
    assert args["bottom_tools"][0].diameter_mm==.3
    frame=window.work_frame
    project=window.project
    hidden=set(window.board.hidden_layers)
    assert window.start_double_cam(**args)
    assert not window.plan_double_cam.isEnabled()
    assert not window.view_double_cam.isEnabled()
    wait_until(lambda:not window.busy)
    assert window.double_cam_job is not None,window.message.text()
    assert window.task_progress.value()==100
    assert window.view_double_cam.isEnabled()
    assert window.work_frame==frame and window.project is project
    assert window.cam_job is None and window.board.hidden_layers==hidden
    assert window.save_nc.isEnabled() and window.save_cam.isEnabled()
    assert not window.compensate_cam_button.isEnabled()
    assert window.double_view_active() and not window.double_toolbar.isHidden()
    panel=window._double_panel
    assert window.views.currentWidget() is panel
    assert panel.phase.currentData()=="top_isolation"
    assert panel.board.cam["stages"] and panel.board.cam["stages"][0]["paths"]
    assert window.save_nc.isEnabled() and window.export_double_nc.isEnabled()
    assert window.playback_controls.isHidden() and panel.diagnostics.isHidden()
    panel.show_diagnostics.setChecked(True)
    assert not panel.diagnostics.isHidden()
    panel.show_diagnostics.setChecked(False)
    assert panel.diagnostics.isHidden()
    assert not window.inspect_bar.isVisible() and not window.tree.isEnabled()
    # Even an artificially tiny old phase budget must not omit machining paths.
    monkeypatch.setattr(dc,"MAX_PREVIEW_VERTICES",0)
    for i,phase in enumerate(window.double_cam_job.phases):
        panel.phase.setCurrentIndex(i)
        app.processEvents()
        if phase.name in ("registration","manual_flip"):
            assert panel.stack.currentWidget() is panel.canvas
            assert panel.canvas.phase is phase
        else:
            assert panel.stack.currentWidget() is panel.board
            assert panel.board.work_frame==phase.frame
            assert panel.board.hidden_layers=={("copper",j) for j,layer in enumerate(project.copper)
                                               if layer.side!=phase.face}
            assert len(panel.board.cam["stages"])==len(phase.stages)
            for data,stage in zip(panel.board.cam["stages"],phase.stages):
                assert tuple(tuple(phase.frame.to_work(p) for p in path) for path in data["paths"])==window.double_cam_job.paths_work(phase,stage)
            assert "omitted" not in panel.summary.text()
        assert not panel.stack.currentWidget().grab().isNull()
    window.back_to_pcb.click()
    assert window.views.currentWidget() is window.board and window.tree.isEnabled()
    assert window.board.hidden_layers==hidden and window.work_frame==frame
    assert not window.save_nc.isEnabled() and not window.save_cam.isEnabled()
    window.view_double_cam.click()
    assert window._double_panel is panel and window.double_view_active()
    calls=[]
    monkeypatch.setattr(window,"open_double_nc",lambda:calls.append("both"))
    window.save_nc.click()
    assert calls==["both"]
    destination=tmp_path/"both.cam.json"
    monkeypatch.setattr(module.QFileDialog,"getSaveFileName",lambda *a:(str(destination),""))
    window.save_cam.click()
    wait_until(lambda:not window.busy)
    import json
    exported=json.loads(destination.read_text(encoding="utf-8"))
    assert exported["format"]=="offline-double-sided-cam-geometry"
    assert exported["manufacturing_ready"] is False
    for saved,phase in zip(exported["phases"],window.double_cam_job.phases):
        assert saved["name"]==phase.name and saved["face"]==phase.face
        assert saved["work_frame"]["mirror"]==phase.frame.mirror
        for data,stage in zip(saved["stages"],phase.stages):
            assert tuple(tuple(tuple(p) for p in line) for line in data["paths"])==window.double_cam_job.paths_work(phase,stage)
    # The standalone compatibility dialog uses the same phase renderer.
    view=dc.DoubleCamPreview(project,window.double_cam_job)
    assert view.panel.board.cam["stages"]
    view.close()
    dialog.close()
    class ChangeFixture:
        def __init__(self,*args,**kwargs):
            pass
        def exec(self):
            return 1
        def selection(self):
            return RegistrationSettings((12.,)*4,"y",3.,1.)
    monkeypatch.setattr(module,"DoubleSideDialog",ChangeFixture)
    window.open_double_side_setup()
    assert window.double_cam_job is None and not window.view_double_cam.isEnabled()
    assert window._double_panel is None and window.views.currentWidget() is window.board
    assert load(window)
    assert window.registration is None and not window.plan_double_cam.isEnabled()


def test_double_nc_export_worker(window,tmp_path):
    import json
    from pcb_studio.domain.work_frame import RegistrationSettings
    from pcb_studio.domain.tools import ProcessSettings
    from pcb_studio.infrastructure.cam.multi_tool_preview import ToolSpec
    from pcb_studio.infrastructure.cam.cutout_preview import Tab
    from pcb_studio.infrastructure.cam.double_side_nc import face_jobs
    from pcb_studio.presentation.nc_dialog import NcDialog
    top=tmp_path/"top.gbr"
    top.write_bytes((ROOT/"bottom.gbr").read_bytes())
    assert load(window,top=str(top))
    assert not window.export_double_nc.isEnabled()
    window.registration=RegistrationSettings((10.,)*4,"x",3.,1.)
    assert window.start_double_cam(top_tools=(ToolSpec(.4),),bottom_tools=(ToolSpec(.3),),
        top_target_mm=.4,bottom_target_mm=.3,cutout_diameter_mm=1.,
        tabs=tuple(Tab(p,2.) for p in ((15,0),(30,10),(15,20),(0,10))))
    wait_until(lambda:not window.busy)
    assert window.double_cam_job is not None,window.message.text()
    assert window.export_double_nc.isEnabled()
    a,b=face_jobs(window.double_cam_job)
    top_dialog=NcDialog(a,frame=window.double_cam_job.registration.top)
    bottom_dialog=NcDialog(b,frame=window.double_cam_job.registration.bottom)
    assert top_dialog.export_button.isEnabled() and bottom_dialog.export_button.isEnabled()
    top_setup,top_params=top_dialog.selection()
    bottom_setup,bottom_params=bottom_dialog.selection()
    top_dialog.close()
    bottom_dialog.close()
    frame=window.work_frame
    assert window.start_double_nc_export(tmp_path,top_setup,top_params,bottom_setup,bottom_params)
    assert not window.export_double_nc.isEnabled()
    wait_until(lambda:not window.busy)
    assert window.task_progress.value()==100,window.message.text()
    folder=next(tmp_path.glob("pcb-double-nc-preview-*"))
    assert window._double_nc_folder==folder
    manifest=json.loads((folder/"manifest.json").read_text())
    assert manifest["manufacturing_ready"] is False
    assert manifest["phases"][1]["files"] and manifest["phases"][3]["files"]
    assert window.load_double_sim.isEnabled() and not window.play_double_sim.isEnabled()
    assert window.start_double_simulation(folder)
    wait_until(lambda:not window.busy)
    assert window.double_simulation is not None,window.message.text()
    assert window.play_double_sim.isEnabled()
    from pcb_studio.presentation.double_sim_dialog import DoubleSimulationDialog
    sim=DoubleSimulationDialog(window.project,window.double_cam_job,window.double_simulation)
    assert sim.steps[sim.index][0].name=="registration"
    assert not sim.play.isEnabled()
    sim.next_stage()
    assert sim.steps[sim.index][0].name=="top_isolation"
    assert sim.canvas._copper["top"] and sim.canvas.show_copper
    sim.copper.setChecked(False)
    assert not sim.canvas.show_copper
    sim.copper.setChecked(True)
    sim.canvas.viewport.zoom=2
    sim.fit.click()
    assert sim.canvas.viewport.zoom==1
    assert not sim.next.isEnabled()
    sim.next_stage()
    assert sim.index==1
    sim.advance(sim.steps[sim.index][1].count)
    assert sim.next.isEnabled()
    sim.next_stage()
    assert sim.steps[sim.index][0].name=="manual_flip"
    assert not sim.timer.isActive() and not sim.play.isEnabled()
    sim.next_stage()
    assert sim.steps[sim.index][0].name=="bottom_isolation"
    sim.advance(1)
    assert sim.cursor==1
    assert not sim.canvas.grab().isNull()
    sim.reset()
    assert sim.index==0 and not sim.timer.isActive()
    sim.close()

    assert window.work_frame==frame and window.cam_job is None and window.nc_settings is None
    assert window.export_double_nc.isEnabled()
    assert window.save_nc.isEnabled() and window.save_cam.isEnabled()


def test_machine_profile_dialog_explicit_offsets(window,app):
    from pcb_studio.presentation.machine_profile_dialog import MachineProfileDialog
    from test_machine_profile import snapshot
    from types import SimpleNamespace
    sim=SimpleNamespace(stages=(SimpleNamespace(phase="top_isolation",file="top",bounds=(0.,0.,-1.,30.,20.,3.)),
                                SimpleNamespace(phase="bottom_isolation",file="bottom",bounds=(0.,0.,-1.,30.,20.,3.))))
    dialog=MachineProfileDialog(sim,window)
    assert not dialog.check.isEnabled()
    dialog.settings.setPlainText(snapshot())
    dialog.inspect()
    assert dialog.profile is not None and not dialog.check.isEnabled()
    for fields,values in zip(dialog.coordinates,((-400,-390,-60),(-100,-100,-20),(-100,-100,-2))):
        for field,value in zip(fields,values):
            field.setValue(value)
    dialog.confirm.setChecked(True)
    assert dialog.check.isEnabled()
    dialog.check.click()
    assert [r.within_envelope for r in dialog.reports]==[True,False]
    assert "OUTSIDE NOMINAL ENVELOPE" in dialog.result.toPlainText()
    dialog.coordinates[2][2].setValue(-20)
    assert not dialog.check.isEnabled() and not dialog.reports
    dialog.confirm.setChecked(True)
    dialog.check.click()
    assert all(r.within_envelope for r in dialog.reports)
    dialog.show()
    app.processEvents()
    assert not dialog.grab().isNull()
    dialog.close()
    assert window.machine_profile_button.isEnabled()


def test_machine_profile_portable_file_and_timing(window,tmp_path):
    from types import SimpleNamespace as S
    from pcb_studio.presentation.machine_profile_dialog import MachineProfileDialog
    from test_machine_profile import snapshot
    move=S(kind="plunge",end=(0.,0.,-1.),feed_mm_min=30.)
    sim=S(stages=(S(initial=(0.,0.,3.),moves=(move,),count=1),))
    dialog=MachineProfileDialog(sim,window)
    assert not dialog.save_profile.isEnabled() and not dialog.timing.isEnabled()
    dialog.settings.setPlainText(snapshot())
    dialog.inspect()
    assert dialog.save_profile.isEnabled() and dialog.timing.isEnabled()
    dialog.timing.click()
    assert "Full stop at every segment model" in dialog.result.toPlainText()
    path=tmp_path/"machine.pcbstudio-machine.json"
    assert dialog.save_to(path)
    dialog.coordinates[1][0].setValue(-100)
    dialog.confirm.setChecked(True)
    dialog.name.setText("Changed")
    assert dialog.load_from(path)
    assert dialog.profile.name=="FoxAlien Masuter Pro"
    assert not dialog.confirm.isChecked()
    assert all(field.value()==0 for fields in dialog.coordinates for field in fields)
    path.write_text("invalid")
    assert not dialog.load_from(path)
    assert dialog.profile.name=="FoxAlien Masuter Pro"
    dialog.close()


def test_grbl_inspector_requires_consent_and_runs_worker(window,monkeypatch):
    from pcb_studio.presentation.grbl_inspector_dialog import GrblInspectorDialog
    from pcb_studio.infrastructure.cnc import grbl_inspector as driver
    from test_machine_profile import snapshot
    monkeypatch.setattr(driver,"list_ports",lambda:(driver.PortInfo("COM42","Fake"),))
    calls=[]
    def inspect(device,*,full,progress):
        calls.append((device,full,get_ident()))
        return driver.Inspection(device,driver.parse_status("<Idle|MPos:0,0,0>"),
                                 ("[VER:1.1h:]",),snapshot(),(),())
    monkeypatch.setattr(driver,"inspect_controller",inspect)
    dialog=GrblInspectorDialog(window)
    assert not dialog.full.isEnabled() and not dialog.start(True)
    dialog.confirm.setChecked(True)
    assert dialog.full.isEnabled() and dialog.start(True)
    wait_until(lambda:dialog.worker is None)
    assert calls==[("COM42",True,calls[0][2])] and calls[0][2]!=get_ident()
    assert dialog.use.isEnabled() and not dialog.confirm.isChecked()
    assert "Closed after inspection" in dialog.result.toPlainText()
    dialog.scan_ports()
    assert not dialog.use.isEnabled()
    dialog.close()


def test_inspector_displays_alarm_and_blocks_incompatible_profile(window,monkeypatch):
    from pcb_studio.presentation.grbl_inspector_dialog import GrblInspectorDialog
    from pcb_studio.infrastructure.cnc import grbl_inspector as driver
    monkeypatch.setattr(driver,"list_ports",lambda:(driver.PortInfo("COM5","Fake CH340"),))
    def inspect(device,*,full,progress):
        return driver.Inspection(device,driver.parse_status("<Alarm|MPos:0,0,0|Bf:35,254>"),
                                 ("[VER:1.1h:]",),"$100=80\n",(),(),"Incompatible settings")
    monkeypatch.setattr(driver,"inspect_controller",inspect)
    dialog=GrblInspectorDialog(window)
    assert "indicator:checked" in dialog.confirm.styleSheet()
    dialog.confirm.setChecked(True)
    assert dialog.identify.isEnabled() and dialog.start(True)
    wait_until(lambda:dialog.worker is None)
    assert "Alarm" in dialog.result.toPlainText()
    assert "Incompatible settings" in dialog.result.toPlainText()
    assert not dialog.use.isEnabled()
    dialog.close()


def test_persistent_grbl_monitor_dialog(window,monkeypatch):
    from pcb_studio.presentation import grbl_monitor_dialog as ui
    from pcb_studio.infrastructure.cnc import grbl_monitor as m
    from test_machine_profile import snapshot
    from threading import get_ident
    monkeypatch.setattr(ui.inspector,"list_ports",lambda:(ui.inspector.PortInfo("COM5","Fake"),))
    threads=[]
    closed=[]
    class FakeSession:
        def __init__(self,device,log=None):
            self.latest=m.parse_reading("<Alarm|MPos:0,0,0|Bf:35,254|FS:0,0>")
            self.capacities=None
            self.settings=None
            threads.append(get_ident())
        def open(self):
            return self.latest
        notices=()
        critical_alarm=False
        def observe(self):
            return self.latest
        def poll(self):
            return self.latest
        def query(self,command):
            assert command=="$$"
            self.settings=snapshot()
        def close(self):
            closed.append(get_ident())
    original=ui.MonitorWorker
    monkeypatch.setattr(ui,"MonitorWorker",lambda device,parent:original(device,parent,factory=FakeSession))
    dialog=ui.GrblMonitorDialog(window)
    assert not dialog.connect_button.isEnabled()
    dialog.consent.setChecked(True)
    dialog.connect_button.click()
    wait_until(lambda:dialog.online)
    assert "35" in dialog.telemetry.text() and "254" in dialog.telemetry.text()
    assert dialog.values["MPos","X"].text()=="0.000"
    dialog.show_reading(m.parse_reading("<Alarm|MPos:0,0,0|WCO:3,0,-10.731>"))
    dialog.show_reading(m.parse_reading("<Alarm|MPos:0,0,0>"))
    assert dialog.values["WPos","Z"].text()=="10.731"
    assert "last reported" in dialog.coordinate_hint.text()
    assert dialog.input_labels["X"].text()=="Not observed"
    dialog.show_reading(m.parse_reading("<Alarm|MPos:0,0,0|Pn:XP>"))
    assert dialog.input_labels["X"].text()=="Active"
    assert dialog.input_labels["P"].text()=="Active"
    dialog.show_reading(m.parse_reading("<Alarm|MPos:0,0,0>"))
    assert "seen + released" in dialog.input_labels["X"].text()
    assert not dialog.home_button.isEnabled()  # FS missing in this sample
    assert all(not b.isEnabled() for b in dialog.jog_buttons.values())
    dialog.show_reading(m.parse_reading("<Alarm|MPos:0,0,0|Pn:YZ|FS:0,0>"))
    assert not dialog.home_button.isEnabled()
    dialog.show_reading(m.parse_reading("<Alarm|MPos:0,0,0|FS:0,0>"))
    assert dialog.home_button.isEnabled()
    dialog.show_reading(m.parse_reading("<Run|MPos:0,0,0|FS:0,0>"))
    assert not dialog.home_button.isEnabled()
    dialog.show_reading(m.parse_reading("<Alarm|MPos:0,0,0|FS:0,0>"))
    # Session authorization, not a modal dialog, gates direct homing.
    dialog.consent.setChecked(False)
    dialog.home_button.click()
    assert not dialog.homing and dialog.worker.commands.empty()
    dialog.consent.setChecked(True)
    assert dialog.home_button.isEnabled()
    def no_popup(*args,**kwargs):
        pytest.fail("Recovery must not open a modal confirmation")
    monkeypatch.setattr(ui.QMessageBox,"warning",no_popup)
    recovery=[]
    def request(command="reset_controller"):
        recovery.append(command)
        return False  # simulate busy queue; no real controller action
    monkeypatch.setattr(dialog.worker,"request_recovery",request)
    assert dialog.recover_button.isEnabled() and dialog.unlock_button.isEnabled()
    dialog.recover_button.click()
    dialog.unlock_button.click()
    assert recovery==["reset_controller","unlock_alarm"]
    dialog.last_reading=None
    dialog.refresh()
    assert not dialog.recover_button.isEnabled() and not dialog.unlock_button.isEnabled()
    dialog.reset_without_status.setChecked(True)
    assert dialog.recover_button.isEnabled()
    dialog.recover_button.click()
    assert recovery==["reset_controller","unlock_alarm","reset_controller"]
    dialog.show_reading(m.parse_reading("<Alarm|MPos:0,0,0|FS:0,0>"))
    assert not dialog.reset_without_status.isChecked()
    dialog.command.setCurrentText("$$")
    dialog.send.click()
    wait_until(lambda:dialog.settings is not None)
    assert not dialog.use.isEnabled()
    dialog.disconnect_button.click()
    wait_until(lambda:dialog.worker is None)
    assert dialog.use.isEnabled() and dialog.values["MPos","X"].text()=="—"
    assert dialog.values["WCO","X"].text()=="—"
    assert threads==closed and threads[0]!=get_ident()
    assert all(label.text()=="Unknown" for label in dialog.input_labels.values())
    dialog.close()


def test_machine_profile_reopens_valid_snapshot_and_explains_disabled_actions(window):
    from pcb_studio.presentation.machine_profile_dialog import MachineProfileDialog
    from test_machine_profile import snapshot
    dialog=MachineProfileDialog(None,window,snapshot=("Masuter Pro",snapshot()))
    assert dialog.profile is not None and dialog.save_profile.isEnabled()
    assert not dialog.check.isEnabled() and not dialog.timing.isEnabled()
    assert "GRBL USB Monitor" in dialog.workflow_hint.text()
    assert "Load Double-Sided NC Simulation" in dialog.workflow_hint.text()
    assert not dialog.confirm.isEnabled()
    assert all(not field.isEnabled() for fields in dialog.coordinates for field in fields)
    assert "Masuter Pro" in dialog.result.toPlainText()
    dialog.settings.setPlainText("invalid")
    assert dialog.profile is None and not dialog.save_profile.isEnabled()
    assert "Inspect settings" in dialog.workflow_hint.text()
    dialog.close()


def test_supervised_jog_ui_worker_lifecycle(window,monkeypatch):
    from pcb_studio.presentation import grbl_monitor_dialog as ui
    from pcb_studio.infrastructure.cnc import grbl_monitor as m,grbl_homing,grbl_jog,grbl_work_zero,grbl_probe
    from test_grbl_jog import SETTINGS,HOME
    from threading import get_ident
    monkeypatch.setattr(ui.inspector,"list_ports",lambda:(ui.inspector.PortInfo("COM5","Fake"),))
    calls=[]
    class FakeSession:
        def __init__(self,device,log=None):
            self.latest=m.parse_reading("<Alarm|MPos:0,0,0|Bf:35,254|FS:0,0>")
            self.settings=None
            self.capacities=None
        def open(self):
            return self.latest
        notices=()
        critical_alarm=False
        def observe(self):
            return self.latest
        def poll(self):
            return self.latest
        def close(self):
            pass
    def home(s,**kwargs):
        calls.append(("home",get_ident()))
        s.settings=SETTINGS
        s.capacities=(35,254)
        s.latest=m.parse_reading("<Idle|MPos:-377,-377,-3|Bf:35,254|FS:0,0>")
        return s.latest
    def jog(s,envelope,preview,**kwargs):
        calls.append(("jog",get_ident()))
        assert preview.start==HOME and preview.target==(-376.9,-377.,-3.)
        s.latest=m.parse_reading("<Idle|MPos:-376.9,-377,-3|Bf:35,254|FS:0,0>")
        return s.latest
    monkeypatch.setattr(grbl_homing,"supervised_home",home)
    monkeypatch.setattr(grbl_jog,"supervised_jog",jog)
    def zero(s,envelope,axes,position,**kwargs):
        calls.append(("zero",get_ident()))
        assert axes=="XY" and position==(-376.9,-377.,-3.)
        return grbl_work_zero.ZeroResult(s.latest,(-376.9,-377.,-10.731),(0.,0.,7.731))
    monkeypatch.setattr(grbl_work_zero,"set_work_zero",zero)
    def probe(s,envelope,plan,**kwargs):
        calls.append(("probe",get_ident()))
        assert plan.start==(-376.9,-377.,-3.) and plan.thickness_mm==1.5
        return grbl_probe.ProbeResult(s.latest,(-376.9,-377.,-3.05),-4.55,1.5,(-376.9,-377.,-10.731))
    monkeypatch.setattr(grbl_probe,"supervised_probe",probe)
    def apply(s,envelope,result,**kwargs):
        calls.append(("apply",get_ident()))
        assert result.surface_z==-4.55
        return grbl_work_zero.ZeroResult(s.latest,(-376.9,-377.,-4.55),(0.,0.,1.55))
    monkeypatch.setattr(grbl_work_zero,"apply_probe_zero",apply)
    original=ui.MonitorWorker
    monkeypatch.setattr(ui,"MonitorWorker",lambda device,parent:original(device,parent,factory=FakeSession))
    dialog=ui.GrblMonitorDialog(window)
    dialog.consent.setChecked(True)
    dialog.connect_button.click()
    wait_until(lambda:dialog.online)
    try:
        assert all(not b.isEnabled() for b in dialog.jog_buttons.values())
        assert dialog.consent.isChecked()  # Retained session authorization
        assert dialog.home_button.isEnabled()  # No forced manual limit activation
        def unexpected_popup(*args,**kwargs):
            pytest.fail("Routine machine control must not open a confirmation popup")
        monkeypatch.setattr(ui.QMessageBox,"warning",unexpected_popup)
        dialog.home_button.click()
        wait_until(lambda:dialog.jog_buttons["X",1].isEnabled())
        assert dialog.homing_verified and dialog.zero_buttons["XY"].isEnabled()
        assert dialog.direct_jog.isChecked()
        dialog.direct_jog.setChecked(False)
        assert [dialog.jog_step.itemData(i) for i in range(dialog.jog_step.count())]==[.1,.5,1.,5.,10.]
        dialog.jog_buttons["X",1].click()
        assert len(calls)==1 and not dialog.jogging
        dialog.direct_jog.setChecked(True)
        assert dialog.direct_jog.isChecked()
        assert dialog.jog_buttons["X",1].isEnabled()
        dialog.jog_buttons["X",1].click()
        assert dialog.jogging and not dialog.disconnect_button.isEnabled()
        assert not any(b.isEnabled() for b in dialog.jog_buttons.values())
        wait_until(lambda:not dialog.jogging)
        assert dialog.values["MPos","X"].text()=="-376.900"
        assert [x[0] for x in calls]==["home","jog"] and all(x[1]!=get_ident() for x in calls)
        assert dialog.jog_buttons["X",1].isEnabled()
        dialog.zero_buttons["XY"].click()
        assert dialog.zero_pending and not dialog.disconnect_button.isEnabled()
        assert not any(b.isEnabled() for b in dialog.jog_buttons.values())
        wait_until(lambda:not dialog.zero_pending)
        assert dialog.direct_jog.isChecked(), "Successful G54 operation must preserve session Jog consent"
        assert "G54 verified" in dialog.zero_status.text()
        assert dialog.values["WPos","X"].text()=="0.000"
        assert dialog.values["MPos","X"].text()=="-376.900"
        assert [x[0] for x in calls]==["home","jog","zero"] and all(x[1]!=get_ident() for x in calls)
        assert not dialog.probe_start.isEnabled()
        dialog.show_reading(m.parse_reading("<Idle|MPos:-376.9,-377,-3|Bf:35,254|FS:0,0|Pn:P>"))
        assert not dialog.probe_start.isEnabled()
        assert dialog.direct_jog.isChecked()
        assert not dialog.jog_buttons["X",1].isEnabled()
        dialog.show_reading(m.parse_reading("<Idle|MPos:-376.9,-377,-3|Bf:35,254|FS:0,0>"))
        assert dialog.probe_start.isEnabled()
        assert dialog.direct_jog.isChecked()
        assert dialog.jog_buttons["X",1].isEnabled()
        dialog.probe_thickness.setValue(1.5)
        dialog.probe_start.click()
        assert dialog.probing and not dialog.disconnect_button.isEnabled()
        assert not any(b.isEnabled() for b in dialog.zero_buttons.values())
        wait_until(lambda:not dialog.probing)
        assert "surface MPos Z=-4.550" in dialog.probe_status.text()
        assert "G54 unchanged" in dialog.probe_status.text()
        assert dialog.apply_probe_button.isEnabled()
        dialog.probe_method.setCurrentIndex(1)
        assert dialog.probe_thickness.value()==0 and not dialog.probe_thickness.isEnabled()
        assert not dialog.apply_probe_button.isEnabled()
        dialog.probe_method.setCurrentIndex(0)
        assert dialog.probe_thickness.value()==1.5
        assert not dialog.apply_probe_button.isEnabled()
        dialog.probe_start.click()
        wait_until(lambda:dialog.apply_probe_button.isEnabled())
        dialog.apply_probe_button.click()
        wait_until(lambda:not dialog.zero_pending)
        assert "Measured Z zero applied" in dialog.probe_status.text()
        assert dialog.direct_jog.isChecked()
        assert not dialog.apply_probe_button.isEnabled()
        assert dialog.values["WPos","Z"].text()=="1.550"
        assert [x[0] for x in calls]==["home","jog","zero","probe","probe","apply"]
        from pcb_studio.presentation.autolevel_dialog import LiveAutolevelDialog
        from pcb_studio.infrastructure.cnc import grbl_autolevel as a
        # Reuse same worker; stub only the physical scan backend.
        dialog.probe_method.setCurrentIndex(1)
        assert dialog.autolevel_button.isEnabled()
        def scan(s,envelope,plan,**kwargs):
            calls.append(("scan",get_ident()))
            assert plan.grid.count==9 and kwargs["allow_positioning"]
            old=kwargs["expected_g54"]
            samples=[]
            for row,col in plan.scan_indices():
                z=.01*row+.02*col
                sample=a.ScanSample(row,col,(old[0]+plan.grid.x[col],old[1]+plan.grid.y[row],old[2]+z),z)
                samples.append(sample)
                kwargs["progress"](sample,len(samples),9,s.latest)
            return a.ScanOutcome(tuple(samples),plan.grid,old,s.latest,"complete")
        monkeypatch.setattr(a,"scan_autolevel",scan)
        # Mock measured work Z to lie inside the configured test window.
        sreading=m.parse_reading("<Idle|MPos:-376.9,-377,-3|Bf:35,254|FS:0,0|WCO:-376.9,-377,-3>")
        dialog.show_reading(sreading)
        live=LiveAutolevelDialog(dialog)
        dialog.autolevel_dialog=live
        try:
            assert live.current_plan().grid.count==9
            assert live.current_plan().effective_point_timeout_s==69
            assert live.current_plan().effective_scan_timeout_s==652
            assert not hasattr(live,"point_timeout") and not hasattr(live,"scan_timeout")
            assert not hasattr(live,"timeout_hint")
            live.probe_feed.setValue(10)
            assert live.current_plan().effective_point_timeout_s==51
            live.probe_feed.setValue(5)
            assert live.current_plan().effective_point_timeout_s==69
            assert not hasattr(live,"scan_consent")
            assert live.run_scan.isEnabled()
            assert not live.export_history_button.isEnabled()
            live.run_scan.click()
            assert live.running and dialog.scanning and not dialog.disconnect_button.isEnabled()
            assert not live.generate.isEnabled() and not live.close_button.isEnabled()
            assert "Autolevel watchdog: 69 s per point; 652 s total (automatic)." in dialog.console.toPlainText()
            wait_until(lambda:not live.running)
            assert live.progress.value()==9 and live.height_map.complete
            assert dialog.direct_jog.isChecked()
            assert "Reference scan stored" in live.repeat_status.text()
            assert live.baseline_number==1 and len(live.history)==1
            assert live.export_history_button.isEnabled()
            assert live.view_surface.isEnabled() and live.save_surface.isEnabled()
            assert live.run_scan.isEnabled()
            live.run_scan.click()
            wait_until(lambda:not live.running)
            assert "maximum difference 0.0" in live.repeat_status.text()
            assert len(live.history)==2 and live.history[-1].reference_number==1
            live.reset_reference_button.click()
            assert live.baseline is None and len(live.history)==2
            live.run_scan.click()
            wait_until(lambda:not live.running)
            assert live.baseline_number==3 and len(live.history)==3
            live.probe_feed.setValue(6)
            assert live.run_scan.isEnabled()
            assert [v[0] for v in calls][-3:]==["scan","scan","scan"]
            assert calls[-1][1]!=get_ident()
        finally:
            dialog.autolevel_dialog=None
            live.close()
    finally:
        dialog.disconnect_port()
        wait_until(lambda:dialog.worker is None)
        assert not dialog.consent.isChecked()
        assert all(not b.isEnabled() for b in dialog.jog_buttons.values())
        dialog.close()


def test_offline_autolevel_grid_and_manual_heights(window):
    from pcb_studio.presentation.autolevel_dialog import AutolevelDialog
    assert window.grbl_monitor_button.isEnabled()
    assert not hasattr(window,"autolevel_button")
    dialog=AutolevelDialog(window)
    assert not dialog.evaluate.isEnabled()
    dialog.bounds[1].setValue(5)
    dialog.bounds[3].setValue(5)
    dialog.generate.click()
    assert dialog.table.rowCount()==2 and dialog.table.columnCount()==2
    for r,c,z in ((0,0,"0"),(0,1,"0,2"),(1,0,"-0.1"),(1,1,"bad")):
        dialog.table.item(r,c).setText(z)
    assert not dialog.evaluate.isEnabled()
    dialog.table.item(1,1).setText("0.5")
    assert dialog.evaluate.isEnabled()
    dialog.query_x.setValue(2.5)
    dialog.query_y.setValue(2.5)
    dialog.evaluate.click()
    assert "Z=0.150 mm" in dialog.result.text()
    assert "compensated Z=0.050 mm" in dialog.result.text()
    dialog.map_zero.click()
    dialog.evaluate.click()
    assert "compensated Z=-0.100 mm" in dialog.result.text()
    dialog.scan_plan.click()
    assert "4 points" in dialog.result.text()
    assert "max descent 3.000 mm" in dialog.result.text()
    dialog.start_corner.setCurrentIndex(3)
    assert "(5.000, 5.000)" in dialog.first_point.text()
    assert "point 1:" in dialog.table.item(1,1).toolTip()
    assert dialog.height_map.reference is not None
    assert dialog.height_map.complete
    dialog.scan_plan.click()
    assert "1000 / 300 / 10" in dialog.result.text()
    dialog.perimeter.click()
    assert "OFFLINE perimeter" in dialog.result.text()
    dialog.close()


def test_autolevel_bcnc_example_preset(window):
    from pcb_studio.presentation.autolevel_dialog import AutolevelDialog
    dialog=AutolevelDialog(window)
    dialog.bcnc_example.click()
    dialog.generate.click()
    p=dialog.current_plan()
    assert p.grid.count==100
    assert p.grid.x[-1]==160 and p.grid.y[-1]==150
    assert p.max_probe_travel==4
    assert (p.probe_feed,p.xy_feed,p.retract_feed)==(5,1000,300)
    dialog.close()


def test_saved_surface_raster_preview(window):
    from pcb_studio.domain.height_map_file import SavedMap
    from pcb_studio.domain.autolevel import ScanPlan,plan_grid_counts
    from pcb_studio.presentation.height_map_dialog import HeightMapDialog
    snapshot=SavedMap(ScanPlan(plan_grid_counts(10,50,10,55,6,6),-2,1,5),
        (-377.,-377.,-40.),tuple(-.084-i*.004 for i in range(36)),
        "2026-11-29T23:00:00+00:00")
    assert window.saved_height_map_button.isEnabled()
    dialog=HeightMapDialog(snapshot,window)
    dialog.show()
    QTest.qWait(30)
    assert not dialog.surface.grab().isNull()
    assert dialog.surface.map.complete
    assert dialog.surface.map.grid.x[0]==10
    dialog.close()


def test_offline_compensation_review_worker(window,tmp_path):
    from pcb_studio.presentation.autolevel_review_dialog import CompensationDialog
    from test_autolevel_compensation import source,snapshot
    path=tmp_path/"linear.preview.nc"
    path.write_text(source(),encoding="ascii")
    dialog=CompensationDialog(snapshot(),window)
    dialog.show()
    dialog.start_review(path)
    for _ in range(200):
        QTest.qWait(10)
        if dialog.worker is None:
            break
    assert dialog.worker is None
    assert dialog.review is not None and dialog.export_button.isEnabled()
    assert dialog.view_3d.isEnabled()
    assert dialog.simulate.isEnabled()
    assert "Readback passed" in dialog.status.text()
    assert not dialog.plot.grab().isNull()
    assert path.read_text()==source()
    from pcb_studio.presentation.height_map_dialog import HeightMapDialog
    overlay=HeightMapDialog(snapshot(),dialog,review=dialog.review)
    overlay.show()
    QTest.qWait(30)
    assert not overlay.surface.grab().isNull()
    assert overlay.surface.review==dialog.review
    overlay.original_toggle.setChecked(False)
    assert not overlay.surface.show_original
    overlay.corrected_toggle.setChecked(False)
    assert not overlay.surface.show_compensated
    overlay.close()
    dialog.close()


def test_compensated_simulation_ui(window):
    from test_autolevel_compensation import source,snapshot
    from test_machine_profile import snapshot as settings
    from pcb_studio.domain.machine_profile import parse_grbl_settings
    from pcb_studio.infrastructure.cam.autolevel_review import review_stage
    from pcb_studio.presentation.autolevel_simulation_dialog import SimulationDialog
    s=snapshot()
    dialog=SimulationDialog(s,review_stage(source(),s),window)
    dialog.show()
    dialog.set_profile(parse_grbl_settings(settings()))
    dialog.lower.setText("-400,-390,-60")
    dialog.calculate.click()
    wait_until(lambda:dialog.worker is None)
    assert dialog.simulation is not None and dialog.play.isEnabled()
    assert "WITHIN nominal envelope" in dialog.report.text()
    assert dialog.virtual_stream.isEnabled()
    dialog.slider.setValue(10000)
    assert dialog.view.pos==(20.,20.,1.)
    assert not dialog.view.grab().isNull()
    dialog.play.click()
    assert dialog.timer.isActive()
    dialog.close()
    assert not dialog.timer.isActive()


def test_cam_autolevel_direct_pipeline(window,monkeypatch):
    from pcb_studio.domain.height_map_file import SavedMap
    from pcb_studio.domain.autolevel import ScanPlan,plan_grid_counts
    from pcb_studio.infrastructure.cam.motion_preview import stage_paths
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    assert window.compensate_cam_button.isEnabled()
    stage=window.cam_job.stages[0]
    points=[window.work_frame.to_work(xy) for path in stage_paths(stage,window.cam_job) for xy in path]
    xs,ys=zip(*points)
    grid=plan_grid_counts(min(xs)-1,max(xs)+1,min(ys)-1,max(ys)+1,3,3)
    saved=SavedMap(ScanPlan(grid,-2,3,5),(-100.,-100.,-20.),(-.05,)*9,
                   "2026-11-29T23:00:00+00:00")
    results=[]
    monkeypatch.setattr(window,"apply_cam_autolevel",results.append)
    assert window.start_cam_autolevel(SETUP,PARAMS,0,saved)
    wait_until(lambda:not window.busy)
    assert results,window.message.text()
    result=results[0]
    assert result.review.min_correction_mm==pytest.approx(-.05,abs=2e-6)
    assert result.review.preview.cut_segments>0
    assert not result.review.preview.manufacturing_ready
    from pcb_studio.presentation.autolevel_review_dialog import CompensationDialog
    dialog=CompensationDialog(saved,window)
    dialog.set_cam_result(result)
    assert dialog.simulate.isEnabled() and dialog.export_button.isEnabled()
    assert "Readback passed" in dialog.status.text()
    dialog.close()


def test_compensated_virtual_stream_ui(window):
    from test_compensated_virtual_stream import model
    from pcb_studio.presentation.compensated_stream_dialog import CompensatedStreamDialog
    dialog=CompensatedStreamDialog(model(),window)
    dialog.show()
    dialog.start.click()
    dialog.hold.click()
    assert dialog.resume.isEnabled()
    dialog.resume.click()
    wait_until(lambda:not dialog.active)
    assert dialog.runner.state=="complete"
    assert dialog.progress.value()==dialog.progress.maximum()
    dialog.start.click()
    dialog.alarm.click()
    assert dialog.runner.state=="failed"
    assert not dialog.resume.isEnabled()
    dialog.close()
    assert not dialog.timer.isActive()


def test_live_dry_run_ui_supervised_worker(window,monkeypatch):
    from pcb_studio.presentation import grbl_monitor_dialog as ui
    from pcb_studio.infrastructure.cnc import grbl_monitor as m,grbl_homing,grbl_dry_run
    from test_grbl_jog import SETTINGS as GRBL_SETTINGS
    from test_grbl_dry_run import model
    plan,_=model()
    entered,release=Event(),Event()
    calls=[]
    monkeypatch.setattr(ui.inspector,"list_ports",lambda:(ui.inspector.PortInfo("COM5","Fake"),))
    class FakeSession:
        notices=()
        critical_alarm=False
        def __init__(self,device,log=None):
            self.latest=m.parse_reading("<Alarm|MPos:0,0,0|Bf:35,254|FS:0,0>")
            self.settings=None
            self.capacities=None
            self.port=object()
        def open(self):
            return self.latest
        def observe(self):
            return self.latest
        def close(self):
            self.port=None
    def home(s,**kwargs):
        s.settings=GRBL_SETTINGS
        s.capacities=(35,254)
        s.latest=m.parse_reading("<Idle|MPos:-377,-377,-3|Bf:35,254|FS:0,0>")
        return s.latest
    def run(s,e,p,*,authorized,abort_requested,progress):
        calls.append((get_ident(),p,authorized))
        entered.set()
        if not release.wait(5):
            raise ValueError("Test timed out")
        if abort_requested():
            raise ValueError("Dry run cancelled")
        for n in range(1,len(p.points)+1):
            progress(n,len(p.points),s.latest)
        return grbl_dry_run.DryRunResult(s.latest,len(p.points),len(p.points))
    monkeypatch.setattr(grbl_homing,"supervised_home",home)
    monkeypatch.setattr(grbl_dry_run,"run_dry_xy",run)
    original=ui.MonitorWorker
    sessions=[]
    def factory(*args,**kwargs):
        s=FakeSession(*args,**kwargs)
        sessions.append(s)
        return s
    monkeypatch.setattr(ui,"MonitorWorker",lambda device,parent:original(device,parent,factory=factory))
    d=ui.GrblMonitorDialog(window)
    d.show()
    d.set_dry_plan(plan)
    assert not d.dry_start.isEnabled()
    d.consent.setChecked(True)
    d.connect_button.click()
    wait_until(lambda:d.online)
    try:
        d.home_button.click()
        wait_until(lambda:d.jog_envelope is not None and not d.homing)
        assert not d.dry_start.isEnabled()
        x,y,z=(a+b for a,b in zip(plan.request.start,plan.request.g54))
        sessions[0].latest=m.parse_reading(f"<Idle|MPos:{x},{y},{z}|Bf:35,254|FS:0,0>")
        wait_until(lambda:d.dry_consent.isEnabled())
        assert not d.dry_start.isEnabled()
        d.dry_consent.setChecked(True)
        assert d.dry_start.isEnabled()
        d.dry_start.click()
        wait_until(entered.is_set)
        assert d.dry_running and d.dry_cancel.isEnabled()
        assert not d.home_button.isEnabled() and not d.disconnect_button.isEnabled()
        assert not d.send.isEnabled() and not d.dry_load.isEnabled()
        assert not d.dry_consent.isChecked()
        release.set()
        wait_until(lambda:not d.dry_running)
        assert d.dry_progress.value()==len(plan.points)
        assert "complete" in d.dry_status.text()
        assert calls[0][0]!=get_ident() and calls[0][1:]==(plan,True)
        assert not d.dry_start.isEnabled()
        entered.clear()
        release.clear()
        d.dry_consent.setChecked(True)
        d.dry_start.click()
        wait_until(entered.is_set)
        d.dry_cancel.click()
        assert not d.dry_cancel.isEnabled()
        release.set()
        wait_until(lambda:not d.dry_running)
        assert "cancelled" in d.dry_status.text()
        assert not d.homing_verified and not d.dry_start.isEnabled()
    finally:
        release.set()
        wait_until(lambda:not d.dry_running)
        if d.worker is not None:
            d.disconnect_port()
            wait_until(lambda:d.worker is None)
        d.close()


def test_face_timing_worker_distinguishes_both_faces():
    from pcb_studio.presentation.task_worker import TaskWorker
    worker=TaskWorker(lambda progress:None)
    worker.report("Planning top isolation")
    worker.report("Isolation and residual coverage: 12.25 s")
    worker.report("Planning bottom isolation and shared drilling/cutout")
    worker.report("Drilling paths: 1.50 s")
    worker.report("Isolation and residual coverage: 21.50 s")
    assert worker.metrics==dict(top_isolation_s=12.25,bottom_isolation_s=21.5,
                                isolation_s=33.75,drilling_s=1.5)
    cached=TaskWorker(lambda progress:None)
    cached.report("Double-sided CAM cache hit")
    assert cached.metrics=={}


def test_face_timing_history_migrates_existing_database(tmp_path,monkeypatch):
    import sqlite3
    from pcb_studio.infrastructure.persistence import performance as perf
    path=tmp_path/"legacy.sqlite3"
    monkeypatch.setenv("PCB_STUDIO_PERF_HISTORY",str(path))
    monkeypatch.delenv("PCB_STUDIO_DISABLE_PERF_HISTORY",raising=False)
    with sqlite3.connect(path) as db:
        legacy=[name for name in perf.COLUMNS if name not in perf.FACE_COLUMNS]
        db.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, "+",".join(
            name+(" REAL" if name.endswith("_s") else " TEXT") for name in legacy)+")")
        db.execute("INSERT INTO runs (operation,total_s) VALUES ('CAM',10)")
    rows=perf.read_history()
    assert len(rows)==1 and rows[0]["total_s"]==10
    assert all(rows[0][key] is None for key in perf.FACE_COLUMNS)
    assert perf.record_run(operation="Double-sided CAM",total_s=30,top_isolation_s=10,
                           bottom_isolation_s=15,isolation_s=25)
    rows=perf.read_history()
    assert len(rows)==2 and rows[0]["top_isolation_s"]==10 and rows[0]["bottom_isolation_s"]==15
    assert rows[1]["total_s"]==10
    assert perf.export_csv(tmp_path/"timings.csv")==2


def test_double_cam_persists_face_metrics(window,tmp_path,monkeypatch):
    from pcb_studio.domain.work_frame import RegistrationSettings
    from pcb_studio.infrastructure.cam.multi_tool_preview import ToolSpec
    from pcb_studio.infrastructure.persistence import performance as perf
    from pcb_studio.presentation.cache_dialog import CacheDialog
    monkeypatch.setenv("PCB_STUDIO_PERF_HISTORY",str(tmp_path/"face.sqlite3"))
    monkeypatch.delenv("PCB_STUDIO_DISABLE_PERF_HISTORY",raising=False)
    monkeypatch.setenv("PCB_STUDIO_DISABLE_CACHE","1")
    top=tmp_path/"top.gbr"
    top.write_bytes((ROOT/"bottom.gbr").read_bytes())
    assert load(window,top=str(top))
    window.registration=RegistrationSettings((10.,)*4,"x",3.,1.)
    assert window.start_double_cam(top_tools=(ToolSpec(.4),),bottom_tools=(ToolSpec(.3),),
        top_target_mm=.4,bottom_target_mm=.3,cutout_diameter_mm=1.,tabs=())
    wait_until(lambda:not window.busy)
    assert window.double_cam_job is not None,window.message.text()
    latest=perf.read_history()[0]
    assert latest["operation"]=="Double-sided CAM" and latest["outcome"]=="complete"
    assert latest["top_isolation_s"]>=0 and latest["bottom_isolation_s"]>=0
    assert latest["isolation_s"]==pytest.approx(latest["top_isolation_s"]+latest["bottom_isolation_s"])
    assert latest["geometry_s"]>=0 and latest["cutout_s"]>=0 and latest["drilling_s"]>=0
    dialog=CacheDialog(parent=window)
    assert "Isolation: Top" in dialog.history.text() and "Bottom" in dialog.history.text()
    dialog.close()
