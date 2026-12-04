"""Desktop import using actual synthetic Gerber and Excellon files."""
from pathlib import Path
import pytest
pytest.importorskip("PySide6")
pytest.importorskip("shapely")
pytest.importorskip("gerbonara")
from PySide6.QtCore import Qt
from pcb_studio.presentation.import_dialog import ImportDialog
from test_desktop_preview import app, window

ROOT=Path(__file__).resolve().parents[1]/"examples"/"synthetic_board"


def load(w,**kwargs):
    settings=dict(name="Imported fixture",bottom=str(ROOT/"bottom.gbr"),
                  drills=(str(ROOT/"drills.drl"),),outline=str(ROOT/"outline.gbr"))
    settings.update(kwargs)
    return w.import_files(**settings)


def test_import_layers(window,app):
    assert load(window),window.message.text()
    assert window.data is None
    assert window.project.copper[0].side=="bottom"
    assert len(window.project.drills[0].drills)==2
    assert window.project.outline is not None
    assert window.views.currentWidget() is window.board
    assert window.tree.topLevelItem(0).childCount()==3
    assert not window.slider.isEnabled()
    app.processEvents()
    assert not window.grab().isNull()


def test_layer_visibility(window):
    assert load(window)
    item=window.tree.topLevelItem(0).child(0)
    item.setCheckState(0,Qt.CheckState.Unchecked)
    assert ("copper",0) in window.board.hidden_layers
    item.setCheckState(0,Qt.CheckState.Checked)
    assert not window.board.hidden_layers


def test_failed_import_keeps_previous(window):
    assert load(window)
    old=window.project
    assert not load(window,bottom="missing.gbr")
    assert window.project is old
    assert window.views.currentWidget() is window.board
    assert "Import failed" in window.message.text()


def test_duplicate_file_roles_rejected(window):
    old=window.data
    assert not load(window,top=str(ROOT/"bottom.gbr"))
    assert window.data is old
    assert "more than once" in window.message.text()


def test_optional_outline_and_drills(window):
    assert load(window,outline="",drills=())
    assert window.project.outline is None
    assert not window.project.drills
    assert "Outline not supplied" in window.diagnostics.text()


def test_switch_back_to_cam_demo(window):
    assert load(window)
    window.load.click()
    assert window.project is None
    assert window.views.currentWidget() is window.canvas
    assert window.slider.maximum()==1472
    assert window.slider.isEnabled()


def test_dialog_roles(app):
    dialog=ImportDialog()
    dialog.name.setText("Test")
    dialog.bottom.setText(str(ROOT/"bottom.gbr"))
    dialog.drills.addItem(str(ROOT/"drills.drl"))
    assert dialog.selection()["bottom"].endswith("bottom.gbr")
    assert dialog.selection()["top"]==""
    assert len(dialog.selection()["drills"])==1
    dialog.close()


def test_import_error_reports_original_role_and_filename(window,tmp_path):
    assert load(window)
    old=window.project
    broken=tmp_path/"different-board-Edge_Cuts.gbr"
    broken.write_text("%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0.1*%\nD10*\n"
                      "X0Y0D02*\nX10000000Y0D01*\nM02*\n")
    assert not load(window,outline=str(broken))
    assert window.project is old
    assert "outline [different-board-Edge_Cuts.gbr]" in window.message.text()
    assert "closed and simple" in window.message.text()



def test_copper_view_presets_preserve_work_frame_and_other_layers(window,tmp_path):
    top=tmp_path/"top.gbr"
    top.write_bytes((ROOT/"bottom.gbr").read_bytes())
    assert load(window,top=str(top)),window.message.text()
    from pcb_studio.domain.work_frame import WorkFrame
    window.set_work_frame(WorkFrame((12.,3.),"x"))
    frame=window.work_frame
    project=window.project
    root=window.tree.topLevelItem(0)
    drill=root.child(len(project.copper))
    drill.setCheckState(0,Qt.CheckState.Unchecked)
    for mode in ("top","bottom","all"):
        window.apply_copper_view(window.copper_view.findData(mode))
        assert window.copper_view.currentData()==mode
        expected={("copper",i) for i,layer in enumerate(project.copper)
                  if mode!="all" and layer.side!=mode}
        assert window.board.hidden_layers==expected|{("drill",0)}
        for i in range(len(project.copper)):
            assert (root.child(i).checkState(0)==Qt.CheckState.Checked)==(("copper",i) not in expected)
        assert window.work_frame==frame and window.project is project
    for i in range(len(project.copper)):
        root.child(i).setCheckState(0,Qt.CheckState.Unchecked)
    assert window.copper_view.currentData()=="custom"
    assert window.board.hidden_layers=={("copper",0),("copper",1),("drill",0)}


