"""Local cache is disposable and bound to verified source bytes and settings."""
import json
from hashlib import sha256
import pytest
pytest.importorskip("PySide6")
pytest.importorskip("shapely")
pytest.importorskip("gerbonara")
from pcb_studio.infrastructure.cam import project_file as pf
from pcb_studio.infrastructure.cam import project_cache as pc
from pcb_studio.domain.work_frame import WorkFrame
from test_desktop_preview import app,window
from test_desktop_import import load
from test_desktop_cam import SETTINGS
from test_nc_stage_preview import SETUP,PARAMS
from test_desktop_tasks import wait_until


@pytest.fixture
def local_cache(monkeypatch,tmp_path):
    root=tmp_path/"cache"
    monkeypatch.setenv("PCB_STUDIO_CACHE_DIR",str(root))
    monkeypatch.delenv("PCB_STUDIO_DISABLE_CACHE",raising=False)
    return root


def test_save_seeds_cache_and_reopen_without_parser_or_cam(window,tmp_path,local_cache,monkeypatch):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    window.set_work_frame(WorkFrame((33,-3),"x"))
    assert window.write_nc_previews(tmp_path,SETUP,PARAMS)
    before=window.cam_geometry
    job=window.cam_job
    project=window.project
    path=tmp_path/"cache.pcbstudio.json"
    window.write_project(path)
    assert len(list(local_cache.glob("*.cache")))==2
    def fail(*a,**kw):
        raise AssertionError("Expensive operation should not run")
    monkeypatch.setattr(pf,"_import_verified",fail)
    monkeypatch.setattr(pf,"plan_geometry_job",fail)
    assert window.start_open_project(path)
    wait_until(lambda:not window.busy)
    assert "Local cache hit" in window.message.text()
    assert window.project==project and window.cam_job==job
    assert window.cam_geometry==before
    assert window.nc_settings==(SETUP,PARAMS)
    assert window.work_frame==WorkFrame((33,-3),"x")
    assert window.write_nc_previews(tmp_path,SETUP,PARAMS)


def test_cache_miss_corruption_and_setting_changes(window,tmp_path,local_cache):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    path=tmp_path/"project.pcbstudio.json"
    window.write_project(path)
    cache=local_cache/(pc.cache_key(window.project.name,window.project_sources,pf.cam_settings(window.cam_geometry))+".cache")
    cache.write_bytes(b"truncated")
    assert window.read_project(path)
    assert "recalculated" in window.message.text()
    assert window.read_project(path)
    assert "Local cache hit" in window.message.text()
    d=json.loads(path.read_text())
    d["cam"]["tab_anchors"]=[]
    path.write_text(json.dumps(d))
    assert window.read_project(path)
    assert "recalculated" in window.message.text()
    assert not window.cam_job.cutout.tab_gaps
    # Frame change does not invalidate canonical cache.
    d["work_frame"]["origin"]=[4,5]
    path.write_text(json.dumps(d))
    assert window.read_project(path)
    assert "Local cache hit" in window.message.text()
    assert window.work_frame.origin==(4,5)
    # Source integrity must be checked even if stored digest/key stays the same.
    d["sources"][0]["base64"]="YQ=="
    path.write_text(json.dumps(d))
    assert not window.read_project(path)
    assert "checksum" in window.message.text()


def test_disabled_cache_and_unplanned_project(window,tmp_path,local_cache,monkeypatch):
    assert load(window)
    path=tmp_path/"plain.pcbstudio.json"
    window.write_project(path)
    assert window.read_project(path)
    assert "Local cache hit" in window.message.text()
    assert window.cam_job is None
    monkeypatch.setenv("PCB_STUDIO_DISABLE_CACHE","1")
    assert window.read_project(path)
    assert "recalculated" in window.message.text()
    assert window.cam_job is None


def test_engine_change_and_unwritable_cache(window,tmp_path,local_cache,monkeypatch):
    assert load(window)
    path=tmp_path/"plain.pcbstudio.json"
    window.write_project(path)
    monkeypatch.setattr(pc,"engine_fingerprint",lambda:"different-engine")
    assert window.read_project(path)
    assert "recalculated" in window.message.text()
    blocker=tmp_path/"not-a-directory"
    blocker.write_text("file")
    monkeypatch.setenv("PCB_STUDIO_CACHE_DIR",str(blocker))
    window.write_project(path)
    assert window.read_project(path)
    assert "recalculated" in window.message.text()


