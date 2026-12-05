"""Bounded-memory offline NC export with independent disk readback.

Only source CAM geometry is kept in memory. Each file is written and reread
line by line. A private temporary directory is published only after all
stages pass validation. No CNC execution or machine authorization.
"""
from dataclasses import asdict
from itertools import pairwise
from math import ceil
from time import perf_counter, sleep
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from pcb_studio.domain.depth import DepthSetup, depth_levels, validate_depth
from pcb_studio.domain.pcb import validate_xy
from pcb_studio.domain.tools import CuttingTool, ToolLibrary
from pcb_studio.domain.work_frame import WorkFrame
from pcb_studio.infrastructure.cam.tool_binding import ToolSelection, bind_job_tools
from pcb_studio.infrastructure.cam.motion_preview import stage_paths, estimate_motion_budget
from pcb_studio.infrastructure.cam.motion_validation import _source_paths
from pcb_studio.infrastructure.cam.gcode_readback import EPS, GRAMMAR, _values
from pcb_studio.infrastructure.cam.gcode_preview import _number
from pcb_studio.infrastructure.cam.nc_stage_preview import HEADER, FOOTER

MAX_STREAM_EVENTS=20_000_000
MAX_LINE=160
PATTERNS=dict(GRAMMAR)


def require(ok,message):
    if not ok:
        raise ValueError(message)


def rename_verified_directory(source, destination):
    """Publish or move a verified bundle without copying partial output.

    Windows scanners and other open handles can temporarily deny a rename.
    Retry only explicit Windows access/sharing/lock errors, with bounded
    backoff. Do not replace an existing destination or retry other failures.
    The caller retains responsibility for private-directory cleanup.
    """
    delays=(0.05,0.1,0.2,0.4,0.8)
    for attempt in range(len(delays)+1):
        if os.path.lexists(destination):
            raise FileExistsError(f"NC destination already exists: {destination}")
        try:
            os.rename(source,destination)
            return
        except OSError as exc:
            if getattr(exc,"winerror",None) not in (5,32,33) or attempt==len(delays):
                raise
            sleep(delays[attempt])


def _near(a,b):
    return len(a)==len(b) and all(abs(x-y)<=EPS for x,y in zip(a,b))


def _collapsed(a,b):
    # Fast exclusion: values more than one decimal quantum apart cannot
    # collapse when rounded to six decimal places.
    return a!=b and all(abs(x-y)<=0.000001 for x,y in zip(a,b)) and (
        tuple(float(_number(v)) for v in a)==tuple(float(_number(v)) for v in b))


def _prepare(job,setup,settings,start_xy,frame,*,vectorized=True,isolation_only=False):
    require(isinstance(frame,WorkFrame) and isinstance(setup,DepthSetup),"Invalid frame or depth setup")
    validate_xy(start_xy)
    for v in (*start_xy,setup.safe_z_mm):
        _number(v)
    require(float(_number(setup.safe_z_mm))>0,"Invalid rounded safe Z")
    require(any(s.operation=="isolation" for s in job.stages),"NC preview blocked: no isolation paths")
    require(not any(d.code in ("isolation_pass_rejected","isolation_tool_rejected")
                    for d in job.diagnostics),"NC preview blocked: rejected isolation pass or tool")
    settings=tuple(settings)
    require(len(settings)==len(job.stages),"One process setting per stage")
    ranks={"isolation":0,"drill":1,"mill_slot":2,"cutout_internal":3,"cutout_external":4}
    order=[ranks.get(s.operation,-1) for s in job.stages]
    if isolation_only:
        require(bool(order) and all(rank==0 for rank in order),"Expected isolation-only stages")
    else:
        require(-1 not in order and order==sorted(order) and order[-1]==4 and order.count(4)==1,
                "Invalid CAM stage order")
    tools=tuple(CuttingTool(f"virtual-{i}","Virtual preview tool",
                "drill" if s.operation=="drill" else "end_mill",
                s.diameter_mm,p.depth_mm) for i,(s,p) in enumerate(zip(job.stages,settings)))
    bind_job_tools(job,ToolLibrary(tools),tuple(ToolSelection(t.tool_id,p) for t,p in zip(tools,settings)))
    budget=sum(estimate_motion_budget(job,settings))
    require(budget<=MAX_STREAM_EVENTS,
            f"NC stream exceeds resource limit: {budget:,} / {MAX_STREAM_EVENTS:,} estimated events")
    plans=[]
    for s,p in zip(job.stages,settings):
        validate_depth(s.operation,p.depth_mm,setup)
        levels=depth_levels(p.depth_mm,p.max_stepdown_mm)
        require(all(float(_number(z))<0 for z in levels),"Invalid rounded cutting depth")
        require(float(_number(p.plunge_mm_min))>0 and
                (p.feed_xy_mm_min is None or float(_number(p.feed_xy_mm_min))>0),"Invalid rounded feed")
        paths=stage_paths(s,job)
        require(paths==_source_paths(s,job),"Invalid source path metadata")
        count=0
        require(bool(paths[0]),"Invalid source path")
        previous=paths[0][0]
        for path in paths:
            require(len(path)==1 if s.operation=="drill" else len(path)>=2,"Invalid source path")
            edges=None
            if vectorized and len(path)>=32:
                from pcb_studio.infrastructure.cam.nc_vector import preflight
                edges=preflight(path,frame)
            if edges is None:
                for xy in path:
                    validate_xy(xy)
                    for value in xy:
                        _number(value)
                    for value in frame.to_work(xy):
                        _number(value)
                edges=sum(a!=b for a,b in pairwise(path))
            count+=len(levels)*(edges+2)+int(previous!=path[0])+(
                len(levels)-1)*int(path[-1]!=path[0])
            previous=path[-1]
        plans.append((paths,levels,count))
    return settings,plans,budget