def test_copper_view_single_side(window):
    assert load(window)
    assert window.copper_view.currentData()=="all"
    assert not window.copper_view.model().item(window.copper_view.findData("top")).isEnabled()
    window.apply_copper_view(window.copper_view.findData("top"))
    assert not window.board.hidden_layers


@pytest.mark.parametrize("width,height",[(1120,650),(1366,720)])
def test_sidebar_scroll_and_footer_after_import(app,tmp_path,width,height):
    from PySide6.QtCore import QPoint
    from pcb_studio.application.machine_service import MachineService
    from pcb_studio.infrastructure.cnc.simulator import SimulatedMachine
    from pcb_studio.presentation.window import create_window
    w=create_window(MachineService(SimulatedMachine()))
    w.resize(width,height)
    w.show()
    try:
        def assert_layout():
            app.processEvents()
            assert w.width()==width and w.height()==height, (w.size(),w.minimumSizeHint())
            viewport=w.sidebar.viewport()
            scroll=w.sidebar.verticalScrollBar()
            assert scroll.maximum()>0
            # Sidebar buttons remain full natural height even when disabled.
            for control in (w.coords,w.grbl_inspector_button,w.double_side_setup,
                            w.plan_double_cam,w.play_double_sim,w.cpu_profile,w.graphics_status):
                assert control.height()>=control.minimumSizeHint().height(), control
            scroll.setValue(scroll.maximum())
            app.processEvents()
            top=w.graphics_status.mapTo(viewport,QPoint(0,0))
            assert 0<=top.y() and top.y()+w.graphics_status.height()<=viewport.height()
            # Task footer must always fit. Playback is intentionally visible
            # only when a motion preview is installed in the main workspace.
            assert w.playback_controls.isVisible()==(w.data is not None)
            footer=(w.task_status,w.task_progress,w.cache_manager)
            if w.data is not None:
                footer+=(w.previous,w.slider,w.next,w.stage,w.rapid)
            else:
                assert not w.previous.isVisible() and not w.slider.isVisible()
            for widget in footer:
                assert widget.isVisible()
                top=widget.mapTo(w,QPoint(0,0))
                assert 0<=top.y() and top.y()+widget.height()<=w.height(),widget
            # Dual-face commands must be reachable without sidebar scrolling.
            dual=w.project is not None and {c.side for c in w.project.copper}=={"top","bottom"}
            assert w.double_toolbar.isVisible()==dual
            if dual:
                assert w.double_side_setup.isVisible() and w.plan_double_cam.isVisible()
                for widget in (w.double_toolbar,w.toolbar_scroll):
                    top=widget.mapTo(w,QPoint(0,0))
                    assert 0<=top.y() and top.y()+widget.height()<=w.height()
                hscroll=w.double_toolbar.horizontalScrollBar()
                hscroll.setValue(hscroll.maximum())
                app.processEvents()
                viewport_dual=w.double_toolbar.viewport()
                pos=w.play_double_sim.mapTo(viewport_dual,QPoint(0,0))
                assert 0<=pos.x() and pos.x()+w.play_double_sim.width()<=viewport_dual.width()
                hscroll.setValue(0)
            scroll.setValue(0)
            app.processEvents()
            top=w.coords.mapTo(viewport,QPoint(0,0))
            assert 0<=top.y() and top.y()+w.coords.height()<=viewport.height()
        assert w.project is None
        assert_layout()
        top=tmp_path/"top.gbr"
        top.write_bytes((ROOT/"bottom.gbr").read_bytes())
        assert load(w,top=str(top)),w.message.text()
        assert w.inspect_bar.isVisible() and w.views.currentWidget() is w.board
        assert w.double_side_setup.isEnabled()
        assert_layout()
        w.diagnostics.setText("Diagnostics:\n"+"Long CAM diagnostic with wrapped detail.\n"*12)
        assert_layout()
        w.load.click()
        assert not w.inspect_bar.isVisible()
        assert_layout()
    finally:
        w.close()