def test_structurally_invalid_cache_is_rebuilt(window,tmp_path,local_cache):
    assert load(window)
    path=tmp_path/"plain.pcbstudio.json"
    window.write_project(path)
    entry=next(local_cache.glob("*.cache"))
    # Valid envelope checksum but invalid model: no arbitrary object construction.
    payload=b'{"project":{"unknown":1},"job":null}'
    entry.write_bytes(sha256(entry.stem.encode()+payload).hexdigest().encode()+b"\n"+payload)
    assert window.read_project(path)
    assert "recalculated" in window.message.text()


def test_direct_import_reuses_geometry(window,local_cache,monkeypatch):
    assert load(window)
    project=window.project
    def fail(*a,**kw):
        raise AssertionError("Parser must not run on import cache hit")
    monkeypatch.setattr(pf,"_import_verified",fail)
    assert load(window),window.message.text()
    assert window.project==project


def test_direct_import_invalidates_changed_bytes(window,tmp_path,local_cache,monkeypatch):
    from test_desktop_import import ROOT
    source=tmp_path/"bottom.gbr"
    source.write_bytes((ROOT/"bottom.gbr").read_bytes())
    assert load(window,bottom=str(source))
    source.write_bytes(source.read_bytes()+b"\n")
    original=pf._import_verified
    calls=[]
    def count(*a,**kw):
        calls.append(True)
        return original(*a,**kw)
    monkeypatch.setattr(pf,"_import_verified",count)
    assert load(window,bottom=str(source))
    assert len(calls)==1
    assert load(window,bottom=str(source))
    assert len(calls)==1


def test_cam_miss_reuses_import_geometry(window,tmp_path,local_cache,monkeypatch):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    path=tmp_path/"changed.pcbstudio.json"
    window.write_project(path)
    d=json.loads(path.read_text())
    d["cam"]["tab_anchors"]=[]
    path.write_text(json.dumps(d))
    def fail(*a,**kw):
        raise AssertionError("CAM settings must not invalidate imported geometry")
    monkeypatch.setattr(pf,"_import_verified",fail)
    assert window.read_project(path),window.message.text()
    assert "recalculated" in window.message.text()
    assert not window.cam_job.cutout.tab_gaps


def test_incomplete_cam_not_cached(window,tmp_path,local_cache,monkeypatch):
    from dataclasses import replace
    from pcb_studio.infrastructure.cam.job_preview import JobDiagnostic
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    job=window.cam_job
    rejected=replace(job,diagnostics=job.diagnostics+(JobDiagnostic(
        "isolation_pass_rejected","Pass 2/5: leaves board"),))
    path=tmp_path/"incomplete.pcbstudio.json"
    pf.save_project(path,window.project,window.project_sources,window.work_frame,
                    window.cam_geometry,None,job=rejected)
    key=pc.cache_key(window.project.name,window.project_sources,pf.cam_settings(window.cam_geometry))
    # A successful direct CAM run already created a valid cache. Saving an
    # incomplete job must not replace that record.
    assert pc.read_cache(key)==(window.project,job)
    # Even a correctly encoded incomplete CAM record must not count as a hit.
    assert pc.write_cache(key,window.project,rejected)
    result=pf.load_project(path,with_cache_status=True)
    assert not result[-1]
    assert result[4]==job


def test_cam_cache_matches_disabled_cache(window,tmp_path,local_cache,monkeypatch):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    path=tmp_path/"compare.pcbstudio.json"
    window.write_project(path)
    warm=pf.load_project(path,with_cache_status=True)
    assert warm[-1]
    monkeypatch.setenv("PCB_STUDIO_DISABLE_CACHE","1")
    cold=pf.load_project(path,with_cache_status=True)
    assert not cold[-1]
    assert warm[:-1]==cold[:-1]


def test_legacy_project_with_missing_nc_stage_reopens(window,tmp_path,local_cache):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    assert window.write_nc_previews(tmp_path,SETUP,PARAMS)
    path=tmp_path/"legacy.pcbstudio.json"
    window.write_project(path)
    d=json.loads(path.read_text())
    d["nc"].pop("stages",None)
    d["nc"]["settings"]=d["nc"]["settings"][1:]
    path.write_text(json.dumps(d))
    assert window.read_project(path),window.message.text()
    assert window.nc_settings is None
    assert any(s.operation=="isolation" for s in window.cam_job.stages)
    assert "Saved NC settings discarded" in window.message.text()


