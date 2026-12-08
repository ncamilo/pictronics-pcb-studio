"""Atomic, independently read-back verified double-sided NC preview.

Registration and flipping are human checkpoints, never controller commands.
No spindle activation, tool change, controller offsets or physical approval.
"""
from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
import shutil
import tempfile

from pcb_studio.domain.depth import DepthSetup
from pcb_studio.infrastructure.cam.double_side_job import DoubleSideJob
from pcb_studio.infrastructure.cam import nc_stream
from pcb_studio.infrastructure.cam.motion_preview import estimate_motion_budget


def face_jobs(job):
    if not isinstance(job,DoubleSideJob) or not job.isolation_complete:
        raise ValueError("Double-sided NC preview blocked: incomplete isolation")
    if tuple(p.name for p in job.phases)!=("registration","top_isolation","manual_flip",
                                          "bottom_isolation","drilling","cutout"):
        raise ValueError("Invalid double-sided phase sequence")
    reg,top,flip,bottom,drill,cut=job.phases
    f=job.registration
    if (reg.stages or flip.stages or top.face!="top"
            or any(p.face!="bottom" for p in (flip,bottom,drill,cut))
            or tuple(p.frame for p in job.phases)!=(f.top,f.top,f.bottom,f.bottom,f.bottom,f.bottom)
            or any(s.operation!="isolation" for s in (*top.stages,*bottom.stages))
            or any(s.operation not in ("drill","mill_slot") for s in drill.stages)
            or any(s.operation not in ("cutout_internal","cutout_external") for s in cut.stages)
            or (*bottom.stages,*drill.stages,*cut.stages)!=job.bottom_job.stages):
        raise ValueError("Invalid double-sided stage identity")
    # Top has no drilling or cutout stages; existing stage machinery uses only
    # the isolation component when resolving paths from this view.
    top_job=replace(job.bottom_job,copper_side="top",isolation=job.top_isolation,
                    stages=top.stages,diagnostics=tuple(d for side,d in job.diagnostics if side=="top"))
    return top_job,job.bottom_job


def _digest(path):
    h=sha256()
    with path.open("rb") as stream:
        for block in iter(lambda:stream.read(1024*1024),b""):
            h.update(block)
    return h.hexdigest()


def export_double_side_nc(directory,job,top_setup,top_settings,bottom_setup,bottom_settings,*,progress=None):
    """Write two independent face bundles; publish only if both verify."""
    top,bottom=face_jobs(job)
    if not isinstance(top_setup,DepthSetup) or not isinstance(bottom_setup,DepthSetup):
        raise ValueError("Explicit depth setup required for both faces")
    if top_setup.thickness_mm!=bottom_setup.thickness_mm:
        raise ValueError("Stock thickness must match for both faces")
    top_settings,bottom_settings=tuple(top_settings),tuple(bottom_settings)
    budget=sum(estimate_motion_budget(top,top_settings))+sum(estimate_motion_budget(bottom,bottom_settings))
    if budget>nc_stream.MAX_STREAM_EVENTS:
        raise ValueError("Double-sided NC exceeds combined streaming resource limit")
    f=job.registration
    root=Path(tempfile.mkdtemp(prefix=".pcb-double-nc-preview-",dir=directory))
    final=root.with_name(root.name[1:])
    rows=[]
    try:
        for i,(name,face,setup,settings,frame) in enumerate((
                ("02-top",top,top_setup,top_settings,f.top),
                ("04-bottom",bottom,bottom_setup,bottom_settings,f.bottom))):
            def report(message):
                if progress:
                    if message.startswith("NC progress "):
                        head,sep,tail=message.partition("%")
                        percent=int(head.split()[-1])
                        progress(f"NC progress {min(99,i*50+percent//2)}%{tail} | {name}")
                    else:
                        progress(f"{name}: {message}")
            folder=nc_stream.export_stream(root,face,setup,settings,start_xy=frame.origin,
                                           frame=frame,progress=report,isolation_only=(i==0))
            destination=root/name
            nc_stream.rename_verified_directory(folder,destination)
            manifest=json.loads((destination/"manifest.json").read_text(encoding="utf-8"))
            for stage in manifest["stages"]:
                operation=stage["operation"]
                phase=("top_isolation" if i==0 else "bottom_isolation" if operation=="isolation"
                       else "drilling" if operation in ("drill","mill_slot") else "cutout")
                rel=f"{name}/{stage['file']}"
                rows.append(dict(phase=phase,face=face.copper_side,file=rel,
                                 operation=operation,diameter_mm=stage["diameter_mm"],
                                 settings=stage["settings"],movements=stage["movements"],
                                 collapsed_moves=stage["collapsed_moves"],
                                 sha256=_digest(root/rel)))
        pins=[list(xy) for xy in f.pin_centers_work]
        (root/"01-registration.txt").write_text(
            "MANUAL FIXTURE CHECKPOINT - OFFLINE ONLY\n"
            f"Nominal pin centers in fixture XY (mm): {pins}\n"
            f"Nominal pin diameter (mm): {f.pin_diameter_mm:g}\n"
            "No registration drilling NC supplied. Verify actual fixture and material.\n",
            encoding="utf-8")
        (root/"03-manual-flip.txt").write_text(
            "MANUAL CHECKPOINT - OFFLINE ONLY\n"
            f"Reverse {f.mirror.upper()} about the fixture centerline.\n"
            "Verify XY alignment and establish the new surface Z independently.\n"
            "Do not concatenate or automatically execute face files.\n",encoding="utf-8")
        (root/"README.txt").write_text(
            "OFFLINE VISUALIZATION ONLY - DO NOT RUN ON CNC.\n"
            "No spindle commands or tool changes. All tools and depths are nominal.\n"
            "Registration and flip are manual checkpoints. No machine or fixture collision approval.\n",
            encoding="utf-8")
        manifest=dict(format="offline-double-sided-nc-preview",schema_version=1,
                      manufacturing_ready=False,controller_validated=False,spindle_commands=False,
                      virtual_tools=True,project=job.project_name,registration=asdict(f),
                      top_setup=asdict(top_setup),bottom_setup=asdict(bottom_setup),
                      estimated_event_upper_bound=budget,stream_event_limit=nc_stream.MAX_STREAM_EVENTS,
                      phases=[dict(name=p.name,face=p.face,work_frame=asdict(p.frame),
                                   files=[s["file"] for s in rows if s["phase"]==p.name],
                                   checkpoint={"registration":"01-registration.txt","manual_flip":"03-manual-flip.txt"}.get(p.name))
                              for p in job.phases],
                      diagnostics=[dict(face=side,**asdict(d)) for side,d in job.diagnostics],
                      stages=rows)
        (root/"manifest.json").write_text(json.dumps(manifest,indent=2,allow_nan=False)+"\n",encoding="utf-8")
        if final.exists():
            raise ValueError("Double-sided NC destination already exists")
        nc_stream.rename_verified_directory(root,final)
    except BaseException:
        shutil.rmtree(root,ignore_errors=True)
        raise
    if progress:
        progress("NC progress 100% | Both face previews verified and published")
    return final