def test_easyeda_open_outline_preview_approval_and_cache(window,tmp_path,monkeypatch,app):
    from test_gerbonara_adapter import EASYEDA_OUTLINE,EASYEDA_DRILL
    from pcb_studio.infrastructure.cam.project_file import import_sources,save_project,load_project
    from pcb_studio.infrastructure.cam.project_cache import cache_key
    from pcb_studio.domain.work_frame import WorkFrame
    monkeypatch.delenv("PCB_STUDIO_DISABLE_CACHE",raising=False)
    monkeypatch.setenv("PCB_STUDIO_CACHE_DIR",str(tmp_path/"cache"))
    outline=tmp_path/"outline.gko"
    outline.write_text(EASYEDA_OUTLINE,encoding="ascii")
    drill=tmp_path/"mixed.drl"
    drill.write_text(EASYEDA_DRILL.replace("X003770Y018750",
        "X003770Y018750G85X004770Y018750"),encoding="ascii")
    settings=dict(outline=str(outline),drills=(str(drill),))
    assert load(window,**settings),window.message.text()
    raw=window.project
    raw_sources=window.project_sources
    assert raw.outline is None and len(raw.open_outline_paths)==3
    assert raw.outline_gaps_mm==pytest.approx((.0003,.0005,.02))
    assert len(raw.drills[0].drills)==2 and len(raw.drills[0].slots)==1
    assert not window.plan_cam.isEnabled() and not window.plan_double_cam.isEnabled()
    assert "CAM blocked" in window.diagnostics.text()
    assert window.board.viewport is not None
    app.processEvents()
    assert not window.board.grab().isNull()
    assert import_sources(raw.name,raw_sources)==raw
    archive=tmp_path/"open.pcbstudio.json"
    save_project(archive,raw,raw_sources,WorkFrame(),None,None)
    assert load_project(archive)[0]==raw
    assert load(window,repair_outline=True,**settings),window.message.text()
    fixed=window.project
    fixed_sources=window.project_sources
    assert fixed.outline is not None and not fixed.open_outline_paths
    assert fixed.outline.repair_gaps_mm==pytest.approx(raw.outline_gaps_mm)
    assert window.plan_cam.isEnabled()
    assert "Approved endpoint corrections" in window.diagnostics.text()
    assert cache_key(raw.name,raw_sources,None)!=cache_key(fixed.name,fixed_sources,None)
    assert import_sources(fixed.name,fixed_sources)==fixed
    archive=tmp_path/"approved.pcbstudio.json"
    save_project(archive,fixed,fixed_sources,WorkFrame(),None,None)
    assert load_project(archive)[0]==fixed
    assert outline.read_text(encoding="ascii")==EASYEDA_OUTLINE
    dialog=ImportDialog()
    assert not dialog.selection()["repair_outline"]
    assert not hasattr(dialog,"repair_outline")
    dialog.close()


