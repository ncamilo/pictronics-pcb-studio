"""Private project benchmark: no Qt, no CNC, no uploaded PCB data.

Run from the repository: python research/benchmark_project.py project.pcbstudio.json
or supply a ZIP containing exactly one project archive.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch
from zipfile import ZipFile

from pcb_studio.infrastructure.cam import project_file as pf
from pcb_studio.infrastructure.cam.project_cache import cache_inventory
from pcb_studio.infrastructure.persistence.performance import system_info
from pcb_studio.infrastructure.cam.motion_preview import MAX_PREVIEW_EVENTS, estimate_motion_budget
from pcb_studio.domain.tools import ProcessSettings
from pcb_studio.domain.depth import DepthSetup
from pcb_studio.domain.work_frame import WorkFrame, RegistrationSettings
from pcb_studio.infrastructure.cam.nc_stream import MAX_STREAM_EVENTS, export_stream
from pcb_studio.infrastructure.cam.arc_study import study_isolation
from pcb_studio.infrastructure.cam.arc_validation import validate_arc_candidates


def read_project(path):
    path=Path(path)
    if path.suffix.lower()==".zip":
        with ZipFile(path) as archive:
            members=[m for m in archive.infolist()
                     if not m.is_dir() and m.filename.lower().endswith(".pcbstudio.json")]
            if len(members)!=1:
                raise ValueError("ZIP must contain exactly one .pcbstudio.json")
            if members[0].file_size>pf.MAX_PROJECT:
                raise ValueError("Project exceeds archive size limit")
            with archive.open(members[0]) as stream:
                raw=stream.read(pf.MAX_PROJECT+1)
    else:
        with path.open("rb") as stream:
            raw=stream.read(pf.MAX_PROJECT+1)
    if len(raw)>pf.MAX_PROJECT:
        raise ValueError("Project exceeds archive size limit")
    record=json.loads(raw)
    if (record.get("format")!="pictronics-pcb-studio"
            or type(record.get("schema_version")) is not int
            or record["schema_version"] not in (1,2,3)
            or record.get("manufacturing_ready") is not False
            or not isinstance(record.get("cam"),dict)):
        raise ValueError("Expected a supported project with saved CAM settings")
    pf.verify_sources(record["name"],record["sources"])
    if record["schema_version"] in (2,3):
        RegistrationSettings.from_record(record.get("registration"))
    elif "registration" in record:
        raise ValueError("Registration requires project schema 2")
    if record["schema_version"]==3:
        from pcb_studio.infrastructure.cam.double_side_cache import DoubleCamSettings
        DoubleCamSettings.from_record(record.get("double_cam"))
    elif "double_cam" in record:
        raise ValueError("Double CAM requires project schema 3")
    return record


def _default_process(job):
    return tuple(ProcessSettings(0.1,0.1,30,10000,100) if s.operation=="isolation"
                   else ProcessSettings(1.6,0.8,30,10000,None if s.operation=="drill" else 100)
                   for s in job.stages)


def _summary(cam,job,status,seconds):
    counts=estimate_motion_budget(job,_default_process(job))
    per_pass=[]
    for s in job.isolation.stages:
        for p in s.pass_reports:
            paths=[r.coordinates for r in s.rings if r.pass_index==p.pass_index]
            per_pass.append(dict(pass_number=p.pass_index+1,paths=len(paths),
                                 open_paths=sum(path[0]!=path[-1] for path in paths),
                                 vertices=sum(map(len,paths))))
    return dict(seconds=seconds,cache_status=status,
                nc_default_event_upper_bound=sum(counts),nc_event_limit=MAX_PREVIEW_EVENTS,
                nc_default_budget_ok=sum(counts)<=MAX_PREVIEW_EVENTS,
                nc_stream_event_limit=MAX_STREAM_EVENTS,
                nc_stream_budget_ok=sum(counts)<=MAX_STREAM_EVENTS,
                nc_stage_event_upper_bounds=list(counts),isolation_path_details=per_pass,
                operations=[dict(operation=s.operation,diameter_mm=s.diameter_mm,
                                 features=s.feature_count,cutting_xy_mm=s.cutting_xy_mm)
                            for s in job.stages],
                isolation_paths=sum(s.feature_count for s in job.stages if s.operation=="isolation"),
                residual_mm2=cam["isolation_residual_mm2"],
                diagnostics=[d.code for d in job.diagnostics],
                isolation_mode=cam["settings"]["isolation_mode"],
                pass_reports=cam["isolation_passes"],
                rejected_passes=[d.detail for d in job.diagnostics
                                 if d.code in ("isolation_pass_rejected","isolation_tool_rejected")])


def benchmark_nc(job,cam,record,*,measure_memory=False,progress=None,arc_project=None,arc_tolerance=0.001,vectorized=True,proposal_vectorized=False):
    """Export actual NC to a disposable directory; retain only aggregate metrics."""
    import tracemalloc
    from hashlib import sha256
    frame_data=record.get("work_frame")
    frame=WorkFrame(tuple(frame_data["origin"]),frame_data["mirror"]) if frame_data else WorkFrame()
    setup=DepthSetup(1.6,3,0.1)
    settings=_default_process(job)
    def _file_digest(path):
        digest=sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda:stream.read(1024*1024),b""):
                digest.update(chunk)
        return digest.hexdigest()
    with tempfile.TemporaryDirectory(prefix="pcb-nc-benchmark-") as temp:
        if measure_memory:
            tracemalloc.start()
        start=perf_counter()
        profile={}
        try:
            folder=export_stream(temp,job,setup,settings,
                                 start_xy=tuple(cam["stock_bounds"][:2]),frame=frame,progress=progress,
                                 arc_project=arc_project,arc_tolerance=arc_tolerance,profile=profile,vectorized=vectorized,
                                 proposal_vectorized=proposal_vectorized)
            seconds=perf_counter()-start
            peak=tracemalloc.get_traced_memory()[1] if measure_memory else None
        finally:
            if measure_memory:
                tracemalloc.stop()
        manifest=json.loads((folder/"manifest.json").read_text())
        return dict(seconds=seconds,phase_profile=profile,python_peak_bytes=peak,
                    memory_tracing_enabled=measure_memory,manufacturing_ready=False,
                    export_mode=manifest["export_mode"],
                    interpolation=manifest.get("interpolation","linear"),
                    arc_commands=sum(s.get("arc_commands",0) for s in manifest["stages"]),
                    source_edges_in_arcs=sum(s.get("source_edges_in_arcs",0) for s in manifest["stages"]),
                    merged_line_commands=sum(s.get("merged_line_commands",0) for s in manifest["stages"]),
                    source_edges_in_merged_lines=sum(s.get("source_edges_in_merged_lines",0) for s in manifest["stages"]),
                    max_arc_error_mm=max(s.get("max_arc_error_mm",0) for s in manifest["stages"]),
                    estimated_events=manifest["estimated_event_upper_bound"],
                    movements=sum(s["movements"] for s in manifest["stages"]),
                    files=[dict(operation=s["operation"],movements=s["movements"],
                                bytes=(folder/s["file"]).stat().st_size,
                                sha256=_file_digest(folder/s["file"]),
                                collapsed_moves=s["collapsed_moves"]) for s in manifest["stages"]])


def benchmark(record,*,single_only=False,progress=None,mode=None,nc=False,nc_memory=False,
              arc_study=False,arc_tolerance=0.001,nc_arcs=False,nc_arc_repeat=False,nc_scalar_compare=False,nc_vector_proposal_compare=False):
    name,sources=record["name"],record["sources"]
    saved=dict(record["cam"])
    if mode is not None:
        saved["isolation_mode"]=mode
    saved["tab_anchors"]=tuple(tuple(xy) for xy in saved["tab_anchors"])
    baseline=saved|{"passes":1,"overlap":0.2}
    def announce(message):
        if progress:
            progress(message)

    def import_once():
        start=perf_counter()
        project=pf.import_sources(name,sources,progress=progress)
        if record.get("schema_version") in (2,3):
            RegistrationSettings.from_record(record.get("registration")).for_project(project)
        return project,perf_counter()-start

    def cam_once(project,settings):
        return pf.plan_cached_cam(project,sources,progress=progress,**settings)

    # Use a disposable cache. Do not alter the user's normal cache, project
    # archive, performance history, zero XY, or saved NC settings.
    with tempfile.TemporaryDirectory(prefix="pcb-benchmark-") as directory:
        with patch.dict(os.environ,{"PCB_STUDIO_CACHE_DIR":directory,
                                    "PCB_STUDIO_DISABLE_CACHE":"1"}):
            announce("Baseline: import with cache disabled")
            original,t0=import_once()
            announce("Baseline: calculate single-pass CAM without cache")
            a,ja,sa,ta=cam_once(original,baseline)
            with patch.dict(os.environ,{"PCB_STUDIO_DISABLE_CACHE":"0"}):
                announce("Cold cache: import and seed geometry")
                cold,ti=import_once()
                announce("Cold cache: calculate single-pass CAM and store")
                b,jb,sb,tb=cam_once(cold,baseline)
                announce("Warm cache: repeat import")
                warm,tw=import_once()
                announce("Warm cache: repeat single-pass CAM")
                c,jc,sc,tc=cam_once(warm,baseline)
                if original!=cold or cold!=warm or a!=b or b!=c or ja!=jb or jb!=jc:
                    raise AssertionError("Cached and uncached geometry/CAM results differ")
                if not any(s.operation=="isolation" for s in ja.stages):
                    raise AssertionError("Single-pass reference has no isolation paths")
                report=dict(system=system_info(),
                            import_seconds=dict(disabled=t0,cold=ti,warm=tw),
                            single_pass=dict(disabled=_summary(a,ja,sa,ta),
                                             cold=_summary(b,jb,sb,tb),
                                             warm=_summary(c,jc,sc,tc)),
                            equal_geometry=True,cam_cache_hit=sc=="CAM cache hit",
                            cam_speedup=ta/tc if tc>0 and sc=="CAM cache hit" else None)
                nc_job,nc_cam=jc,c
                if saved!=baseline and not single_only:
                    announce("Saved CAM settings: independent multipass diagnostic")
                    multi,jm,sm,tm=cam_once(warm,saved)
                    result=_summary(multi,jm,sm,tm)
                    # Compare the first-pass contours, independent of later
                    # passes. Never treat a partial result as a cache speedup.
                    first=[r.coordinates for s in ja.isolation.stages for r in s.rings
                           if r.pass_index==0]
                    actual=[r.coordinates for s in jm.isolation.stages for r in s.rings
                            if r.pass_index==0]
                    result["first_pass_preserved"]=(first==actual)
                    result["passes_requested"]=saved["passes"]
                    if not result["first_pass_preserved"]:
                        raise AssertionError("Saved settings changed the first-pass contours")
                    report["saved_settings"]=result
                    nc_job,nc_cam=jm,multi
                    if sm=="CAM cache saved":
                        announce("Warm cache: repeat saved multipass CAM")
                        again,jagain,sagain,tagain=cam_once(warm,saved)
                        if again!=multi or jagain!=jm:
                            raise AssertionError("Cached multipass CAM differs")
                        report["saved_settings_warm"]=_summary(again,jagain,sagain,tagain)
                if arc_study:
                    announce("Geometry-only circular arc study")
                    report["arc_study"]=study_isolation(nc_job,arc_tolerance,progress)
                    frame_data=record.get("work_frame")
                    frame=WorkFrame(tuple(frame_data["origin"]),frame_data["mirror"]) if frame_data else WorkFrame()
                    announce("Rounded arc and nominal tool envelope study")
                    report["arc_validation"]=validate_arc_candidates(nc_job,warm,frame,arc_tolerance,progress)
                if nc or nc_memory or nc_arcs or nc_arc_repeat or nc_scalar_compare or nc_vector_proposal_compare:
                    announce("Streaming NC export and independent disk validation")
                    report["nc_export"]=benchmark_nc(nc_job,nc_cam,record,measure_memory=nc_memory,progress=progress)
                if nc_arcs or nc_arc_repeat or nc_scalar_compare or nc_vector_proposal_compare:
                    announce("Experimental circular NC export and independent disk validation")
                    report["nc_arcs"]=benchmark_nc(nc_job,nc_cam,record,measure_memory=nc_memory,
                        progress=progress,arc_project=warm,arc_tolerance=arc_tolerance)
                    if nc_arc_repeat:
                        announce("Warm compact XY cache: repeat circular NC export")
                        report["nc_arcs_warm"]=benchmark_nc(nc_job,nc_cam,record,measure_memory=nc_memory,
                            progress=progress,arc_project=warm,arc_tolerance=arc_tolerance)
                        if report["nc_arcs"]["files"]!=report["nc_arcs_warm"]["files"]:
                            raise AssertionError("Warm compact NC differs from cold export")
                        report["nc_arcs_cache_equal"]=True
                    if nc_scalar_compare:
                        announce("Scalar reference: repeat circular NC verification with warm cache")
                        report["nc_arcs_scalar"]=benchmark_nc(nc_job,nc_cam,record,measure_memory=nc_memory,
                            progress=progress,arc_project=warm,arc_tolerance=arc_tolerance,vectorized=False)
                        if report["nc_arcs"]["files"]!=report["nc_arcs_scalar"]["files"]:
                            raise AssertionError("Scalar and vectorized NC files differ")
                        report["nc_arcs_scalar_equal"]=True
                    if nc_vector_proposal_compare:
                        announce("Experimental vector proposals: independent cold template cache")
                        report["nc_arcs_vector_proposal"]=benchmark_nc(nc_job,nc_cam,record,measure_memory=nc_memory,
                            progress=progress,arc_project=warm,arc_tolerance=arc_tolerance,proposal_vectorized=True)
                        report["nc_arcs_vector_proposal_equal"]=(report["nc_arcs"]["files"]==
                                                                report["nc_arcs_vector_proposal"]["files"])
                count,size=cache_inventory()
                report["cache_entries"]=count
                report["cache_bytes"]=size
                return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project",type=Path)
    parser.add_argument("--output",type=Path,help="Write the metrics-only JSON report")
    parser.add_argument("--mode",choices=("fixed","adaptive","legacy"),default=None)
    parser.add_argument("--arc-study",action="store_true",help="Study circular arc candidates; no NC output")
    parser.add_argument("--arc-tolerance",type=float,default=0.001,help="Research centerline tolerance in mm")
    parser.add_argument("--nc-vector-proposal-compare",action="store_true",help="Compare experimental vector arc proposals with default scalar proposals")
    parser.add_argument("--nc-scalar-compare",action="store_true",help="Compare with scalar NC preflight and readback")
    parser.add_argument("--nc-arc-repeat",action="store_true",help="Repeat circular export with compact XY cache warm; compare exact file digests")
    parser.add_argument("--nc-arcs",action="store_true",help="Compare linear and experimental circular NC exports")
    parser.add_argument("--nc",action="store_true",help="Benchmark actual offline NC disk export")
    parser.add_argument("--nc-memory",action="store_true",help="Also measure incremental Python heap (slower; not total RSS)")
    parser.add_argument("--single-only",action="store_true",help="Skip saved multipass diagnostic")
    args=parser.parse_args()
    record=read_project(args.project)
    report=benchmark(record,single_only=args.single_only,mode=args.mode,nc=args.nc,nc_memory=args.nc_memory,
                     arc_study=args.arc_study,arc_tolerance=args.arc_tolerance,nc_arcs=args.nc_arcs,nc_arc_repeat=args.nc_arc_repeat,nc_scalar_compare=args.nc_scalar_compare,
                     nc_vector_proposal_compare=args.nc_vector_proposal_compare,
                     progress=lambda message:print(message,file=sys.stderr,flush=True))
    payload=json.dumps(report,indent=2,allow_nan=False)
    print(payload)
    if args.output:
        # Exclusive creation: do not overwrite a project or another report.
        with args.output.open("x",encoding="utf-8") as stream:
            stream.write(payload+"\n")


if __name__=="__main__":
    main()
