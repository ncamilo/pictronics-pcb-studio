"""Exercise the private-project benchmark on a generated 12-board panel."""
import json
from pathlib import Path
from zipfile import ZipFile
import sys
import pytest
pytest.importorskip("gerbonara")
pytest.importorskip("shapely")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"research"))
import benchmark_project as bp
from pcb_studio.infrastructure.cam.project_file import capture_sources


def rect(x,y):
    return "\n".join(f"X{a}Y{b}D{op:02d}*" for a,b,op in (
        (x,y,2),(x+10000000,y,1),(x+10000000,y+6000000,1),
        (x,y+6000000,1),(x,y,1)))


def test_benchmark_panel_archive(tmp_path):
    header="%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0.05*%\nD10*\n"
    points=[(col*14000000,row*10000000) for row in range(2) for col in range(6)]
    outline=tmp_path/"outline.gbr"
    copper=tmp_path/"bottom.gbr"
    outline.write_text(header+"\n".join(rect(x,y) for x,y in points)+"\nM02*\n")
    copper.write_text(header+"\n".join(f"X{x+225000}Y{y+3000000}D03*" for x,y in points)+"\nM02*\n")
    record=dict(format="pictronics-pcb-studio",schema_version=1,manufacturing_ready=False,
                name="synthetic panel",sources=capture_sources(bottom=str(copper),outline=str(outline)),
                cam=dict(side="bottom",diameter=0.15,target=0.15,passes=5,overlap=0.1,
                         cutter=1,stock_margin=3,tab_anchors=[],tab_width=2))
    path=tmp_path/"panel.zip"
    with ZipFile(path,"w") as archive:
        archive.writestr("panel.pcbstudio.json",json.dumps(record))
    result=bp.benchmark(bp.read_project(path))
    assert result["equal_geometry"] and result["cam_cache_hit"]
    assert result["single_pass"]["warm"]["isolation_paths"]==12
    assert result["single_pass"]["warm"]["cache_status"]=="CAM cache hit"
    assert result["saved_settings"]["first_pass_preserved"]
    assert result["saved_settings"]["isolation_paths"]==12
    assert "isolation_pass_rejected" in result["saved_settings"]["diagnostics"]
    assert result["saved_settings"]["cache_status"].startswith("CAM cache skipped")
    assert result["cache_entries"]==2
    print(json.dumps(result,indent=2))
    fixed=bp.benchmark(bp.read_project(path),mode="fixed",nc=True,arc_study=True,nc_arcs=True,nc_arc_repeat=True,nc_scalar_compare=True,nc_vector_proposal_compare=True)
    assert fixed["equal_geometry"] and fixed["cam_cache_hit"]
    multi=fixed["saved_settings"]
    assert multi["first_pass_preserved"] and multi["isolation_paths"]>12
    assert multi["pass_reports"][-1]["selected_paths"]>0
    assert "isolation_boundary_clipped" in multi["diagnostics"]
    assert not multi["rejected_passes"]
    assert multi["cache_status"]=="CAM cache saved"
    assert fixed["saved_settings_warm"]["cache_status"]=="CAM cache hit"
    assert multi["nc_default_budget_ok"]
    assert multi["nc_default_event_upper_bound"]==sum(multi["nc_stage_event_upper_bounds"])
    assert multi["isolation_path_details"][-1]["open_paths"]>0
    study=fixed["arc_study"]
    assert study["source_edges"]>=study["proposed_commands"]>0
    assert study["max_error_mm"]<=study["tolerance_mm"]
    assert study["paths"]==multi["isolation_paths"]
    assert study["arcs"]>0 and not study["nc_exported"]
    validated=fixed["arc_validation"]
    assert validated["candidates"]==study["arcs"]
    assert validated["accepted_arcs"]>0
    assert validated["accepted_arcs"]+validated["fallback_arcs"]==validated["candidates"]
    assert study["proposed_commands"]<=validated["proposed_commands"]<=study["source_edges"]
    assert validated["max_error_mm"]<=validated["tolerance_mm"]
    assert not validated["nc_exported"] and not validated["controller_validated"]
    nc=fixed["nc_export"]
    assert nc["export_mode"]=="streaming" and not nc["manufacturing_ready"]
    assert nc["movements"]>0 and nc["movements"]<=nc["estimated_events"]
    assert nc["estimated_events"]==multi["nc_default_event_upper_bound"]
    assert sum(s["bytes"] for s in nc["files"])>0
    assert nc["python_peak_bytes"] is None
    circular=fixed["nc_arcs"]
    assert circular["arc_commands"]==validated["accepted_arcs"]>0
    assert (circular["movements"]+circular["source_edges_in_arcs"]-circular["arc_commands"]
            +circular["source_edges_in_merged_lines"]-circular["merged_line_commands"])==nc["movements"]
    assert circular["movements"]<nc["movements"]
    assert sum(s["bytes"] for s in circular["files"])<sum(s["bytes"] for s in nc["files"])
    assert circular["max_arc_error_mm"]<=0.001
    profile=circular["phase_profile"]
    assert profile["clearance_calls"]>=2*circular["arc_commands"]
    assert profile["clearance_seconds"]>=0
    assert len(profile["stages"])==len(circular["files"])
    assert all(s["write_seconds"]>=s["write_clearance_seconds"]>=0 and
               s["readback_seconds"]>=s["readback_clearance_seconds"]>=0 for s in profile["stages"])
    assert nc["phase_profile"]["clearance_calls"]==0
    warm=fixed["nc_arcs_warm"]
    assert fixed["nc_arcs_cache_equal"] and circular["files"]==warm["files"]
    assert circular["phase_profile"]["stages"][0]["compact_cache_status"]=="saved"
    assert warm["phase_profile"]["stages"][0]["compact_cache_status"]=="hit"
    assert warm["phase_profile"]["stages"][0]["write_clearance_calls"]==0
    assert warm["phase_profile"]["stages"][0]["readback_clearance_calls"]>=warm["arc_commands"]
    assert fixed["nc_arcs_scalar_equal"] and fixed["nc_arcs_scalar"]["files"]==circular["files"]
    assert not circular["phase_profile"]["proposal_vectorized"]
    assert fixed["nc_arcs_scalar"]["phase_profile"]["stages"][0]["compact_cache_status"]=="hit"
    assert fixed["nc_arcs_vector_proposal_equal"]
    assert fixed["nc_arcs_vector_proposal"]["phase_profile"]["proposal_vectorized"]
    assert fixed["nc_arcs_vector_proposal"]["phase_profile"]["stages"][0]["compact_cache_status"]=="saved"
    print(json.dumps(fixed,indent=2))


