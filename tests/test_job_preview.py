"""Cross-engine integration checks; no executable machine operations."""
from dataclasses import replace
from pathlib import Path

import pytest
pytest.importorskip("shapely")
pytest.importorskip("numpy")
from pcb_studio.domain.pcb import (
    PCBProject, CopperLayer, CopperPolygon, BoardOutline, DrillLayer, Drill, Slot,
)
from pcb_studio.infrastructure.cam.job_preview import plan_job_preview
from pcb_studio.infrastructure.cam.multi_tool_preview import ToolSpec
from pcb_studio.infrastructure.cam.cutout_preview import Tab


def rect(x,y,w,h):
    return ((x,y),(x+w,y),(x+w,y+h),(x,y+h),(x,y))


OUTLINE = BoardOutline("edges", rect(0,0,30,20), (rect(12,8,6,4),))
STOCK = BoardOutline("stock",rect(-5,-5,40,30))
COPPER = CopperLayer("top.gbr","top",(CopperPolygon(rect(4,4,4,4)),))
DRILLS = DrillLayer("drills",(Drill((5,5),0.8,True),Drill((10,5),1.2,False)),
                    (Slot((20,5),(24,5),0.8,False),))
PROJECT = PCBProject("fixture",(COPPER,),(DRILLS,),OUTLINE)
TABS = tuple(Tab(p,2) for p in ((15,0),(30,10),(15,20),(0,10)))


def plan(project=PROJECT, **kwargs):
    settings = dict(isolation_tools=(ToolSpec(0.4),),target_width_mm=0.4,
                    cutout_diameter_mm=1,tabs=TABS)
    settings.update(kwargs)
    return plan_job_preview(project,STOCK,**settings)


def test_integrated_stage_sequence_and_traceability():
    result = plan()
    assert [(s.operation,s.diameter_mm,s.feature_count) for s in result.stages] == [
        ("isolation",0.4,1),("drill",0.8,1),("drill",1.2,1),
        ("mill_slot",0.8,1),("cutout_internal",1,1),("cutout_external",1,4)]
    for s in result.stages:
        if s.operation == "isolation":
            assert s.cutting_xy_mm == result.isolation.stages[s.source_index].selected_length_mm
        elif s.operation in ("drill","mill_slot"):
            assert s.diameter_mm == result.drilling.stages[s.source_index].diameter_mm
    assert result.cutting_xy_mm == pytest.approx(
        result.isolation.stages[0].selected_length_mm + 4 + 15.984 + 91.154079856)
    assert not result.manufacturing_ready
    assert "internal_slug_retention_unverified" in {d.code for d in result.diagnostics}


def test_isolation_tool_order_and_redundant_stage_omission():
    result = plan(isolation_tools=(ToolSpec(0.4),ToolSpec(0.4)))
    assert len(result.isolation.stages)==2
    assert [s.source_index for s in result.stages if s.operation=="isolation"] == [0]


def test_duplicate_features_remain_visible():
    duplicate=DrillLayer("duplicate",(DRILLS.drills[0],))
    result=plan(replace(PROJECT,drills=(DRILLS,duplicate)))
    assert len(result.drilling.duplicate_features)==1
    assert "duplicate_drill_features" in {d.code for d in result.diagnostics}
    assert not result.manufacturing_ready


def test_uncovered_critical_gap_remains_visible():
    copper=CopperLayer("top","top",(CopperPolygon(rect(3,3,4,4)),
                                    CopperPolygon(rect(7.2,3,3.8,4))))
    result=plan(replace(PROJECT,copper=(copper,)),critical_points=((7.1,5),))
    assert result.isolation.uncovered_probe_indices==(0,)
    assert {"residual_isolation","uncovered_critical_points"} <= {d.code for d in result.diagnostics}


def test_rejected_isolation_and_empty_stage_diagnostic():
    copper=CopperLayer("top","top",(CopperPolygon(rect(0.1,3,4,4)),))
    result=plan(replace(PROJECT,copper=(copper,)))
    assert {"isolation_tool_rejected","no_isolation_paths","residual_isolation"} <= {
        d.code for d in result.diagnostics}
    assert not any(s.operation=="isolation" for s in result.stages)