def test_repair_open_project_preserves_frame_and_sources(window,tmp_path,monkeypatch):
    from test_gerbonara_adapter import EASYEDA_OUTLINE
    from test_desktop_tasks import wait_until
    from PySide6.QtWidgets import QMessageBox
    from pcb_studio.domain.work_frame import WorkFrame
    from pcb_studio.infrastructure.cam.project_file import import_sources
    outline=tmp_path/"unknown-cad.gbr"
    outline.write_text(EASYEDA_OUTLINE.replace("G04 EasyEDA v6.5.61*","G04 Other CAD*"),encoding="ascii")
    assert load(window,outline=str(outline)),window.message.text()
    original=window.project
    sources=window.project_sources
    frame=WorkFrame((2.5,4.5),"x")
    window.set_work_frame(frame)
    window.tree.topLevelItem(0).child(0).setCheckState(0,Qt.CheckState.Unchecked)
    hidden=frozenset(window.board.hidden_layers)
    assert window.repair_outline_button.isEnabled()
    assert not window.plan_cam.isEnabled()
    monkeypatch.setattr(QMessageBox,"question",lambda *a:QMessageBox.StandardButton.No)
    window.repair_outline_button.click()
    assert window.project is original and not window.busy
    outline.unlink()  # repair uses embedded source bytes, not the disk file
    monkeypatch.setattr(QMessageBox,"question",lambda *a:QMessageBox.StandardButton.Yes)
    window.repair_outline_button.click()
    wait_until(lambda:not window.busy)
    assert window.project.outline is not None,window.message.text()
    assert window.work_frame==frame and frozenset(window.board.hidden_layers)==hidden
    assert window.project.copper==original.copper and window.project.drills==original.drills
    assert window.plan_cam.isEnabled() and window.repair_outline_button.isHidden()
    assert [(s["sha256"],s["base64"]) for s in sources]==[
        (s["sha256"],s["base64"]) for s in window.project_sources]
    assert not any(s.get("repair_outline") for s in sources)
    assert import_sources(original.name,window.project_sources)==window.project


@pytest.mark.parametrize("names",[
    ("Gerber_TopLayer.GTL","Gerber_BottomLayer.GBL","Gerber_BoardOutlineLayer.GKO","Drill_PTH_Through.DRL"),
    ("board-F_Cu.gbr","board-B_Cu.gbr","board-Edge_Cuts.gbr","board-PTH.drl"),
    ("layer1.gbr","layer2.gbr","shape.gbr","holes.xln"),
])
def test_zip_import_uses_common_roles_or_x2_attributes(window,tmp_path,names):
    from zipfile import ZipFile
    archive=tmp_path/"board.zip"
    copper=(ROOT/"bottom.gbr").read_bytes()
    outline=(ROOT/"outline.gbr").read_bytes()
    with ZipFile(archive,"w") as z:
        top,bottom,edge=copper,copper,outline
        if names[0]=="layer1.gbr":
            top=b"%TF.FileFunction,Copper,L1,Top*%\n"+copper
            bottom=b"%TF.FileFunction,Copper,L2,Bot*%\n"+copper
            edge=b"%TF.FileFunction,Profile,NP*%\n"+outline
        for name,data in zip(names,(top,bottom,edge,(ROOT/"drills.drl").read_bytes())):
            z.writestr("nested/"+name,data)
        z.writestr("README.txt","Documentation")
        z.writestr("board-F_Mask.gbr","ignored auxiliary layer")
    assert window.import_files(name="Archive PCB",archive=str(archive)),window.message.text()
    assert {layer.side for layer in window.project.copper}=={"top","bottom"}
    assert window.project.outline is not None and len(window.project.drills[0].drills)==2
    assert len(window.project_sources)==4 and window.plan_cam.isEnabled()
    archive.unlink()
    target=tmp_path/"archive.pcbstudio.json"
    window.write_project(target)
    assert window.read_project(target),window.message.text()


@pytest.mark.parametrize("extra,content",[
    ("another.GBL",b"duplicate bottom"),
    ("unknown.gbr",b"%FSLAX46Y46*%"),
    ("conflicting.GTL",b"%TF.FileFunction,Copper,L2,Bot*%"),
    ("inner.gbr",b"%TF.FileFunction,Copper,L2,Inr*%"),
])
def test_zip_import_does_not_guess_conflicting_or_unsupported_roles(window,tmp_path,extra,content):
    from zipfile import ZipFile
    assert load(window)
    previous=window.project
    archive=tmp_path/"ambiguous.zip"
    with ZipFile(archive,"w") as z:
        z.write(ROOT/"bottom.gbr","board.GBL")
        z.writestr(extra,content)
    assert not window.import_files(name="Ambiguous",archive=str(archive))
    assert window.project is previous
    assert "Import failed" in window.message.text()