def _write_stage(stream,paths,levels,p,safe,frame,tick,*,arc=None,radius=None,arc_plan=None,vectorized=True):
    from pcb_studio.infrastructure.cam.nc_arc import ARC_MODES,encode_path
    first=frame.to_work(paths[0][0])
    stream.write("\n".join((HEADER,"G21","G90","G94",*(ARC_MODES if arc else ()),
                            f"G0 Z{_number(safe)}",
                            f"G0 X{_number(first[0])} Y{_number(first[1])}"))+"\n")
    current=paths[0][0]
    feedz=_number(p.plunge_mm_min)
    feedxy=None if p.feed_xy_mm_min is None else _number(p.feed_xy_mm_min)
    zsafe=_number(safe)
    def xyword(xy):
        x,y=frame.to_work(xy)
        return f"X{_number(x)} Y{_number(y)}"
    for path_index,path in enumerate(paths):
        for level in levels:
            if current!=path[0]:
                stream.write(f"G0 {xyword(path[0])}\n")
                tick()
            stream.write(f"G1 Z{_number(level)} F{feedz}\n")
            tick()
            current=path[0]
            if arc:
                words=(arc_plan.words(path_index,feedxy) if arc_plan is not None else
                       encode_path(path,frame,radius,arc,feedxy,vectorized=vectorized))
                for word,covered in words:
                    stream.write(word+"\n")
                    tick(covered)
                current=path[-1]
            else:
                for _,xy in pairwise(path):
                    if xy!=current:
                        stream.write(f"G1 {xyword(xy)} F{feedxy}\n")
                        tick()
                        current=xy
            stream.write(f"G0 Z{zsafe}\n")
            tick()
    stream.write(FOOTER+"\n")