def test_zip_with_multiple_projects_rejected(tmp_path):
    path=tmp_path/"ambiguous.zip"
    with ZipFile(path,"w") as archive:
        archive.writestr("one.pcbstudio.json","{}")
        archive.writestr("two.pcbstudio.json","{}")
    with pytest.raises(ValueError,match="exactly one"):
        bp.read_project(path)


def test_schema_two_benchmark_archive(tmp_path):
    root=Path(__file__).resolve().parents[1]/"examples"/"synthetic_board"
    top=tmp_path/"top.gbr"
    top.write_bytes((root/"bottom.gbr").read_bytes())
    record=dict(format="pictronics-pcb-studio",schema_version=2,manufacturing_ready=False,
                name="double sided",sources=capture_sources(top=str(top),bottom=str(root/"bottom.gbr"),
                outline=str(root/"outline.gbr")),
                cam=dict(side="bottom",diameter=0.4,target=0.4,passes=1,overlap=0.1,
                         cutter=1,stock_margin=3,tab_anchors=[],tab_width=2),
                registration=dict(margins=[10.,10.,10.,10.],mirror="x",
                                  pin_diameter_mm=3.,clearance_mm=1.))
    path=tmp_path/"two.pcbstudio.json"
    path.write_text(json.dumps(record))
    assert bp.read_project(path)==record
    result=bp.benchmark(record,single_only=True)
    assert result["equal_geometry"]
    record["registration"]["mirror"]="none"
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError,match="registration"):
        bp.read_project(path)


@pytest.mark.parametrize("archive_input",[False,True])
def test_parallel_cam_cli_saved_project_end_to_end(tmp_path,monkeypatch,archive_input):
    import subprocess
    from hashlib import sha256
    monkeypatch.setenv("PCB_STUDIO_DISABLE_CACHE","1")
    header="%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0.05*%\nD10*\n"
    points=[(col*14000000,row*10000000) for row in range(2) for col in range(6)]
    outline=tmp_path/"outline.gbr"
    copper=tmp_path/"bottom.gbr"
    outline.write_text(header+"\n".join(rect(x,y) for x,y in points)+"\nM02*\n")
    copper.write_text(header+"\n".join(f"X{x+225000}Y{y+3000000}D03*" for x,y in points)+"\nM02*\n")
    record=dict(format="pictronics-pcb-studio",schema_version=1,manufacturing_ready=False,
                name="synthetic panel",sources=capture_sources(bottom=str(copper),outline=str(outline)),
                cam=dict(side="bottom",diameter=.4,target=.3,passes=1,overlap=.1,
                         cutter=1,stock_margin=3,tab_anchors=[],tab_width=2))
    if archive_input:
        path=tmp_path/"panel.zip"
        with ZipFile(path,"w") as archive:
            archive.writestr("panel.pcbstudio.json",json.dumps(record))
    else:
        path=tmp_path/"panel.pcbstudio.json"
        path.write_text(json.dumps(record))
    digest=sha256(path.read_bytes()).hexdigest()
    output=tmp_path/"report.json"
    script=Path(__file__).resolve().parents[1]/"research"/"benchmark_cam_parallel.py"
    command=[sys.executable,str(script),str(path),"--side","bottom","--passes","5",
             "--workers","2","4","--trials","1","--overlap","0.1","--output",str(output)]
    completed=subprocess.run(command,capture_output=True,text=True,encoding="utf-8",
                             errors="replace",timeout=120)
    assert completed.returncode==0,completed.stderr
    report=json.loads(output.read_text(encoding="utf-8"))
    assert report==json.loads(completed.stdout)
    assert report["exact_job_equal"] and report["exact_cam_exchange_equal"]
    assert report["experimental_only"] and not report["manufacturing_ready"]
    assert report["side"]=="bottom" and report["settings"]["passes"]==5
    assert report["settings"]["cutout_diameter_mm"]==1
    assert report["settings"]["stock_margin_mm"]==3
    assert len(report["pass_reports"])==5
    assert report["pass_reports"][-1]["selected_paths"]>0
    assert report["isolation_vertices"]>0
    assert set(report["methods"])=={"1","2","4"}
    assert report["trial_orders"]==[[1,2,4]]
    assert report["system"]["python"] and "logical_cpu_count" in report["system"]
    assert report["import_seconds"]>=0
    assert report["methods"]["1"]["reduction_percent"]==0
    for method in report["methods"].values():
        assert method["min_seconds"]==method["cam_seconds"]==method["max_seconds"]
    assert all(len(m["samples_seconds"])==1 and m["cam_seconds"]>0
               for m in report["methods"].values())
    assert sha256(path.read_bytes()).hexdigest()==digest
    previous=output.read_bytes()
    duplicate=subprocess.run(command,capture_output=True,text=True,timeout=30)
    assert duplicate.returncode!=0 and output.read_bytes()==previous