def test_dialog_zip_selection_uses_standard_worker(window,tmp_path,monkeypatch):
    from zipfile import ZipFile
    from PySide6.QtWidgets import QFileDialog,QDialog
    from test_desktop_tasks import wait_until
    archive=tmp_path/"fixture.zip"
    with ZipFile(archive,"w") as z:
        z.write(ROOT/"bottom.gbr","board.GBL")
        z.write(ROOT/"outline.gbr","board.GKO")
    monkeypatch.setattr(QFileDialog,"getOpenFileName",lambda *a:(str(archive),""))
    def choose(dialog):
        dialog._choose_archive()
        wait_until(lambda:not dialog.scanning)
        assert dialog.selection()["archive"]==str(archive)
        assert not dialog.selection()["bottom"]
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(ImportDialog,"exec",choose)
    window.open_import()
    wait_until(lambda:not window.busy)
    assert window.project.name=="fixture" and window.project.outline is not None
    assert window.plan_cam.isEnabled()


def test_zip_workspace_manual_review_and_original_snapshot(window,tmp_path,monkeypatch):
    from zipfile import ZipFile
    from PySide6.QtWidgets import QDialog
    from test_desktop_tasks import wait_until
    archive=tmp_path/"workspace.zip"
    with ZipFile(archive,"w") as z:
        z.writestr("nested/custom.gbr",b"G04 EasyEDA v6.5.61*\n"+(ROOT/"bottom.gbr").read_bytes())
        z.write(ROOT/"outline.gbr","board.GKO")
        z.writestr("README.txt","Notes")
        z.writestr("board-F_Mask.gbr","Auxiliary")
    def choose(dialog):
        assert dialog.manual.isHidden()
        dialog.advanced.setChecked(True)
        assert not dialog.manual.isHidden()
        dialog.advanced.setChecked(False)
        dialog.load_archive(archive)
        wait_until(lambda:not dialog.scanning)
        assert dialog.table.rowCount()==4
        assert "EasyEDA" in dialog.generator.text()
        assert "6.5.61" in dialog.generator.text()
        assert not dialog.import_button.isEnabled()
        custom=dialog.combos[0]
        assert custom.currentData()=="unknown"
        custom.setCurrentIndex(custom.findData("bottom"))
        assert dialog.import_button.isEnabled()
        dialog.auto_detect.click()
        assert not dialog.import_button.isEnabled()
        dialog.combos[0].setCurrentIndex(dialog.combos[0].findData("bottom"))
        assert dialog.import_button.isEnabled()
        dialog.accept()
        assert dialog.result()==QDialog.DialogCode.Accepted
        archive.unlink()
        return dialog.result()
    monkeypatch.setattr(ImportDialog,"exec",choose)
    window.open_import()
    wait_until(lambda:not window.busy)
    assert window.project is not None,window.message.text()
    assert window.project.name=="workspace"
    assert window.project.copper[0].side=="bottom"
    assert window.project.outline is not None
    assert {s["name"] for s in window.project_sources}=={"custom.gbr","board.GKO"}
    assert window.plan_cam.isEnabled()


def test_zip_workspace_blocks_duplicate_roles_and_invalid_archive(app,tmp_path):
    from test_desktop_tasks import wait_until
    from zipfile import ZipFile
    archive=tmp_path/"duplicate.zip"
    with ZipFile(archive,"w") as z:
        z.write(ROOT/"bottom.gbr","first.GBL")
        z.write(ROOT/"bottom.gbr","second.GBL")
    dialog=ImportDialog()
    dialog.load_archive(archive)
    wait_until(lambda:not dialog.scanning)
    assert not dialog.import_button.isEnabled()
    assert "Duplicate" in dialog.status.text()
    dialog.combos[1].setCurrentIndex(dialog.combos[1].findData("ignore"))
    assert dialog.import_button.isEnabled()
    dialog.load_archive(tmp_path/"missing.zip")
    wait_until(lambda:not dialog.scanning)
    assert not dialog.import_button.isEnabled() and dialog.table.rowCount()==0
    dialog.close()


