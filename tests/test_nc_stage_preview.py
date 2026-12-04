import json
import pytest
pytest.importorskip("PySide6")
pytest.importorskip("shapely")
pytest.importorskip("gerbonara")
from pcb_studio.domain.depth import DepthSetup
from pcb_studio.domain.tools import ProcessSettings
from pcb_studio.infrastructure.cam.nc_stage_preview import build_stage_nc, verify_stage_nc
from pcb_studio.presentation.nc_dialog import NcDialog
from test_desktop_preview import app,window
from test_desktop_import import load
from test_desktop_cam import SETTINGS

SETUP=DepthSetup(1.6,3,0.1)
PARAMS=(ProcessSettings(0.1,0.1,30,10000,100),
        ProcessSettings(1.6,0.8,30,10000),
        ProcessSettings(1.6,0.8,30,10000,80))


def test_nc_export_per_stage(window,tmp_path):
    assert load(window)
    assert not window.save_nc.isEnabled()
    assert window.generate_cam(**SETTINGS)
    assert window.save_nc.isEnabled()
    folder=window.write_nc_previews(tmp_path,SETUP,PARAMS)
    assert folder is not None,window.message.text()
    files=sorted(folder.glob("*.preview.nc"))
    assert len(files)==3
    for file in files:
        lines=file.read_text().splitlines()
        assert lines[1:4]==["G21","G90","G94"]
        assert lines[4]=="G0 Z3.000000"
        assert lines[5].startswith("G0 X")
        assert lines[-2]=="G0 Z3.000000"
        assert not any(line.startswith(("M","S","T")) for line in lines)
    manifest=json.loads((folder/"manifest.json").read_text())
    assert not manifest["manufacturing_ready"]
    assert manifest["virtual_tools"]
    assert [s["operation"] for s in manifest["stages"]]==["isolation","drill","cutout_external"]
    assert sum(s["collapsed_moves"] for s in manifest["stages"])==0
    assert "G1 Z-1.600000 F30.000000" in files[1].read_text()
    assert window.write_nc_previews(tmp_path,SETUP,PARAMS)!=folder


def test_inconsistent_depth_no_files(window,tmp_path):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    assert window.write_nc_previews(tmp_path,DepthSetup(2,3,0.1),PARAMS) is None
    assert not list(tmp_path.iterdir())


def test_dialog_and_reimport(window):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    dialog=NcDialog(window.cam_job)
    setup,params=dialog.selection()
    assert setup==SETUP
    assert params[1].feed_xy_mm_min is None
    assert params[0].depth_mm==0.1
    dialog.close()
    assert load(window)
    assert window.cam_job is None
    assert not window.save_nc.isEnabled()


def test_reject_modified_nc(window):
    from pcb_studio.domain.tools import CuttingTool,ToolLibrary
    from pcb_studio.infrastructure.cam.tool_binding import ToolSelection,bind_job_tools
    from pcb_studio.infrastructure.cam.motion_preview import plan_motion_preview
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    job=window.cam_job
    start=(-3,-3)
    files=build_stage_nc(job,SETUP,PARAMS,start_xy=start)
    nc=next(v for k,v in files.items() if "_01_" in k)
    tools=tuple(CuttingTool(str(i),"virtual","drill" if s.operation=="drill" else "end_mill",
                            s.diameter_mm,p.depth_mm) for i,(s,p) in enumerate(zip(job.stages,PARAMS)))
    trace=plan_motion_preview(bind_job_tools(job,ToolLibrary(tools),tuple(
          ToolSelection(t.tool_id,p) for t,p in zip(tools,PARAMS))),SETUP,start_xy=start)
    events=[e for e in trace.events if e.stage_index==0 and e.kind!="tool_setup"]
    if events[0].kind=="rapid_xy":
        events=events[1:]
    assert verify_stage_nc(nc,events)["movements"]==len(events)
    for bad in (nc.replace("G90","G91",1),nc.replace("G0 Z3.000000","G0 Z2.000000",1),
                nc.replace("F30.000000","F31.000000",1),nc.replace("G21","M3",1)):
        with pytest.raises(ValueError):
            verify_stage_nc(bad,events)