def test_saved_nc_stage_identity_mismatch_does_not_reassign_settings(window,tmp_path,local_cache):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    assert window.write_nc_previews(tmp_path,SETUP,PARAMS)
    path=tmp_path/"identity.pcbstudio.json"
    window.write_project(path)
    d=json.loads(path.read_text())
    d["nc"]["stages"][0][1]=99
    path.write_text(json.dumps(d))
    assert window.read_project(path),window.message.text()
    assert window.nc_settings is None
    assert "Saved NC settings discarded" in window.message.text()


def test_direct_cam_cached_without_saving_project(window,local_cache,monkeypatch):
    assert load(window)
    assert window.start_cam(**SETTINGS)
    wait_until(lambda:not window.busy)
    assert "CAM cache saved" in window.message.text()
    before,job=window.cam_geometry,window.cam_job
    assert job is not None
    assert len(list(local_cache.glob("*.cache")))==2
    assert load(window)
    def fail(*a,**kw):
        raise AssertionError("CAM planner must not run on direct cache hit")
    monkeypatch.setattr(pf,"plan_geometry_job",fail)
    window.set_work_frame(WorkFrame((4,5),"x"))
    assert window.start_cam(**SETTINGS)
    wait_until(lambda:not window.busy)
    assert "CAM cache hit" in window.message.text()
    assert window.cam_geometry==before and window.cam_job==job
    assert window.work_frame==WorkFrame((4,5),"x")


def test_direct_cam_settings_change_and_disabled_cache(window,local_cache,monkeypatch):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    original=pf.plan_geometry_job
    calls=[]
    def count(*a,**kw):
        calls.append(True)
        return original(*a,**kw)
    monkeypatch.setattr(pf,"plan_geometry_job",count)
    changed=SETTINGS|{"tab_anchors":()}
    assert window.generate_cam(**changed)
    assert len(calls)==1 and "CAM cache saved" in window.message.text()
    assert window.generate_cam(**changed)
    assert len(calls)==1 and "CAM cache hit" in window.message.text()
    before=window.cam_geometry
    monkeypatch.setenv("PCB_STUDIO_DISABLE_CACHE","1")
    assert window.generate_cam(**changed)
    assert len(calls)==2 and before==window.cam_geometry


def test_direct_cam_rejects_incomplete_cache(window,local_cache,monkeypatch):
    from dataclasses import replace
    from pcb_studio.infrastructure.cam.job_preview import JobDiagnostic
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    job=window.cam_job
    bad=replace(job,diagnostics=job.diagnostics+(JobDiagnostic(
        "isolation_pass_rejected","Pass 2: leaves board"),))
    key=pc.cache_key(window.project.name,window.project_sources,SETTINGS)
    assert pc.write_cache(key,window.project,bad)
    assert window.generate_cam(**SETTINGS)
    assert window.cam_job==job and "CAM cache hit" not in window.message.text()
    assert pc.read_cache(key)==(window.project,job)


def test_direct_cam_does_not_cache_rejected_plan(window,local_cache,monkeypatch):
    from dataclasses import replace
    from pcb_studio.infrastructure.cam.job_preview import JobDiagnostic
    assert load(window)
    original=pf.plan_geometry_job
    def rejected(project,**kw):
        cam,job=original(project,**kw)
        bad=replace(job,diagnostics=job.diagnostics+(JobDiagnostic(
            "isolation_pass_rejected","Pass 2: leaves board"),))
        cam=pf.describe_geometry_job(project,bad,**SETTINGS)
        return cam,bad
    monkeypatch.setattr(pf,"plan_geometry_job",rejected)
    assert window.generate_cam(**SETTINGS)
    assert "CAM cache skipped" in window.message.text()
    assert not window.save_nc.isEnabled()
    assert len(list(local_cache.glob("*.cache")))==1


def test_cache_inventory_clear_preserves_unrelated_files(tmp_path,local_cache,window):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    count,size=pc.cache_inventory()
    assert count==2 and size>0
    unrelated=local_cache/"notes.cache"
    unrelated.write_text("keep")
    archive=local_cache/"project.pcbstudio.json"
    archive.write_text("keep")
    folder=local_cache/("a"*64+".cache")
    folder.mkdir()
    (folder/"keep").write_text("keep")
    removed,errors=pc.clear_cache()
    assert removed==2 and not errors
    assert pc.cache_inventory()==(0,0)
    assert unrelated.exists() and archive.exists() and (folder/"keep").exists()