def test_reviewed_plating_roles_survive_save_and_reject_conflicts(tmp_path,monkeypatch):
    from zipfile import ZipFile
    from test_gerbonara_adapter import EASYEDA_DRILL
    from pcb_studio.infrastructure.cam.archive_inspector import inspect_archive,reviewed_sources
    from pcb_studio.infrastructure.cam.project_file import import_sources,save_project,load_project
    from pcb_studio.infrastructure.cam.project_cache import cache_key
    from pcb_studio.domain.work_frame import WorkFrame
    monkeypatch.setenv("PCB_STUDIO_CACHE_DIR",str(tmp_path/"cache"))
    monkeypatch.delenv("PCB_STUDIO_DISABLE_CACHE",raising=False)
    path=tmp_path/"plating.zip"
    npth="M48\n; #@! TF.FileFunction,NonPlated,1,2,NPTH\nFMAT,2\nMETRIC\nT1C3.200\n%\nG90\nG05\nT1\nX4.1Y-3.5\nM30\n"
    with ZipFile(path,"w") as z:
        z.write(ROOT/"bottom.gbr","board.GBL")
        z.writestr("Drill_PTH_Through.DRL",EASYEDA_DRILL)
        z.writestr("mounting.drl",npth)
    rows=inspect_archive(path)
    assert [r.role for r in rows]==["bottom","drill_pth","drill_npth"]
    sources=reviewed_sources(rows,[r.role for r in rows])
    project=import_sources("Plating",sources)
    layers={layer.source:layer for layer in project.drills}
    assert all(d.plated is True for d in layers["Drill_PTH_Through.DRL"].drills)
    assert all(d.plated is False for d in layers["mounting.drl"].drills)
    saved=tmp_path/"plating.pcbstudio.json"
    save_project(saved,project,sources,WorkFrame(),None,None)
    assert load_project(saved)[0]==project
    with pytest.raises(ValueError,match="plating conflicts"):
        reviewed_sources(rows,["bottom","drill_npth","drill_npth"])
    # Tamper with a saved assignment directly: verification also guards cache hits.
    wrong=[dict(s,role="drill_npth") if s["role"]=="drill_pth" else dict(s) for s in sources]
    assert cache_key("Plating",wrong,None)!=cache_key("Plating",sources,None)
    with pytest.raises(ValueError,match="plating conflicts"):
        import_sources("Plating",wrong)