def test_no_drills_or_tabs_are_explicit():
    result=plan(replace(PROJECT,drills=()),tabs=())
    assert {"no_drill_features","no_external_tabs"} <= {d.code for d in result.diagnostics}
    assert result.stages[-1].operation=="cutout_external"


def test_bottom_side_preserves_canonical_frame():
    result=plan(replace(PROJECT,copper=(replace(COPPER,side="bottom"),)))
    original=plan()
    assert result.copper_side=="bottom"
    assert result.isolation==original.isolation
    assert result.drilling==original.drilling


@pytest.mark.parametrize("project", [
    replace(PROJECT,outline=None),
    replace(PROJECT,copper=()),
    replace(PROJECT,copper=(COPPER,replace(COPPER,side="bottom"))),
    replace(PROJECT,drills=(DrillLayer("invalid",(Drill((0.1,5),1),)),)),
    replace(PROJECT,outline=BoardOutline("bad",rect(0,0,30,20),(rect(12,8,0.8,4),))),
])
def test_invalid_job_never_returns_partial_plan(project):
    with pytest.raises(ValueError):
        plan(project)


def test_stock_required_and_residual_threshold_validation():
    with pytest.raises(ValueError,match="stock"):
        plan_job_preview(PROJECT,None,isolation_tools=(ToolSpec(0.4),),
                         target_width_mm=0.4,cutout_diameter_mm=1)
    with pytest.raises(ValueError,match="threshold"):
        plan(residual_report_threshold_mm2=-1)


def test_actual_import_to_integrated_preview():
    pytest.importorskip("gerbonara")
    from pcb_studio.application.import_project import import_project
    from pcb_studio.infrastructure.cam.gerbonara_adapter import GerbonaraImporter
    folder=Path(__file__).resolve().parents[1]/"examples"/"synthetic_board"
    project=import_project(GerbonaraImporter(),"synthetic-board",
                           copper_files=((folder/"bottom.gbr","bottom"),),
                           drill_files=(folder/"drills.drl",),
                           outline_file=folder/"outline.gbr")
    result=plan(project)
    assert [s.operation for s in result.stages]==["isolation","drill","cutout_external"]
    assert result.stages[1].feature_count==2
    assert result.stages[-1].feature_count==4
    assert result.copper_side=="bottom"
    assert not result.manufacturing_ready
    print(f"integrated synthetic board: stages={len(result.stages)}; "
          f"cutting_xy={result.cutting_xy_mm:.9f} mm; "
          f"residual={result.isolation.residual_mm2:.9f} mm2; "
          f"diagnostics={[d.code for d in result.diagnostics]}")


def test_partial_isolation_retains_stage_and_blocks_nc():
    from pcb_studio.infrastructure.cam.nc_stage_preview import build_stage_nc
    copper=CopperLayer("top","top",(CopperPolygon(rect(0.2,3,4,4)),))
    result=plan(replace(PROJECT,copper=(copper,)),
                isolation_tools=(ToolSpec(0.15,5,0.1),),target_width_mm=0.15)
    assert any(s.operation=="isolation" for s in result.stages)
    codes={d.code for d in result.diagnostics}
    assert "isolation_pass_rejected" in codes and "no_isolation_paths" not in codes
    with pytest.raises(ValueError,match="rejected isolation"):
        build_stage_nc(result,None,(),start_xy=(0,0))


def test_fixed_open_paths_export_offline_nc():
    from pcb_studio.infrastructure.cam.nc_stage_preview import build_stage_nc
    from pcb_studio.domain.depth import DepthSetup
    from pcb_studio.domain.tools import ProcessSettings
    copper=CopperLayer("top","top",(CopperPolygon(rect(0.50,3,4,4)),))
    result=plan(replace(PROJECT,copper=(copper,),drills=()),
                isolation_tools=(ToolSpec(0.15,5,0.1,"fixed"),),target_width_mm=0.15)
    codes={d.code for d in result.diagnostics}
    assert "isolation_boundary_clipped" in codes
    assert "isolation_pass_rejected" not in codes
    paths=[r.coordinates for r in result.isolation.stages[0].rings]
    assert any(path[0]!=path[-1] for path in paths)
    settings=tuple(ProcessSettings(0.1,0.1,30,10000,100) if s.operation=="isolation"
                   else ProcessSettings(1.6,0.8,30,10000,80) for s in result.stages)
    files=build_stage_nc(result,DepthSetup(1.6,3,0.1),settings,start_xy=(-3,-3))
    nc=next(v for k,v in files.items() if "_isolation_" in k)
    assert nc.count("G1 Z-0.100000")==len(paths)
    assert nc.count("G0 Z3.000000")==len(paths)+1