def test_cache_manager_session_stats_and_confirmation(window,local_cache,monkeypatch):
    from pcb_studio.presentation.cache_dialog import CacheDialog
    from PySide6.QtWidgets import QMessageBox
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    assert window.generate_cam(**SETTINGS)
    dialog=CacheDialog(window._cam_cache_hits,window._cam_cache_misses,window)
    assert "2 entries" in dialog.storage.text()
    assert "1 hits / 1 misses" in dialog.stats.text()
    assert "50.0%" in dialog.stats.text()
    monkeypatch.setattr(QMessageBox,"question",lambda *a: QMessageBox.StandardButton.No)
    dialog.confirm_clear()
    assert pc.cache_inventory()[0]==2
    monkeypatch.setattr(QMessageBox,"question",lambda *a: QMessageBox.StandardButton.Yes)
    dialog.confirm_clear()
    assert pc.cache_inventory()==(0,0)
    assert "Removed 2" in dialog.notice.text()
    assert window.cam_job is not None
    dialog.close()


def test_cache_manager_disabled_environment(local_cache,monkeypatch,window):
    from pcb_studio.presentation.cache_dialog import CacheDialog
    monkeypatch.setenv("PCB_STUDIO_DISABLE_CACHE","1")
    dialog=CacheDialog(parent=window)
    assert "disabled" in dialog.state.text()
    assert dialog.path.text()==str(local_cache)
    assert not dialog.clear_button.isEnabled()
    assert not dialog.folder_button.isEnabled()
    dialog.close()


def test_isolation_mode_separates_cache_and_project(window,local_cache,tmp_path):
    from pcb_studio.presentation.cam_dialog import CamDialog
    assert load(window)
    dialog=CamDialog(window.project)
    assert dialog.selection()["isolation_mode"]=="fixed"
    dialog.close()
    fixed=SETTINGS|{"isolation_mode":"fixed","passes":3}
    adaptive=fixed|{"isolation_mode":"adaptive"}
    assert window.generate_cam(**fixed)
    before=window.cam_geometry
    assert window.generate_cam(**adaptive)
    assert "CAM cache saved" in window.message.text()
    assert window.cam_geometry["settings"]["isolation_mode"]=="adaptive"
    assert window.generate_cam(**fixed)
    assert "CAM cache hit" in window.message.text()
    assert window.cam_geometry==before
    path=tmp_path/"fixed.pcbstudio.json"
    window.write_project(path)
    assert json.loads(path.read_text())["cam"]["isolation_mode"]=="fixed"
    assert window.read_project(path)
    assert window.cam_geometry==before