def verify_stream_stage(stream,job,stage,p,setup,frame,previous_xy,tick=lambda n=1:None,*,arc=None,vectorized=True):
    """Independently reconstruct expected path order and parse actual disk words.

    No writer helper, accumulated event list or in-memory NC text is used.
    """
    from pcb_studio.infrastructure.cam.nc_arc import ARC_MODES,read_arc
    from pcb_studio.infrastructure.cam.nc_linear import read_linear_end
    paths=_source_paths(stage,job)
    def line():
        raw=stream.readline(MAX_LINE+1)
        require(bool(raw) and len(raw)<=MAX_LINE and raw.endswith("\n"),"Missing or oversized NC line")
        return raw.rstrip("\r\n")
    for expected in (HEADER,"G21","G90","G94",*(ARC_MODES if arc else ())):
        require(line()==expected,"Invalid NC envelope")
    m=GRAMMAR[3][1].fullmatch(line())
    require(m is not None,"Invalid initial Z")
    safe,=_values(m)
    m=GRAMMAR[0][1].fullmatch(line())
    require(m is not None,"Invalid initial XY")
    xy=_values(m)
    canonical=(*paths[0][0],setup.safe_z_mm)
    pos=(*xy,safe)
    require(safe>0 and _near(pos,frame.xyz(canonical)),"NC initial coordinate mismatch")
    lo=list(frame.to_work(paths[0][0]))
    hi=lo[:]
    source_collapsed=int(_collapsed((*previous_xy,setup.safe_z_mm),canonical))
    collapsed=movements=arcs=covered_edges=0
    max_arc_error=0.0
    merged_lines=merged_edges=0
    def consume(kind,end,feed=None,raw=None,*,covered=1,source_count=None):
        nonlocal pos,canonical,source_collapsed,collapsed,movements
        target=frame.xyz(end)
        require(_near(pos,frame.xyz(canonical)),"NC discontinuity")
        raw=line() if raw is None else raw
        pattern=PATTERNS[kind]
        match=pattern.fullmatch(raw)
        require(match is not None,"NC event mismatch")
        vals=_values(match)
        actual_feed=None
        if kind=="rapid_xy":
            require(pos[2]==safe,"Rapid below safe Z")
            actual=(*vals,safe)
        elif kind=="plunge":
            z,actual_feed=vals
            require(pos[2]==safe and z<0 and actual_feed>0,"Invalid plunge")
            actual=(*pos[:2],z)
        elif kind=="cut_xy":
            x,y,actual_feed=vals
            require(pos[2]<0 and actual_feed>0,"Invalid cutting move")
            actual=(x,y,pos[2])
        else:
            z,=vals
            require(pos[2]<0 and z==safe,"Invalid retract")
            actual=(*pos[:2],z)
        require(_near(actual,target),"NC coordinate mismatch")
        require((actual_feed is None and feed is None) or
                (actual_feed is not None and feed is not None and abs(actual_feed-feed)<=EPS),
                "NC feed mismatch")
        collapsed+=int(frame.xyz(canonical)!=target and pos==actual)
        source_collapsed+=int(_collapsed(canonical,end)) if source_count is None else source_count
        for axis in (0,1):
            lo[axis]=min(lo[axis],target[axis])
            hi[axis]=max(hi[axis],target[axis])
        canonical=end
        pos=actual
        movements+=1
        tick(covered)
    n=ceil(p.depth_mm/p.max_stepdown_mm)
    for path in paths:
        workspace=None
        if arc and vectorized:
            from pcb_studio.infrastructure.cam.nc_vector import readback_workspace
            workspace=readback_workspace(path,frame)
        for k in range(1,n+1):
            z=-p.depth_mm if k==n else -p.depth_mm*(k/n)
            entry=(*path[0],setup.safe_z_mm)
            if canonical!=entry:
                consume("rapid_xy",entry)
            consume("plunge",(*path[0],z),p.plunge_mm_min)
            if not arc:
                for a,b in pairwise(path):
                    if a!=b:
                        consume("cut_xy",(*b,z),p.feed_xy_mm_min)
            else:
                index=0
                while index<len(path)-1:
                    if path[index]==path[index+1]:
                        index+=1
                        continue
                    raw=line()
                    if raw.startswith(("G2 ","G3 ")):
                        require(pos[2]<0 and _near(pos,frame.xyz((*path[index],z))) and
                                pos[:2]==tuple(float(_number(v)) for v in frame.to_work(path[index])),
                                "Invalid arc entry")
                        last,check=read_arc(raw,path,index,frame,stage.diameter_mm/2,arc,p.feed_xy_mm_min,
                                            workspace=workspace)
                        # Bounds enclose the original chords plus certified deviation.
                        if workspace is not None:
                            low,high,count=workspace.span_summary(index,last,check.error_mm)
                            for axis in (0,1):
                                lo[axis]=min(lo[axis],low[axis])
                                hi[axis]=max(hi[axis],high[axis])
                            source_collapsed+=count
                        else:
                            for k in range(index,last+1):
                                target=frame.to_work(path[k])
                                for axis in (0,1):
                                    lo[axis]=min(lo[axis],target[axis]-check.error_mm)
                                    hi[axis]=max(hi[axis],target[axis]+check.error_mm)
                                if k>index:
                                    source_collapsed+=int(_collapsed((*path[k-1],z),(*path[k],z)))
                        canonical=(*path[last],z)
                        pos=(*map(lambda v:float(_number(v)),frame.to_work(path[last])),pos[2])
                        arcs+=1
                        covered_edges+=last-index
                        max_arc_error=max(max_arc_error,check.error_mm)
                        movements+=1
                        tick(last-index)
                        index=last
                    else:
                        last=read_linear_end(raw,path,index,frame,p.feed_xy_mm_min)
                        count=last-index
                        if count>1:
                            merged_lines+=1
                            merged_edges+=count
                            source_count=0
                            for q in range(index+1,last+1):
                                source_count+=int(_collapsed((*path[q-1],z),(*path[q],z)))
                                target=frame.to_work(path[q])
                                for axis in (0,1):
                                    lo[axis]=min(lo[axis],target[axis]-EPS)
                                    hi[axis]=max(hi[axis],target[axis]+EPS)
                            consume("cut_xy",(*path[last],z),p.feed_xy_mm_min,raw,
                                    covered=count,source_count=source_count)
                        else:
                            consume("cut_xy",(*path[last],z),p.feed_xy_mm_min,raw)
                        index=last
            consume("retract",(*path[-1],setup.safe_z_mm))
    require(pos[2]==safe and line()==FOOTER and stream.read(1)=="","Invalid final NC envelope")
    result=dict(movements=movements,collapsed_moves=collapsed,bounds_xy=lo+hi)
    if arc:
        result.update(arc_commands=arcs,source_edges_in_arcs=covered_edges,max_arc_error_mm=max_arc_error,
                      merged_line_commands=merged_lines,source_edges_in_merged_lines=merged_edges,
                      bounds_are_conservative=True)
    return result,source_collapsed