def test_nc_dialog_budget_and_invalid_depth(window,monkeypatch):
    from pcb_studio.presentation import nc_dialog
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    dialog=NcDialog(window.cam_job)
    assert dialog.export_button.isEnabled()
    assert "Estimated event upper bound" in dialog.budget_label.text()
    dialog.thickness.setValue(2)
    assert not dialog.export_button.isEnabled()
    assert "Invalid settings" in dialog.budget_label.text()
    dialog.thickness.setValue(1.6)
    assert dialog.export_button.isEnabled()
    monkeypatch.setattr(nc_dialog,"MAX_PREVIEW_EVENTS",1)
    dialog.update_budget()
    assert dialog.export_button.isEnabled()
    assert "above in-memory limit" in dialog.budget_label.text()
    monkeypatch.setattr(nc_dialog,"MAX_STREAM_EVENTS",1)
    dialog.update_budget()
    assert not dialog.export_button.isEnabled()
    assert "Exceeds streaming resource limit" in dialog.budget_label.text()
    dialog.close()


@pytest.mark.parametrize("mirror",["none","x","y"])
def test_stream_matches_reference_and_bypasses_memory_budget(window,tmp_path,monkeypatch,mirror):
    from pcb_studio.domain.work_frame import WorkFrame
    from pcb_studio.infrastructure.cam import motion_preview, nc_stage_preview
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    job=window.cam_job
    frame=WorkFrame((3.25,-7.5),mirror)
    start=(-3,-3)
    reference=build_stage_nc(job,SETUP,PARAMS,start_xy=start,frame=frame)
    monkeypatch.setattr(motion_preview,"MAX_PREVIEW_EVENTS",1)
    messages=[]
    folder=nc_stage_preview.export_stage_nc(tmp_path,job,SETUP,PARAMS,start_xy=start,
                                            frame=frame,progress=messages.append)
    for name,text in reference.items():
        if name=="manifest.json":
            actual=json.loads((folder/name).read_text())
            for extra in ("export_mode","estimated_event_upper_bound","stream_event_limit"):
                actual.pop(extra)
            assert actual==json.loads(text)
        else:
            assert (folder/name).read_text()==text
    percentages=[int(m.split("%")[0].split()[-1]) for m in messages if m.startswith("NC progress ")]
    assert percentages==sorted(percentages) and percentages[-1]==100
    assert any(0<p<100 for p in percentages)


def test_stream_corruption_fails_and_removes_temporary_export(window,tmp_path,monkeypatch):
    from pcb_studio.infrastructure.cam import nc_stream
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    original=nc_stream._write_stage
    def corrupt(stream,*args):
        original(stream,*args)
        stream.write("M3\n")
    monkeypatch.setattr(nc_stream,"_write_stage",corrupt)
    with pytest.raises(ValueError,match="final NC envelope"):
        nc_stream.export_stream(tmp_path,window.cam_job,SETUP,PARAMS,start_xy=(-3,-3))
    assert not list(tmp_path.iterdir())


def test_stream_resource_limit_before_writing(window,tmp_path,monkeypatch):
    from pcb_studio.infrastructure.cam import nc_stream
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    monkeypatch.setattr(nc_stream,"MAX_STREAM_EVENTS",1)
    with pytest.raises(ValueError,match="resource limit"):
        nc_stream.export_stream(tmp_path,window.cam_job,SETUP,PARAMS,start_xy=(-3,-3))
    assert not list(tmp_path.iterdir())


def test_stream_collapsed_rounding_near_signed_zero():
    from pcb_studio.infrastructure.cam.nc_stream import _collapsed
    assert _collapsed((-0.0000001,0,0),(0.0000001,0,0))
    assert not _collapsed((0,0,0),(0.000001,0,0))


def test_interpolation_dialog_requires_explicit_opt_in(window):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    dialog=NcDialog(window.cam_job,arcs_available=True)
    assert dialog.interpolation_selection()=={"interpolation":"linear"}
    assert not dialog.arc_tolerance.isEnabled()
    dialog.interpolation.setCurrentIndex(1)
    assert dialog.arc_tolerance.isEnabled()
    assert dialog.interpolation_selection()=={"interpolation":"arcs","arc_tolerance":0.001}
    dialog.arc_tolerance.setValue(0.0005)
    assert dialog.interpolation_selection()["arc_tolerance"]==0.0005
    dialog.close()
    reopened=NcDialog(window.cam_job,arcs_available=True)
    assert reopened.interpolation_selection()=={"interpolation":"linear"}
    reopened.close()
    unavailable=NcDialog(window.cam_job)
    assert not unavailable.interpolation.isEnabled()
    assert unavailable.interpolation_selection()=={"interpolation":"linear"}
    unavailable.close()