@pytest.mark.parametrize("close_dialog",[False,True])
def test_archive_scan_responsive_and_cooperatively_cancelled(app,tmp_path,monkeypatch,close_dialog):
    from threading import Event,get_ident
    from time import sleep,monotonic
    from PySide6.QtCore import QTimer
    from pcb_studio.presentation import import_dialog as module
    from test_desktop_tasks import wait_until
    entered=Event()
    caller=get_ident()
    identities=[]
    def slow(path,*,progress,cancelled):
        identities.append(get_ident())
        progress("Controlled archive scan")
        entered.set()
        deadline=monotonic()+5
        while not cancelled() and monotonic()<deadline:
            sleep(.01)
        if not cancelled():
            raise RuntimeError("Cancellation was not delivered")
        raise InterruptedError("Cancelled")
    monkeypatch.setattr(module,"inspect_archive",slow)
    dialog=ImportDialog()
    dialog.show()
    try:
        assert dialog.load_archive(tmp_path/"controlled.zip")
        wait_until(lambda:entered.is_set() and "Controlled" in dialog.status.text())
        assert dialog.scanning and not dialog.import_button.isEnabled()
        assert not dialog.browse_zip.isEnabled() and not dialog.advanced.isEnabled()
        assert not dialog.load_archive(tmp_path/"other.zip")
        ticks=[]
        QTimer.singleShot(30,lambda:ticks.append(True))
        wait_until(lambda:bool(ticks))
        if close_dialog:
            dialog.reject()
        else:
            dialog.stop_scan.click()
        wait_until(lambda:not dialog.scanning)
        assert identities==[identities[0]] and identities[0]!=caller
        assert not dialog.import_button.isEnabled()
        assert dialog.table.rowCount()==0
        if close_dialog:
            assert not dialog.isVisible()
        else:
            assert dialog.isVisible() and "cancelled" in dialog.status.text()
            assert dialog.browse_zip.isEnabled()
    finally:
        if dialog.scanning:
            dialog.reject()
            wait_until(lambda:not dialog.scanning)
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("width,height",[(800,500),(1000,570)])
def test_import_workspace_footer_and_advanced_scroll(app,width,height):
    from PySide6.QtCore import QPoint
    dialog=ImportDialog()
    dialog.resize(width,height)
    dialog.show()
    try:
        for advanced in (False,True,False):
            dialog.advanced.setChecked(advanced)
            app.processEvents()
            for control in (dialog.import_button,dialog.status,dialog.generator):
                assert control.isVisible()
                p=control.mapTo(dialog,QPoint(0,0))
                assert 0<=p.y() and p.y()+control.height()<=dialog.height()
            assert dialog.manual_scroll.isVisible()==advanced
            if advanced:
                assert dialog.manual_scroll.verticalScrollBar().maximum()>0
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("header,expected",[
    (b"%TF.GenerationSoftware,KiCad,Pcbnew,10.0.5*%",("KiCad","10.0.5")),
    (b"G04 EasyEDA v6.5.61, 2026-12-02*",("EasyEDA","6.5.61")),
    (b";EasyEDA v6.5.61",("EasyEDA","6.5.61")),
    (b"%TF.GenerationSoftware,Cadence,OrCAD,23.1*%",("OrCAD","23.1")),
    (b"README: see EasyEDA", (None,None)),
    (b"%TF.GenerationSoftware,KiCad,Pcbnew,10.0.5*%\nG04 EasyEDA v6.5.61*",("Mixed / conflicting CAD metadata",None)),
    (b"G04 KiCad v9.0.1*\nG04 KiCad v10.0.5*",("KiCad",None)),
])
def test_generator_detection_from_metadata(header,expected):
    from pcb_studio.infrastructure.cam.archive_inspector import _generator
    assert _generator(header)==expected


def test_cancelled_archive_inventory_does_not_return_partial_rows(tmp_path):
    from zipfile import ZipFile
    from pcb_studio.infrastructure.cam.archive_inspector import inspect_archive
    archive=tmp_path/"cancel.zip"
    with ZipFile(archive,"w") as z:
        z.write(ROOT/"bottom.gbr","board.GBL")
        z.write(ROOT/"outline.gbr","board.GKO")
    messages=[]
    with pytest.raises(InterruptedError):
        inspect_archive(archive,progress=messages.append,cancelled=lambda:bool(messages))
    assert len(messages)==1


@pytest.mark.parametrize("header,name,expected",[
    (";TYPE=PLATED","anonymous.drl","drill_pth"),
    (";TYPE=NON_PLATED","anonymous.drl","drill_npth"),
    (";TYPE=PLATED","board-NPTH.drl","unknown"),
    (";TYPE=PLATED\n; #@! TF.FileFunction,NonPlated,1,2,NPTH","anonymous.drl","unknown"),
])
def test_explicit_excellon_type_is_detected_without_cad_identity(header,name,expected):
    from pcb_studio.infrastructure.cam.archive_inspector import _classify
    assert _classify(name,("M48\n"+header+"\nM30\n").encode("ascii"))[0]==expected