@pytest.mark.parametrize("workers",[2,4])
def test_parallel_cam_runtime_cache_and_async_dialog(window,local_cache,tmp_path,monkeypatch,workers):
    from pcb_studio.presentation.cam_dialog import CamDialog
    from threading import get_ident
    assert load(window)
    settings=SETTINGS|{"isolation_mode":"fixed","passes":3}
    # Independent serial calculation, without seeding the CAM cache.
    monkeypatch.setenv("PCB_STUDIO_DISABLE_CACHE","1")
    assert window.generate_cam(**settings),window.message.text()
    baseline=(window.cam_geometry,window.cam_job)
    monkeypatch.delenv("PCB_STUDIO_DISABLE_CACHE")
    actual=pf.plan_geometry_job
    calls=[]
    main_thread=get_ident()
    def tracked(*args,**kw):
        calls.append((get_ident(),kw.get("residual_workers",1)))
        return actual(*args,**kw)
    monkeypatch.setattr(pf,"plan_geometry_job",tracked)
    def select(dialog):
        assert dialog.residual_worker_selection()==1
        dialog.workers.setCurrentIndex(dialog.workers.findData(workers))
        assert dialog.residual_worker_selection()==workers
        dialog.accept()
        return dialog.result()
    monkeypatch.setattr(CamDialog,"exec",select)
    # open_cam restores the previous fixed geometry recipe, not runtime settings.
    window.open_cam()
    wait_until(lambda:not window.busy)
    assert len(calls)==1 and calls[0][0]!=main_thread and calls[0][1]==workers
    assert (window.cam_geometry,window.cam_job)==baseline
    assert "CAM cache saved" in window.message.text()
    assert f"Residual workers: {workers}" in window.message.text()
    assert "residual_workers" not in window.cam_geometry["settings"]
    path=tmp_path/"parallel.pcbstudio.json"
    window.write_project(path)
    assert "residual_workers" not in json.loads(path.read_text())["cam"]
    assert pc.cache_inventory()[0]==2
    assert pc.cache_key(window.project.name,window.project_sources,settings)==pc.cache_key(
        window.project.name,window.project_sources,json.loads(path.read_text())["cam"])
    assert window.generate_cam(**settings)
    assert len(calls)==1 and "CAM cache hit" in window.message.text()
    assert "no CAM recalculation" in window.message.text()
    assert (window.cam_geometry,window.cam_job)==baseline
    assert pc.cache_inventory()[0]==2
    assert window.read_project(path)
    assert "Local cache hit" in window.message.text()
    assert (window.cam_geometry,window.cam_job)==baseline and len(calls)==1
    # Invalid runtime settings must not be bypassed by a warm cache.
    for invalid in (True,0,9):
        with pytest.raises(ValueError,match="residual workers"):
            pf.plan_cached_cam(window.project,window.project_sources,
                               **settings,residual_workers=invalid)
    for mode in ("legacy","adaptive"):
        with pytest.raises(ValueError,match="fixed isolation mode"):
            pf.plan_cached_cam(window.project,window.project_sources,
                               **(settings|{"isolation_mode":mode}),residual_workers=workers)
    assert len(calls)==1


def test_cam_performance_selector_restricted_to_fixed(window):
    from pcb_studio.presentation.cam_dialog import CamDialog
    assert load(window)
    dialog=CamDialog(window.project)
    assert dialog.workers.isEnabled() and dialog.residual_worker_selection()==1
    assert [dialog.workers.itemData(i) for i in range(dialog.workers.count())]==[1,2,4]
    dialog.workers.setCurrentIndex(dialog.workers.findData(4))
    assert dialog.residual_worker_selection()==4
    assert "residual_workers" not in dialog.selection()
    for mode in ("adaptive","legacy"):
        dialog.mode.setCurrentIndex(dialog.mode.findData(mode))
        assert not dialog.workers.isEnabled() and dialog.residual_worker_selection()==1
    dialog.mode.setCurrentIndex(dialog.mode.findData("fixed"))
    assert dialog.workers.isEnabled() and dialog.residual_worker_selection()==1
    dialog.close()


def test_single_face_cache_key_exact_numeric_equivalence():
    from copy import deepcopy
    from math import nextafter,inf
    recipe=SETTINGS|{"isolation_mode":"fixed","passes":3}
    ui=recipe|{"cutter":1.0,"stock_margin":3.0,"tab_width":2.0,
               "tab_anchors":tuple(tuple(float(v) for v in xy) for xy in recipe["tab_anchors"])}
    before=deepcopy(ui)
    sources=[dict(role="bottom",name="bottom.gbr",sha256="a"*64)]
    def key(settings):
        return pc.cache_key("test",sources,settings)
    assert key(recipe)==key(ui)==key(json.loads(json.dumps(ui)))
    assert ui==before and type(ui["cutter"]) is float
    for changed in ({"cutter":nextafter(1.0,inf)},{"stock_margin":3.000000000000001},
                    {"tab_width":2.01},{"passes":3.0},{"passes":True},{"cutter":True},
                    {"isolation_mode":"adaptive"},{"side":"top"},
                    {"tab_anchors":((15.000000000000002,0),*recipe["tab_anchors"][1:])}):
        assert key(recipe|changed)!=key(recipe),changed
    assert key(None)!=key(recipe)
    assert pc.cache_key("other",sources,recipe)!=key(recipe)
    assert pc.cache_key("test",[sources[0]|{"sha256":"b"*64}],recipe)!=key(recipe)
    # Do not rewrite arbitrary cache namespaces or unknown recipes.
    assert key({"kind":"other","cutter":1})!=key({"kind":"other","cutter":1.0})
    assert key(recipe|{"unknown":1,"cutter":1})!=key(recipe|{"unknown":1,"cutter":1.0})