@pytest.mark.parametrize("parallel",[False,True])
@pytest.mark.parametrize("mirror",["x","y"])
def test_double_side_job_sequence_and_coordinates(mirror,monkeypatch,parallel):
    from pcb_studio.domain.work_frame import RegistrationSettings
    from pcb_studio.infrastructure.cam.double_side_job import plan_double_side_job
    from pcb_studio.infrastructure.cam import job_preview
    counts={"drill":0,"cutout":0}
    for key,name in (("drill","plan_drilling_preview"),("cutout","plan_cutout_preview")):
        original=getattr(job_preview,name)
        def tracked(*args,_original=original,_key=key,**kwargs):
            counts[_key]+=1
            return _original(*args,**kwargs)
        monkeypatch.setattr(job_preview,name,tracked)
    bottom=CopperLayer("bottom.gbr","bottom",(CopperPolygon(rect(20,4,4,4)),))
    project=replace(PROJECT,copper=(bottom,COPPER))
    settings=RegistrationSettings((10.,11.,12.,13.),mirror,3.,1.)
    result=plan_double_side_job(project,settings,top_tools=(ToolSpec(0.4),),
        bottom_tools=(ToolSpec(0.3),),top_target_mm=0.4,bottom_target_mm=0.3,
        cutout_diameter_mm=1,tabs=TABS,parallel=parallel)
    assert counts=={"drill":1,"cutout":1}
    assert [p.name for p in result.phases]==["registration","top_isolation","manual_flip",
                                           "bottom_isolation","drilling","cutout"]
    registration,top,flip,bottom,drilling,cutout=result.phases
    assert not registration.stages and not flip.stages
    assert [s.operation for s in top.stages]==["isolation"]
    assert [s.operation for s in bottom.stages]==["isolation"]
    assert [s.operation for s in drilling.stages]==["drill","drill","mill_slot"]
    assert [s.operation for s in cutout.stages]==["cutout_internal","cutout_external"]
    assert top.stages[0].diameter_mm==0.4 and bottom.stages[0].diameter_mm==0.3
    assert result.isolation_complete and not result.manufacturing_ready
    assert top.frame==result.registration.top and bottom.frame==result.registration.bottom
    assert drilling.frame==cutout.frame==bottom.frame
    assert result.registration_centers_work==tuple(bottom.frame.to_work(p) for p in result.registration.pin_centers_source)
    for phase,iso in ((top,result.top_isolation),(bottom,result.bottom_job.isolation)):
        stage=phase.stages[0]
        expected=tuple(tuple(phase.frame.to_work(xy) for xy in r.coordinates)
                       for r in iso.stages[stage.source_index].rings)
        assert result.paths_work(phase,stage)==expected
    assert result.paths_work(drilling,drilling.stages[0])==((bottom.frame.to_work((5,5)),),)
    assert result.paths_work(cutout,cutout.stages[-1])==tuple(
        tuple(bottom.frame.to_work(xy) for xy in path) for path in result.bottom_job.cutout.exterior_paths)
    with pytest.raises(ValueError,match="belong"):
        result.paths_work(top,drilling.stages[0])
    assert project.copper[0].side=="bottom" and project.drills==PROJECT.drills


def test_double_side_rejects_pin_cutout_conflict_and_missing_side():
    from pcb_studio.domain.work_frame import RegistrationSettings
    from pcb_studio.infrastructure.cam.double_side_job import plan_double_side_job
    settings=RegistrationSettings((5.,5.,5.,5.),"x",3.,1.)
    args=dict(top_tools=(ToolSpec(0.4),),bottom_tools=(ToolSpec(0.4),),
              top_target_mm=0.4,bottom_target_mm=0.4,cutout_diameter_mm=1)
    with pytest.raises(ValueError,match="both copper"):
        plan_double_side_job(PROJECT,settings,**args)
    project=replace(PROJECT,copper=(COPPER,replace(COPPER,side="bottom")))
    with pytest.raises(ValueError,match="pin clearance"):
        plan_double_side_job(project,settings,**args)


