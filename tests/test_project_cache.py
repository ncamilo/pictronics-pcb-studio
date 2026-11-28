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
    assert len(list(local_cache.glob("*.cache")))==1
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
    cache=next(local_cache.glob("*.cache"))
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