def test_desktop_circular_export_preserves_other_operations(window,tmp_path):
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    original=window.cam_job
    linear=window.write_nc_previews(tmp_path,SETUP,PARAMS)
    circular=window.write_nc_previews(tmp_path,SETUP,PARAMS,interpolation="arcs")
    assert circular is not None,window.message.text()
    a=json.loads((linear/"manifest.json").read_text())
    b=json.loads((circular/"manifest.json").read_text())
    assert b["interpolation"]=="experimental_arcs" and not b["controller_validated"]
    assert not b["manufacturing_ready"]
    iso=b["stages"][0]
    assert iso["arc_commands"]>0
    assert (iso["movements"]+iso["source_edges_in_arcs"]-iso["arc_commands"]
            +iso["source_edges_in_merged_lines"]-iso["merged_line_commands"])==a["stages"][0]["movements"]
    assert (circular/iso["file"]).stat().st_size<(linear/a["stages"][0]["file"]).stat().st_size
    for stage in b["stages"][1:]:
        assert (linear/stage["file"]).read_bytes()==(circular/stage["file"]).read_bytes()
    assert window.cam_job is original and window.nc_settings==(SETUP,PARAMS)
    assert "Experimental G1/G2/G3" in window.message.text()


def test_stream_compacts_densified_straight_edge_and_preserves_counts(window,tmp_path):
    from dataclasses import replace
    from math import dist
    from pcb_studio.infrastructure.cam.nc_stream import export_stream
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    job=window.cam_job
    iso=job.isolation.stages[0]
    ri,i=next((ri,i) for ri,r in enumerate(iso.rings)
              for i,(a,b) in enumerate(zip(r.coordinates,r.coordinates[1:]))
              if (a[0]==b[0] or a[1]==b[1]) and dist(a,b)>0.05)
    ring=iso.rings[ri]
    path=ring.coordinates
    a,b=path[i:i+2]
    points=tuple((a[0]+(b[0]-a[0])*k/64,a[1]+(b[1]-a[1])*k/64)
                 for k in range(1,64))
    newpath=path[:i+1]+points+path[i+1:]
    rings=iso.rings[:ri]+(replace(ring,coordinates=newpath),)+iso.rings[ri+1:]
    job=replace(job,isolation=replace(job.isolation,stages=(replace(iso,rings=rings),)))
    linear=export_stream(tmp_path,job,SETUP,PARAMS,start_xy=(-3,-3))
    progress=[]
    compact=export_stream(tmp_path,job,SETUP,PARAMS,start_xy=(-3,-3),
                          arc_project=window.project,progress=progress.append)
    before=json.loads((linear/"manifest.json").read_text())["stages"][0]
    after=json.loads((compact/"manifest.json").read_text())["stages"][0]
    assert after["merged_line_commands"]>0
    assert after["source_edges_in_merged_lines"]>=32
    assert (after["movements"]+after["source_edges_in_arcs"]-after["arc_commands"]
            +after["source_edges_in_merged_lines"]-after["merged_line_commands"])==before["movements"]
    assert after["collapsed_moves"]==before["collapsed_moves"]==0
    assert progress[-1].startswith("NC progress 100%")