def test_cad_identity_artwork_has_offline_fallback(app,tmp_path):
    from pcb_studio.presentation.cad_identity import cad_identity_pixmap,LOGO_SIZE
    from PySide6.QtGui import QImage,QColor
    kicad=cad_identity_pixmap("KiCad",tmp_path)
    assert not kicad.isNull()
    assert kicad.size()==LOGO_SIZE*2
    assert kicad.devicePixelRatio()==2
    for name in ("EasyEDA","Altium Designer","EAGLE","Proteus","OrCAD","Cadence","Unknown",
                 "Mixed / conflicting CAD metadata"):
        assert cad_identity_pixmap(name,tmp_path).isNull()
    # Synthetic local image exercises the image loader without vendor assets.
    source=QImage(200,40,QImage.Format.Format_ARGB32)
    source.fill(QColor("#2765a2"))
    assert source.save(str(tmp_path/"easyeda.png"))
    local=cad_identity_pixmap("EasyEDA",tmp_path)
    assert not local.isNull()
    assert local.toImage()!=kicad.toImage()
    (tmp_path/"easyeda.png").write_bytes(b"not an image")
    assert cad_identity_pixmap("EasyEDA",tmp_path).isNull()


def test_generator_logo_link_and_text_fallback(app,monkeypatch):
    from pcb_studio.presentation import import_dialog as module
    urls=[]
    monkeypatch.setattr(module.QDesktopServices,"openUrl",lambda url:urls.append(url.toString()) or True)
    dialog=ImportDialog()
    try:
        dialog._set_cad_logo("KiCad")
        assert not dialog.generator_badge.isHidden()
        dialog.generator_badge.click()
        assert urls==["https://www.kicad.org/"]
        dialog._set_cad_logo("Unknown")
        assert dialog.generator_badge.isHidden()
        assert dialog.generator_badge.icon().isNull()
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


def test_empty_drill_explicit_metadata_cannot_be_overridden(tmp_path):
    from zipfile import ZipFile
    from pcb_studio.infrastructure.cam.archive_inspector import inspect_archive,reviewed_sources
    archive=tmp_path/"empty.zip"
    with ZipFile(archive,"w") as z:
        z.write(ROOT/"bottom.gbr","board.GBL")
        z.writestr("empty.drl","M48\r\n;TYPE=NON_PLATED\r\nMETRIC\r\n%\r\nM30\r\n")
    rows=inspect_archive(archive)
    assert rows[1].role=="drill_npth"
    with pytest.raises(ValueError,match="plating conflicts"):
        reviewed_sources(rows,["bottom","drill_pth"])


def test_reviewed_zip_preserves_legacy_geometry(tmp_path):
    from zipfile import ZipFile
    from runpy import run_path
    archive=tmp_path/"board.zip"
    with ZipFile(archive,"w") as z:
        z.write(ROOT/"bottom.gbr","board.GBL")
        z.write(ROOT/"bottom.gbr","board.GTL")
        z.write(ROOT/"outline.gbr","board.GKO")
        z.write(ROOT/"drills.drl","holes.drl")
        z.writestr("board.GTS","Auxiliary")
    script=Path(__file__).resolve().parents[1]/"research"/"check_import_workspace.py"
    report=run_path(str(script))["compare"](archive)
    assert report["geometry_equal"] and report["source_bytes_equal"]
    assert report["copper_layers"]==2 and report["drills"]==2
    assert report["selected_files"]==4 and report["ignored_files"]==1
    assert report["outline_closed"] and not report["manufacturing_ready"]


def test_repeated_import_dialog_releases_qt_children(window,app,tmp_path,monkeypatch):
    from zipfile import ZipFile
    from PySide6.QtCore import QCoreApplication,QEvent
    from test_desktop_tasks import wait_until
    archive=tmp_path/"repeat.zip"
    with ZipFile(archive,"w") as z:
        z.write(ROOT/"bottom.gbr","board.GBL")
        z.write(ROOT/"outline.gbr","board.GKO")
    old=window.project
    for accept in (False,True,False):
        def choose(dialog):
            dialog.load_archive(archive)
            wait_until(lambda:not dialog.scanning)
            assert dialog.import_button.isEnabled()
            if accept:
                dialog.accept()
            else:
                dialog.reject()
            return dialog.result()
        monkeypatch.setattr(ImportDialog,"exec",choose)
        window.open_import()
        wait_until(lambda:not window.busy)
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        app.processEvents()
        assert not window.findChildren(ImportDialog)
        if accept:
            assert window.project is not old
            old=window.project
        else:
            assert window.project is old