def test_double_side_rejected_top_isolation_visible():
    from pcb_studio.domain.work_frame import RegistrationSettings
    from pcb_studio.infrastructure.cam.double_side_job import plan_double_side_job
    top=CopperLayer("top","top",(CopperPolygon(rect(0.1,3,4,4)),))
    project=replace(PROJECT,copper=(top,replace(COPPER,side="bottom")))
    result=plan_double_side_job(project,RegistrationSettings((10.,)*4,"x",3.,1.),
        top_tools=(ToolSpec(0.4),),bottom_tools=(ToolSpec(0.4),),
        top_target_mm=0.4,bottom_target_mm=0.4,cutout_diameter_mm=1,tabs=TABS)
    assert not result.isolation_complete and not result.manufacturing_ready
    assert ("top","no_isolation_paths") in {(side,d.code) for side,d in result.diagnostics}


@pytest.mark.parametrize("mirror",["x","y"])
def test_double_side_nc_export_and_atomic_failure(tmp_path,monkeypatch,mirror):
    import json
    from hashlib import sha256
    from pcb_studio.domain.depth import DepthSetup
    from pcb_studio.domain.tools import ProcessSettings
    from pcb_studio.domain.work_frame import RegistrationSettings
    from pcb_studio.infrastructure.cam.double_side_job import plan_double_side_job
    from pcb_studio.infrastructure.cam.double_side_nc import export_double_side_nc,face_jobs
    from pcb_studio.infrastructure.cam import nc_stream
    project=replace(PROJECT,copper=(COPPER,replace(COPPER,side="bottom")))
    job=plan_double_side_job(project,RegistrationSettings((10.,)*4,mirror,3.,1.),
        top_tools=(ToolSpec(.4),),bottom_tools=(ToolSpec(.3),),
        top_target_mm=.4,bottom_target_mm=.3,cutout_diameter_mm=1,tabs=TABS)
    top,bottom=face_jobs(job)
    assert [s.operation for s in top.stages]==["isolation"]
    assert bottom is job.bottom_job
    setup=DepthSetup(1.6,3.,.1)
    top_params=(ProcessSettings(.1,.1,30,10000,100),)
    bottom_params=tuple(ProcessSettings(.12,.12,40,12000,80) if s.operation=="isolation"
                        else ProcessSettings(1.6,.8,40,12000,None if s.operation=="drill" else 80)
                        for s in bottom.stages)
    # Inject a transient denial at every publication/move, including both faces.
    actual_rename=nc_stream.os.rename
    retried=set()
    def transient_rename(src,dst):
        if dst not in retried:
            retried.add(dst)
            error=PermissionError("simulated Windows directory lock")
            error.winerror=5
            raise error
        actual_rename(src,dst)
    with monkeypatch.context() as patch:
        patch.setattr(nc_stream.os,"rename",transient_rename)
        patch.setattr(nc_stream,"sleep",lambda delay:None)
        messages=[]
        folder=export_double_side_nc(tmp_path,job,setup,top_params,setup,bottom_params,progress=messages.append)
    assert len(retried)==5
    assert set(tmp_path.iterdir())=={folder}
    manifest=json.loads((folder/"manifest.json").read_text())
    assert manifest["manufacturing_ready"] is False and manifest["spindle_commands"] is False
    assert [p["name"] for p in manifest["phases"]]==[p.name for p in job.phases]
    assert [s["operation"] for s in manifest["stages"]]==[
        "isolation","isolation","drill","drill","mill_slot","cutout_internal","cutout_external"]
    assert [p["work_frame"]["mirror"] for p in manifest["phases"]]==["none","none",mirror,mirror,mirror,mirror]
    assert not manifest["phases"][0]["files"] and not manifest["phases"][2]["files"]
    assert (folder/"01-registration.txt").is_file() and (folder/"03-manual-flip.txt").is_file()
    assert len(list(folder.rglob("*.nc")))==len(manifest["stages"])
    for row in manifest["stages"]:
        p=folder/row["file"]
        assert sha256(p.read_bytes()).hexdigest()==row["sha256"]
        lines=p.read_text().splitlines()
        assert lines[1:4]==["G21","G90","G94"]
        assert not any(line.startswith(("M","S","T")) for line in lines)
        assert lines[-2]=="G0 Z3.000000"
    drill_row=next(s for s in manifest["stages"] if s["operation"]=="drill")
    x,y=job.registration.bottom.to_work((5,5))
    assert f"G0 X{x:.6f} Y{y:.6f}" in (folder/drill_row["file"]).read_text()
    percents=[int(m.partition("%")[0].split()[-1]) for m in messages if m.startswith("NC progress ")]
    assert percents==sorted(percents) and percents[-1]==100 and percents.count(100)==1
    from pcb_studio.infrastructure.cam import double_side_simulation as sim
    loaded=sim.load_double_simulation(folder,job)
    assert loaded.phases==tuple(p.name for p in job.phases)
    assert [s.count for s in loaded.stages]==[r["movements"] for r in manifest["stages"]]
    assert all(s.moves and s.moves[-1].end[2]==setup.safe_z_mm for s in loaded.stages)
    assert loaded.nominal_seconds(1000,300)>0
    from test_machine_profile import snapshot
    from pcb_studio.domain.machine_profile import parse_grbl_settings
    from pcb_studio.domain.motion_timing import estimate_simulation_timing
    timing=estimate_simulation_timing(loaded,parse_grbl_settings(snapshot()))
    assert timing.segments==sum(s.count for s in loaded.stages)
    assert timing.stop_to_stop_seconds>=timing.cruise_seconds>0
    assert all(m.feed_mm_min is not None for s in loaded.stages for m in s.moves
               if m.kind in ("plunge","cut_xy"))
    assert loaded.nominal_seconds(500,150)>loaded.nominal_seconds(1000,300)
    with pytest.raises(ValueError,match="rapid rates"):
        loaded.nominal_seconds(0,300)
    monkeypatch.setattr(sim,"MAX_ANIMATION_MOVES",0)
    limited=sim.load_double_simulation(folder,job)
    assert all(s.moves is None for s in limited.stages)
    assert limited.nominal_seconds(1000,300)==loaded.nominal_seconds(1000,300)
    target=folder/manifest["stages"][0]["file"]
    original=target.read_bytes()
    altered=original.replace(b"F30.000000",b"F31.000000",1)
    assert altered!=original
    target.write_bytes(altered)
    with pytest.raises(ValueError,match="checksum"):
        sim.load_double_simulation(folder,job)
    manifest["stages"][0]["sha256"]=sha256(altered).hexdigest()
    (folder/"manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError,match="feed mismatch"):
        sim.load_double_simulation(folder,job)
    target.write_bytes(original)
    manifest["stages"][0]["sha256"]=sha256(original).hexdigest()
    (folder/"manifest.json").write_text(json.dumps(manifest))
    before=set(tmp_path.iterdir())
    with pytest.raises(ValueError,match="thickness"):
        export_double_side_nc(tmp_path,job,setup,top_params,DepthSetup(2,3,.1),bottom_params)
    # A persistent denial on a face move or final publish must not leak
    # any partially published bundle or modify an earlier successful export.
    for blocked in ("04-bottom","final"):
        failures=[]
        def denied_rename(src,dst):
            if (blocked=="04-bottom" and dst.name==blocked or
                    blocked=="final" and dst.name.startswith("pcb-double-nc-preview-")):
                failures.append(dst)
                error=PermissionError("simulated persistent directory lock")
                error.winerror=5
                raise error
            actual_rename(src,dst)
        with monkeypatch.context() as patch:
            patch.setattr(nc_stream.os,"rename",denied_rename)
            patch.setattr(nc_stream,"sleep",lambda delay:None)
            with pytest.raises(PermissionError,match="persistent directory lock"):
                export_double_side_nc(tmp_path,job,setup,top_params,setup,bottom_params)
        assert len(failures)==6 and set(tmp_path.iterdir())==before
    actual=nc_stream.export_stream
    def fail_bottom(directory,face,*args,**kwargs):
        if face.copper_side=="bottom":
            raise ValueError("simulated bottom readback failure")
        return actual(directory,face,*args,**kwargs)
    monkeypatch.setattr(nc_stream,"export_stream",fail_bottom)
    with pytest.raises(ValueError,match="bottom readback failure"):
        export_double_side_nc(tmp_path,job,setup,top_params,setup,bottom_params)
    assert set(tmp_path.iterdir())==before


@pytest.mark.parametrize("mode",["fixed","adaptive"])
def test_small_exterior_copper_overlap_retains_safe_paths_and_diagnostic(mode):
    from math import cos,pi
    from shapely.geometry import LineString
    from pcb_studio.infrastructure.cam.geometry_comparison import geometry_from_copper,geometry_from_outline
    copper=CopperLayer("top","top",(CopperPolygon(rect(-.11,3,4,4)),))
    project=replace(PROJECT,copper=(copper,))
    result=plan(project,isolation_tools=(ToolSpec(.15,2,.2,mode),),target_width_mm=.3)
    assert any(s.operation=="isolation" for s in result.stages)
    diagnostics={d.code:d.detail for d in result.diagnostics}
    assert "copper_edge_overlap" in diagnostics
    assert "0.44 mm2" in diagnostics["copper_edge_overlap"]
    assert not result.manufacturing_ready
    original=geometry_from_copper(copper)
    board=geometry_from_outline(project.outline)
    assert not board.covers(original)
    for stage in result.isolation.stages:
        for ring in stage.rings:
            swept=LineString(ring.coordinates).buffer(.075/cos(pi/256),quad_segs=64)
            assert board.covers(swept) and original.disjoint(swept)


@pytest.mark.parametrize("polygons",[
    (CopperPolygon(rect(-.30,3,4,4)),),
    (CopperPolygon(rect(4,4,4,4)),CopperPolygon(rect(-.20,2,.1,.1))),
    (CopperPolygon(rect(10,9,2.1,1)),),
])
def test_exterior_overlap_does_not_allow_large_detached_or_internal_copper(polygons):
    project=replace(PROJECT,copper=(CopperLayer("top","top",polygons),))
    with pytest.raises(ValueError,match="Copper outside board material"):
        plan(project,isolation_tools=(ToolSpec(.15,1,.2,"fixed"),))


def test_legacy_still_rejects_small_exterior_overlap():
    project=replace(PROJECT,copper=(CopperLayer("top","top",
        (CopperPolygon(rect(-.11,3,4,4)),)),))
    with pytest.raises(ValueError,match="Copper outside board material"):
        plan(project)


@pytest.mark.parametrize("mirror",["x","y"])
@pytest.mark.parametrize("mode",["legacy","fixed","adaptive"])
def test_parallel_faces_equal_sequential_job(mirror,mode):
    from threading import get_ident
    from pcb_studio.domain.work_frame import RegistrationSettings
    from pcb_studio.infrastructure.cam.double_side_job import plan_double_side_job
    top=CopperLayer("top","top",(CopperPolygon(rect(4,4,4,4)),CopperPolygon(rect(9,3,2,2))))
    bottom=CopperLayer("bottom","bottom",(CopperPolygon(rect(20,4,4,4)),))
    project=replace(PROJECT,copper=(top,bottom))
    fixture=RegistrationSettings((10.,11.,12.,13.),mirror,3.,1.)
    settings=dict(top_tools=(ToolSpec(.15,3,.2,mode),),
                  bottom_tools=(ToolSpec(.3,2,.2,mode),),
                  top_target_mm=.3,bottom_target_mm=.4,cutout_diameter_mm=1,tabs=TABS)
    serial=plan_double_side_job(project,fixture,**settings)
    caller=get_ident()
    messages=[]
    def report(message):
        assert get_ident()==caller
        messages.append(message)
    parallel=plan_double_side_job(project,fixture,parallel=True,progress=report,**settings)
    assert serial==parallel
    for a,b in zip(serial.phases,parallel.phases):
        for x,y in zip(a.stages,b.stages):
            assert serial.paths_work(a,x)==parallel.paths_work(b,y)
    assert messages.index("Planning top isolation")<messages.index(
        "Planning bottom isolation and shared drilling/cutout")
    assert sum(m.startswith("Isolation and residual coverage: ") for m in messages)==2
    assert not parallel.manufacturing_ready


def test_parallel_faces_actually_overlap_and_do_not_share_geos(monkeypatch):
    from threading import Barrier,get_ident
    from pcb_studio.domain.work_frame import RegistrationSettings
    from pcb_studio.infrastructure.cam import double_side_job as module,job_preview
    fixture=RegistrationSettings((10.,)*4,"x",3.,1.)
    project=replace(PROJECT,copper=(COPPER,replace(COPPER,side="bottom")))
    args=dict(top_tools=(ToolSpec(.4),),bottom_tools=(ToolSpec(.4),),
              top_target_mm=.4,bottom_target_mm=.4,cutout_diameter_mm=1,tabs=TABS)
    barrier=Barrier(2,timeout=15)
    observed={}
    original=job_preview.plan_isolation_stages
    def tracked(face):
        def run(copper,board,*a,**kw):
            observed[face]=(get_ident(),copper,board)
            barrier.wait()
            return original(copper,board,*a,**kw)
        return run
    monkeypatch.setattr(module,"plan_isolation_stages",tracked("top"))
    monkeypatch.setattr(job_preview,"plan_isolation_stages",tracked("bottom"))
    result=module.plan_double_side_job(project,fixture,parallel=True,**args)
    a,b=observed["top"],observed["bottom"]
    assert a[0]!=b[0] and a[1] is not b[1] and a[2] is not b[2]
    assert result.isolation_complete


@pytest.mark.parametrize("parallel",[False,True])
def test_double_face_failure_never_returns_partial_job(parallel):
    from pcb_studio.domain.work_frame import RegistrationSettings
    from pcb_studio.infrastructure.cam.double_side_job import plan_double_side_job
    project=replace(PROJECT,copper=(COPPER,replace(COPPER,side="bottom")),
                    drills=(DrillLayer("bad",(Drill((.1,5),1.),)),))
    with pytest.raises(ValueError):
        plan_double_side_job(project,RegistrationSettings((10.,)*4,"x",3.,1.),
            top_tools=(ToolSpec(.4),),bottom_tools=(ToolSpec(.4),),
            top_target_mm=.4,bottom_target_mm=.4,cutout_diameter_mm=1,
            tabs=TABS,parallel=parallel)


@pytest.mark.parametrize("workers",[2,4])
def test_opt_in_parallel_complete_geometry_job_exact(workers):
    from pcb_studio.infrastructure.cam.geometry_job import plan_geometry_job
    copper=CopperLayer("top","top",(CopperPolygon(rect(.5,3,3.5,4)),
                                    CopperPolygon(rect(20,4,4,4))))
    project=replace(PROJECT,copper=(copper,))
    settings=dict(side="top",diameter=.15,target=.15,passes=5,overlap=.1,
                  cutter=1.,stock_margin=5.,tab_anchors=tuple(t.anchor for t in TABS),
                  isolation_mode="fixed")
    baseline=plan_geometry_job(project,**settings)
    candidate=plan_geometry_job(project,**settings,residual_workers=workers)
    assert baseline==candidate
    data,job=candidate
    assert job.isolation.stages[0].rejection is None
    assert any(r.clipped_contours for r in job.isolation.stages[0].pass_reports)
    assert {"isolation","drill","mill_slot","cutout_internal","cutout_external"}=={
        s.operation for s in job.stages}
    assert "residual_workers" not in data["settings"]
    assert not data["manufacturing_ready"]


def test_offline_cam_parallel_benchmark_reports_exact_job_and_exchange():
    from runpy import run_path
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_cam_parallel.py"
    bench=run_path(str(script))["benchmark"]
    settings=dict(side="top",diameter=.15,target=.15,passes=2,overlap=.2,
                  cutter=1.,stock_margin=5.,tab_anchors=tuple(t.anchor for t in TABS),
                  isolation_mode="fixed")
    report=bench(PROJECT,settings,workers=(2,),trials=1)
    assert report["exact_job_equal"] and report["exact_cam_exchange_equal"]
    assert report["scope"]=="uncached_offline_geometry_job"
    assert len(report["methods"]["2"]["samples_seconds"])==1
    assert not report["manufacturing_ready"]
    assert "residual_workers" not in report["settings"]
    with pytest.raises(ValueError,match="Fixed isolation mode"):
        bench(PROJECT,dict(settings,isolation_mode="legacy"),workers=(2,),trials=1)


def test_offline_cam_parallel_saved_recipe_regression():
    from runpy import run_path
    from types import SimpleNamespace
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_cam_parallel.py"
    load=run_path(str(script))["saved_research_settings"]
    saved=dict(side="top",diameter=.4,target=.3,passes=1,overlap=.1,
               cutter=1.,stock_margin=5.,tab_anchors=[[2.,3.]],tab_width=1.5)
    args=SimpleNamespace(side="bottom",diameter=.15,target=.15,passes=5,overlap=.2)
    actual=load({"cam":saved},args)
    assert actual==dict(side="bottom",diameter=.15,target=.15,passes=5,overlap=.2,
                        cutter=1.,stock_margin=5.,tab_anchors=((2.,3.),),tab_width=1.5,
                        isolation_mode="fixed")
    assert saved["tab_anchors"]==[[2.,3.]] and saved["passes"]==1
    args.side=None
    assert load({"cam":saved},args)["side"]=="top"
    with pytest.raises(ValueError,match="Unexpected saved CAM runtime setting"):
        load({"cam":dict(saved,residual_workers=4)},args)


@pytest.mark.parametrize("winerror",[5,32,33])
def test_verified_nc_rename_retries_windows_lock(tmp_path,monkeypatch,winerror):
    from pcb_studio.infrastructure.cam import nc_stream
    source=tmp_path/"private"
    source.mkdir()
    (source/"manifest.json").write_text("verified")
    dest=tmp_path/"published"
    actual=nc_stream.os.rename
    calls=[]
    delays=[]
    def rename(src,dst):
        calls.append((src,dst))
        if len(calls)<=2:
            error=PermissionError("simulated Windows lock")
            error.winerror=winerror
            raise error
        actual(src,dst)
    monkeypatch.setattr(nc_stream.os,"rename",rename)
    monkeypatch.setattr(nc_stream,"sleep",delays.append)
    nc_stream.rename_verified_directory(source,dest)
    assert calls==[(source,dest)]*3
    assert delays==[.05,.1]
    assert not source.exists() and (dest/"manifest.json").read_text()=="verified"


@pytest.mark.parametrize("winerror,attempts",[ (5,6),(2,1),(None,1)])
def test_verified_nc_rename_propagates_failure(tmp_path,monkeypatch,winerror,attempts):
    from pcb_studio.infrastructure.cam import nc_stream
    source=tmp_path/"private"
    source.mkdir()
    dest=tmp_path/"published"
    calls=[]
    delays=[]
    error=PermissionError("simulated permanent error")
    if winerror is not None:
        error.winerror=winerror
    def rename(src,dst):
        calls.append((src,dst))
        raise error
    monkeypatch.setattr(nc_stream.os,"rename",rename)
    monkeypatch.setattr(nc_stream,"sleep",delays.append)
    with pytest.raises(PermissionError) as caught:
        nc_stream.rename_verified_directory(source,dest)
    assert caught.value is error
    assert len(calls)==attempts and len(delays)==attempts-1
    assert source.is_dir() and not dest.exists()


def test_verified_nc_rename_never_replaces_destination(tmp_path,monkeypatch):
    from pcb_studio.infrastructure.cam import nc_stream
    source=tmp_path/"private"
    source.mkdir()
    dest=tmp_path/"published"
    delays=[]
    calls=[]
    def rename(src,dst):
        calls.append((src,dst))
        error=PermissionError("simulated Windows lock")
        error.winerror=5
        raise error
    def appear(delay):
        delays.append(delay)
        dest.mkdir()
        (dest/"existing.txt").write_text("keep")
    monkeypatch.setattr(nc_stream.os,"rename",rename)
    monkeypatch.setattr(nc_stream,"sleep",appear)
    with pytest.raises(FileExistsError):
        nc_stream.rename_verified_directory(source,dest)
    assert len(calls)==1 and delays==[.05]
    assert source.is_dir() and (dest/"existing.txt").read_text()=="keep"