def test_compact_cache_warm_feed_change_and_invalid_hit(window,tmp_path,monkeypatch):
    from hashlib import sha256
    from dataclasses import replace
    from pcb_studio.infrastructure.cam import nc_arc_cache as cache
    from pcb_studio.infrastructure.cam.nc_stream import export_stream
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    root=tmp_path/"cache"
    monkeypatch.setenv("PCB_STUDIO_CACHE_DIR",str(root))
    monkeypatch.setenv("PCB_STUDIO_DISABLE_CACHE","0")
    job=window.cam_job
    options=dict(start_xy=(-3,-3),arc_project=window.project)
    profile={}
    a=export_stream(tmp_path,job,SETUP,PARAMS,profile=profile,**options)
    assert profile["stages"][0]["compact_cache_status"]=="saved"
    entry=next(root.glob("*.cache"))
    def fail(*args,**kwargs):
        raise AssertionError("Warm writer must not refit")
    monkeypatch.setattr(cache,"encode_path",fail)
    b=export_stream(tmp_path,job,SETUP,PARAMS,profile=profile,**options)
    assert profile["stages"][0]["compact_cache_status"]=="hit"
    assert profile["stages"][0]["write_clearance_calls"]==0
    assert profile["stages"][0]["readback_clearance_calls"]>0
    assert all((b/p.name).read_bytes()==p.read_bytes() for p in a.glob("*.nc"))
    params=(replace(PARAMS[0],feed_xy_mm_min=123),*PARAMS[1:])
    c=export_stream(tmp_path,job,SETUP,params,profile=profile,**options)
    assert profile["stages"][0]["compact_cache_status"]=="hit"
    assert "F123.000000" in next(c.glob("*_isolation_*.nc")).read_text()
    # Deliberately construct a checksummed but geometrically corrupt hit.
    _,payload=entry.read_bytes().split(b"\n",1)
    record=json.loads(payload)
    item=record["rows"][0][0]
    item[0]="G1 X999.000000 Y999.000000"
    payload=json.dumps(record,separators=(",",":")).encode()
    entry.write_bytes(sha256(entry.stem.encode()+payload).hexdigest().encode()+b"\n"+payload)
    before=set(tmp_path.iterdir())
    with pytest.raises(ValueError):
        export_stream(tmp_path,job,SETUP,PARAMS,profile=profile,**options)
    assert not entry.exists()
    assert set(tmp_path.iterdir())==before



@pytest.mark.parametrize("mirror",["none","x","y"])
def test_vectorized_nc_matches_scalar_reference(window,tmp_path,monkeypatch,mirror):
    from pcb_studio.domain.work_frame import WorkFrame
    from pcb_studio.infrastructure.cam.nc_stream import export_stream
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    monkeypatch.setenv("PCB_STUDIO_DISABLE_CACHE","1")
    options=dict(start_xy=(-3,-3),frame=WorkFrame((0.123456789,-0.3456789),mirror),
                 arc_project=window.project)
    scalar=export_stream(tmp_path,window.cam_job,SETUP,PARAMS,vectorized=False,**options)
    vector=export_stream(tmp_path,window.cam_job,SETUP,PARAMS,vectorized=True,**options)
    assert {p.name:p.read_bytes() for p in scalar.iterdir()}=={
        p.name:p.read_bytes() for p in vector.iterdir()}


def test_hybrid_default_and_proposal_cache_separation(window,tmp_path,monkeypatch):
    from pcb_studio.infrastructure.cam.nc_stream import export_stream
    from pcb_studio.infrastructure.cam import nc_arc_cache as cache
    assert load(window)
    assert window.generate_cam(**SETTINGS)
    monkeypatch.setenv("PCB_STUDIO_CACHE_DIR",str(tmp_path/"cache"))
    monkeypatch.setenv("PCB_STUDIO_DISABLE_CACHE","0")
    original=cache.encode_path
    calls=[]
    def tracked(*a,**kw):
        calls.append(kw["vectorized"])
        yield from original(*a,**kw)
    monkeypatch.setattr(cache,"encode_path",tracked)
    profile={}
    options=dict(start_xy=(-3,-3),arc_project=window.project,profile=profile)
    a=export_stream(tmp_path,window.cam_job,SETUP,PARAMS,**options)
    assert calls and not any(calls)
    assert profile["vectorized"] and not profile["proposal_vectorized"]
    calls.clear()
    b=export_stream(tmp_path,window.cam_job,SETUP,PARAMS,vectorized=False,**options)
    assert not calls
    assert profile["stages"][0]["compact_cache_status"]=="hit"
    c=export_stream(tmp_path,window.cam_job,SETUP,PARAMS,proposal_vectorized=True,**options)
    assert calls and all(calls)
    assert profile["stages"][0]["compact_cache_status"]=="saved"
    for p in a.glob("*.nc"):
        assert p.read_bytes()==(b/p.name).read_bytes()==(c/p.name).read_bytes()