def export_stream(directory,job,setup,settings,*,start_xy,frame=WorkFrame(),progress=None,
                  arc_project=None,arc_tolerance=0.001,profile=None,vectorized=True,
                  proposal_vectorized=False,isolation_only=False):
    started=perf_counter()
    if profile is not None:
        profile.clear()
        profile.update(stages=[],clearance_calls=0,clearance_seconds=0.0,
                       vectorized=vectorized,proposal_vectorized=proposal_vectorized)
    if progress:
        progress("Preparing NC streaming export")
    settings,plans,budget=_prepare(job,setup,settings,start_xy,frame,vectorized=vectorized,
                                  isolation_only=isolation_only)
    if profile is not None:
        profile["preflight_seconds"]=perf_counter()-started
    phase_start=perf_counter()
    from pcb_studio.infrastructure.cam.nc_arc import arc_context
    from pcb_studio.infrastructure.cam.nc_arc_cache import ArcPlanCache
    context=arc_context(job,arc_project,arc_tolerance) if arc_project is not None else None
    if profile is not None:
        profile["context_seconds"]=perf_counter()-phase_start
        if context:
            context[0].metrics=profile
    # Exact movement count for writing + readback; explicit initial positioning
    # and envelope lines are intentionally not counted as path movements.
    total=2*sum(plan[2] for plan in plans)
    done=0
    last=-1
    phase=""
    def tick(n=1):
        nonlocal done,last
        done+=n
        percent=min(99,100*done//total)
        if progress and percent!=last:
            progress(f"NC progress {percent}% | {phase} ({done:,}/{total:,} movement checks)")
            last=percent
    root=Path(tempfile.mkdtemp(prefix=".pcb-nc-preview-",dir=directory))
    final=root.with_name(root.name[1:])
    manifest=[]
    cache_plans=[]
    previous=start_xy
    source_collapsed=0
    stem=re.sub(r"[^A-Za-z0-9_-]+","_",job.project_name).strip("_")[:60] or "PCB"
    try:
        for i,(stage,p,(paths,levels,count)) in enumerate(zip(job.stages,settings,plans)):
            name=f"{stem}_{job.copper_side}_{i+1:02d}_{stage.operation}_{stage.diameter_mm:g}mm.preview.nc"
            target=root/name
            arc=context if stage.operation=="isolation" else None
            cache_start=perf_counter()
            plan=ArcPlanCache(paths,frame,stage.diameter_mm/2,arc,vectorized=proposal_vectorized) if arc else None
            if plan is not None:
                cache_plans.append(plan)
                if progress:
                    progress(f"NC compact XY cache: {plan.status}")
            cache_lookup_seconds=perf_counter()-cache_start
            phase=f"Writing stage {i+1}/{len(plans)}: {stage.operation}"
            phase_start=perf_counter()
            before=(profile["clearance_calls"],profile["clearance_seconds"]) if profile is not None else (0,0.0)
            with target.open("w",encoding="ascii",newline="\n") as stream:
                if arc:
                    _write_stage(stream,paths,levels,p,setup.safe_z_mm,frame,tick,arc=arc,radius=stage.diameter_mm/2,arc_plan=plan,vectorized=proposal_vectorized)
                else:
                    _write_stage(stream,paths,levels,p,setup.safe_z_mm,frame,tick)
            if profile is not None:
                row=dict(operation=stage.operation,cache_lookup_seconds=cache_lookup_seconds,
                         compact_cache_status=plan.status if plan is not None else "not_applicable",
                         write_seconds=perf_counter()-phase_start,
                         write_clearance_calls=profile["clearance_calls"]-before[0],
                         write_clearance_seconds=profile["clearance_seconds"]-before[1])
                before=(profile["clearance_calls"],profile["clearance_seconds"])
            phase_start=perf_counter()
            phase=f"Validating stage {i+1}/{len(plans)}: {stage.operation}"
            with target.open("r",encoding="ascii",newline="") as stream:
                check,collapsed=verify_stream_stage(stream,job,stage,p,setup,frame,previous,tick,arc=arc,
                                                       vectorized=vectorized)
            if profile is not None:
                row.update(readback_seconds=perf_counter()-phase_start,
                           readback_clearance_calls=profile["clearance_calls"]-before[0],
                           readback_clearance_seconds=profile["clearance_seconds"]-before[1])
                profile["stages"].append(row)
            restored=(check["movements"]+check.get("source_edges_in_arcs",0)-check.get("arc_commands",0)
                      +check.get("source_edges_in_merged_lines",0)-check.get("merged_line_commands",0))
            require(restored==count,"NC movement count mismatch")
            source_collapsed+=collapsed
            previous=paths[-1][-1]
            manifest.append(dict(file=name,operation=stage.operation,diameter_mm=stage.diameter_mm,
                                 settings=asdict(p),**check))
        phase_start=perf_counter()
        require(done==total,"NC progress count mismatch")
        (root/"README.txt").write_text(
            "OFFLINE VISUALIZATION ONLY. DO NOT RUN THESE FILES ON A CNC.\n" + ("Experimental G0/G1/G2/G3 moves for offline viewers only. No spindle or tool change.\n" if context else
             "Active G0/G1 moves are for offline viewers such as bCNC. No spindle or tool change.\n") +
            "Virtual tools, explicit work XY transform in manifest, no controller offset, no collision check.\n"
            "Do not combine top and bottom jobs or use the values as machining recommendations.\n",encoding="utf-8")
        (root/"manifest.json").write_text(json.dumps(dict(
            manufacturing_ready=False,format="offline-stage-nc-preview",side=job.copper_side,
            coordinate_system="work XY from canonical board XY",work_frame=asdict(frame),
            cut_direction_reversed=frame.mirror!="none",virtual_tools=True,spindle_commands=False,
            setup=asdict(setup),source_roundtrip_collapsed_moves=source_collapsed,
            diagnostics=[asdict(d) for d in job.diagnostics],stages=manifest,
            **(dict(interpolation="experimental_arcs",arc_tolerance_mm=arc_tolerance,
                    controller_validated=False,linear_compaction="exact_serialized_grid") if context else {}),
            export_mode="streaming",estimated_event_upper_bound=budget,
            stream_event_limit=MAX_STREAM_EVENTS),indent=2,allow_nan=False)+"\n",encoding="utf-8")
        require(not final.exists(),"NC destination already exists")
        rename_verified_directory(root,final)
        if profile is not None:
            profile["publish_seconds"]=perf_counter()-phase_start
            profile["total_seconds"]=perf_counter()-started
    except BaseException:
        for plan in cache_plans:
            plan.invalidate()
        shutil.rmtree(root,ignore_errors=True)
        raise
    cache_started=perf_counter()
    for plan in cache_plans:
        plan.save_verified()
    if profile is not None:
        profile["compact_cache_save_seconds"]=perf_counter()-cache_started
        for row,plan in zip((r for r in profile["stages"] if r["operation"]=="isolation"),cache_plans):
            row["compact_cache_status"]=plan.status
        profile["total_seconds"]=perf_counter()-started
    if progress:
        progress("NC progress 100% | Export written and independently verified")
    return final
