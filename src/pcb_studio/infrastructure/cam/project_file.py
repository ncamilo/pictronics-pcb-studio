"""Versioned portable project file with embedded source bytes."""
import base64
from dataclasses import asdict, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from time import perf_counter

from pcb_studio.application.import_project import import_project
from pcb_studio.domain.work_frame import WorkFrame, RegistrationSettings
from pcb_studio.domain.pcb import PanelOutline
from pcb_studio.domain.depth import DepthSetup, validate_depth
from pcb_studio.domain.tools import ProcessSettings
from pcb_studio.infrastructure.cam.drill_metadata import declared_plating
from pcb_studio.infrastructure.cam.gerbonara_adapter import GerbonaraImporter
from pcb_studio.infrastructure.cam.geometry_job import plan_geometry_job, describe_geometry_job
from pcb_studio.infrastructure.cam.job_preview import JobDiagnostic
from pcb_studio.infrastructure.cam.project_cache import cache_key,read_cache,write_cache,cache_directory

MAX_FILE=32*1024*1024
MAX_PROJECT=128*1024*1024
DRILL_ROLES=("drill","drill_pth","drill_npth")


def capture_sources(top="",bottom="",outline="",drills=(),*,progress=None,repair_outline=False):
    if type(repair_outline) is not bool or (repair_outline and not outline):
        raise ValueError("Explicit outline file required for repair")
    roles=[(role,path) for role,path in (("top",top),("bottom",bottom),("outline",outline)) if path]
    roles.extend(("drill",path) for path in drills)
    if len({Path(path).resolve() for _,path in roles})!=len(roles):
        raise ValueError("A file cannot be assigned more than once")
    sources=[]
    total=0
    for i,(role,path) in enumerate(roles,1):
        p=Path(path)
        if progress:
            progress(f'Reading source {i}/{len(roles)}: {p.name}')
        if p.stat().st_size>MAX_FILE:
            raise ValueError("Source file too large")
        data=p.read_bytes()
        total+=len(data)
        if len(data)>MAX_FILE or total>MAX_PROJECT//2:
            raise ValueError("Embedded sources exceed project budget")
        sources.append({"role":role,"name":p.name,"sha256":sha256(data).hexdigest(),
                        "base64":base64.b64encode(data).decode("ascii")})
        if role=="outline" and repair_outline:
            sources[-1]["repair_outline"]=True
    return sources


def _archive_role(label,data):
    """Use explicit FileFunction first and conventional names as a fallback.

    Return 'auxiliary' only for recognized non-machining layers. Unknown
    Gerber-like files require explicit role assignment instead of guessing.
    """
    import re
    name=label.lower()
    suffix=Path(name).suffix
    stem=Path(name).stem
    named=None
    if suffix==".gtl" or re.search(r"(?:^|[-_])f_cu$",stem):
        named="top"
    elif suffix==".gbl" or re.search(r"(?:^|[-_])b_cu$",stem):
        named="bottom"
    elif suffix==".gko" or re.search(r"(?:^|[-_])edge_cuts$",stem):
        named="outline"
    elif suffix in (".drl",".xln",".exc"):
        named="drill"
    elif (suffix in (".gto",".gbo",".gts",".gbs",".gtp",".gbp",".gdl",".gme")
          or re.search(r"(?:^|[-_])(?:[fb]_(?:mask|silks|paste|fab|crtyd)|(?:dwgs|cmts|eco[12])_user)$",stem)):
        named="auxiliary"
    try:
        source=data.decode("utf-8-sig")
    except UnicodeError:
        if named and named!="auxiliary" or suffix in (".gbr",".ger",".gml"):
            raise ValueError("Unreadable CAD source: "+label)
        return None
    explicit=set()
    for fields in re.findall(r"TF\.FileFunction,([^*\r\n%]+)",source):
        parts=[p.strip().lower() for p in fields.split(",")]
        kind=parts[0]
        if kind=="copper":
            if len(parts)>=3 and parts[2] in ("top","bot","bottom"):
                explicit.add("top" if parts[2]=="top" else "bottom")
            else:
                explicit.add("unsupported")
        elif kind=="profile":
            explicit.add("outline")
        elif kind in ("plated","nonplated"):
            explicit.add("drill")
        elif kind in ("soldermask","legend","paste","fabricationdrawing","assemblydrawing",
                      "component","other","drawing","keepout"):
            explicit.add("auxiliary")
        else:
            explicit.add("unsupported")
    if len(explicit)>1:
        raise ValueError("Conflicting FileFunction attributes: "+label)
    role=next(iter(explicit),None)
    if role and named and role!=named:
        raise ValueError("FileFunction conflicts with filename: "+label)
    role=role or named
    if role=="unsupported":
        raise ValueError("Unsupported layer; use explicit file selection: "+label)
    if role is None and source.lstrip().startswith("M48"):
        role="drill"
    if role is None and (suffix in (".gbr",".ger",".gml") or
                         re.search(r"%FS[LT]?[AI]X",source)):
        raise ValueError("Cannot determine layer role; use explicit file selection: "+label)
    return role


def capture_archive_sources(path, *, progress=None, repair_outline=False):
    """Read bounded archive members directly into portable source records.

    No extraction into filesystem paths, no CAD vendor selection. The
    ordinary importer remains responsible for syntax and geometry validation.
    """
    from zipfile import ZipFile
    if type(repair_outline) is not bool:
        raise ValueError("Invalid outline correction approval")
    sources=[]
    seen=set()
    total=0
    read_total=0
    with ZipFile(path) as archive:
        members=archive.infolist()
        if len(members)>512:
            raise ValueError("Too many archive members")
        for i,member in enumerate(members,1):
            if member.is_dir():
                continue
            label=member.filename.replace(chr(92),"/").rsplit("/",1)[-1]
            if not label or len(label)>512 or label in (".",".."):
                raise ValueError("Invalid archive member name")
            # Ignore unrelated binary/readme files; inspect textual CAD
            # candidates, including X2 files with unconventional extensions.
            suffix=Path(label).suffix.lower()
            if suffix in (".png",".jpg",".jpeg",".gif",".pdf",".step",".stp",".3d",".zip"):
                continue
            if member.file_size>MAX_FILE or read_total+member.file_size>MAX_PROJECT//2:
                raise ValueError("Archive exceeds source budget")
            if progress:
                progress(f"Detecting archive layer {i}/{len(members)}: {label}")
            with archive.open(member) as stream:
                data=stream.read(MAX_FILE+1)
            read_total+=len(data)
            if len(data)>MAX_FILE or read_total>MAX_PROJECT//2:
                raise ValueError("Archive exceeds source budget")
            role=_archive_role(label,data)
            if role in (None,"auxiliary"):
                continue
            if label.lower() in seen or (role!="drill" and any(s["role"]==role for s in sources)):
                raise ValueError("Ambiguous archive layer: "+label)
            seen.add(label.lower())
            total+=len(data)
            if len(sources)>=128 or total>MAX_PROJECT//2:
                raise ValueError("Archive exceeds project source budget")
            row={"role":role,"name":label,"sha256":sha256(data).hexdigest(),
                 "base64":base64.b64encode(data).decode("ascii")}
            if role=="outline" and repair_outline:
                row["repair_outline"]=True
            sources.append(row)
    if not any(s["role"] in ("top","bottom") for s in sources):
        raise ValueError("No recognized copper layer in archive; use explicit file selection")
    if repair_outline and not any(s["role"]=="outline" for s in sources):
        raise ValueError("Explicit outline file required for repair")
    order={"top":0,"bottom":1,"outline":2,"drill":3}
    return sorted(sources,key=lambda s:(order[s["role"]],s["name"].lower()))


def verify_sources(name,sources,*,progress=None):
    """Check authoritative embedded bytes even on a cache hit."""
    if not isinstance(name,str) or not name.strip() or not isinstance(sources,list):
        raise ValueError("Invalid project source metadata")
    if len(sources)>128:
        raise ValueError("Too many source files")
    total=0
    roles=[]
    verified=[]
    for i,item in enumerate(sources):
        if progress:
            progress(f'Checking embedded source {i+1}/{len(sources)}')
        role=item["role"]
        if "repair_outline" in item and (role!="outline" or type(item["repair_outline"]) is not bool):
            raise ValueError("Invalid outline correction approval")
        label=item["name"]
        if (role not in ("top","bottom","outline",*DRILL_ROLES) or not isinstance(label,str)
                or not label or len(label)>512 or "/" in label or chr(92) in label):
            raise ValueError("Invalid embedded source role or name")
        if role not in DRILL_ROLES and role in roles:
            raise ValueError("Duplicate source role")
        roles.append(role)
        encoded=item["base64"]
        if not isinstance(encoded,str) or len(encoded)>4*((MAX_FILE+2)//3):
            raise ValueError("Invalid embedded source size")
        data=base64.b64decode(encoded,validate=True)
        total+=len(data)
        if len(data)>MAX_FILE or total>MAX_PROJECT//2 or sha256(data).hexdigest()!=item["sha256"]:
            raise ValueError("Source checksum or size mismatch")
        if role in ("drill_pth","drill_npth"):
            explicit=declared_plating(data)
            if explicit and explicit!={role=="drill_pth"}:
                raise ValueError("Drill plating conflicts with source metadata: "+label)
        verified.append((role,label,data))
    if not any(role in ("top","bottom") for role in roles):
        raise ValueError("At least one copper file required")
    return verified


def import_sources(name,sources,*,progress=None):
    verified=verify_sources(name,sources,progress=progress)
    return _import_with_cache(name,sources,verified,progress=progress)


def _import_with_cache(name,sources,verified,*,progress=None):
    """Reuse canonical imported geometry independently of CAM settings."""
    key=None
    if cache_directory() is not None:
        try:
            if progress:
                progress("Checking local import cache")
            key=cache_key(name,sources,None)
            tick=perf_counter()
            cached=read_cache(key)
            if progress:
                progress(f"Import cache lookup: {perf_counter()-tick:.6f} s")
            if cached is not None:
                project,job=cached
                if project.name==name and job is None:
                    if progress:
                        progress("Local import cache hit — restoring geometry")
                    return project
        except (OSError,ValueError,TypeError,KeyError):
            pass
    if progress:
        progress("Import cache miss — processing source geometry" if key is not None else
                 "Import cache unavailable — processing source geometry")
    project=_import_verified(name,verified,progress=progress,
        repair_outline=any(s["role"]=="outline" and s.get("repair_outline",False) for s in sources))
    if key is not None:
        write_cache(key,project,None)
    return project


def _import_verified(name,verified,*,progress=None,repair_outline=False):
    with tempfile.TemporaryDirectory(prefix="pcb-project-") as directory:
        copper,drills,outline=[],[],None
        labels={}
        plating={}
        for i,(role,label,data) in enumerate(verified):
            suffix=".drl" if role in DRILL_ROLES else ".gbr"
            path=Path(directory)/f"{i:03d}{suffix}"
            path.write_bytes(data)
            labels[str(path)]=label
            if role in ("top","bottom"):
                copper.append((path,role))
            elif role in DRILL_ROLES:
                drills.append(path)
                if role!="drill":
                    plating[str(path)]=role=="drill_pth"
            else:
                outline=path
        project=import_project(GerbonaraImporter(allow_panel=True,repair_outline=repair_outline),name,copper_files=tuple(copper),
                               drill_files=tuple(drills),outline_file=outline,progress=progress,
                               source_label=lambda path:labels[str(path)])
        def assign_plating(layer):
            if layer.source not in plating:
                return layer
            selected=plating[layer.source]
            features=(*layer.drills,*layer.slots)
            if any(f.plated is not None and f.plated!=selected for f in features):
                raise ValueError("Drill plating conflicts with source metadata: "+labels[layer.source])
            return replace(layer,drills=tuple(replace(f,plated=selected) for f in layer.drills),
                           slots=tuple(replace(f,plated=selected) for f in layer.slots))
        profile=project.outline
        if isinstance(profile, PanelOutline):
            label=labels[profile.source]
            profile=replace(profile,source=label,boards=tuple(replace(b,source=label) for b in profile.boards))
        elif profile is not None:
            profile=replace(profile,source=labels[profile.source])
        return replace(project,
            copper=tuple(replace(layer,source=labels[layer.source]) for layer in project.copper),
            drills=tuple(replace(assign_plating(layer),source=labels[layer.source]) for layer in project.drills),
            outline=profile)


def cam_settings(data):
    if data is None:
        return None
    s=data["settings"]
    settings=dict(side=data["side"],diameter=s["effective_isolation_diameter_mm"],
                target=s["target_width_mm"],passes=s["passes"],overlap=s["overlap"],
                cutter=s["cutout_diameter_mm"],stock_margin=s["stock_margin_mm"],
                tab_anchors=tuple(tuple(xy) for xy in s["tab_anchors"]),tab_width=s["tab_width_mm"])
    if s.get("isolation_mode","legacy")!="legacy":
        settings["isolation_mode"]=s["isolation_mode"]
    return settings


def _cacheable_job(job):
    return job is None or (any(s.operation=="isolation" and s.feature_count>0
                               for s in job.stages) and not any(d.code in (
        "isolation_pass_rejected","isolation_tool_rejected","no_isolation_paths")
        for d in job.diagnostics))


def plan_cached_cam(project,sources,*,side,diameter,target,passes,overlap,cutter,
                    stock_margin,tab_anchors=(),tab_width=2.0,isolation_mode="legacy",progress=None,
                    residual_workers=1):
    """Worker-safe direct CAM cache; source-backed projects only.

    Return geometry, job, status and elapsed worker seconds. Saving an
    archive is independent of caching. In-memory projects without original
    sources still use the ordinary planner. Worker count is runtime-only,
    not a cache key or saved geometry setting.
    """
    if type(residual_workers) is not int or not 1<=residual_workers<=8:
        raise ValueError("Expected 1-8 residual workers")
    if residual_workers>1 and isolation_mode!="fixed":
        raise ValueError("Parallel residual CAM requires fixed isolation mode")
    started=perf_counter()
    settings=dict(side=side,diameter=diameter,target=target,passes=passes,
                  overlap=overlap,cutter=cutter,stock_margin=stock_margin,
                  tab_anchors=tuple(tuple(xy) for xy in tab_anchors),tab_width=tab_width)
    if isolation_mode!="legacy":
        settings["isolation_mode"]=isolation_mode
    key=None
    status="Cache unavailable"
    if sources and cache_directory() is not None:
        verify_sources(project.name,sources,progress=progress)
        try:
            if progress:
                progress("Checking local CAM cache")
            key=cache_key(project.name,sources,settings)
            tick=perf_counter()
            cached=read_cache(key)
            if progress:
                progress(f"CAM cache lookup: {perf_counter()-tick:.6f} s")
            if cached is not None:
                cached_project,job=cached
                if cached_project==project and job is not None and _cacheable_job(job):
                    cam=describe_geometry_job(project,job,**settings)
                    if progress:
                        progress("Local CAM cache hit — restoring toolpaths")
                    return cam,job,"CAM cache hit",perf_counter()-started
        except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError):
            pass
        status="CAM cache miss"
    if progress:
        progress(f"Calculating CAM with {residual_workers} residual worker(s)")
    runtime={"residual_workers":residual_workers} if residual_workers!=1 else {}
    cam,job=plan_geometry_job(project,progress=progress,**settings,**runtime)
    if key is not None and _cacheable_job(job):
        # Confirm that the in-memory project still corresponds to the source
        # identity before storing it under that identity. Usually import
        # already seeded this geometry record; if missing, fail closed.
        try:
            imported=read_cache(cache_key(project.name,sources,None))
            if imported is not None and imported==(project,None):
                if progress:
                    progress("Saving local CAM cache")
                status="CAM cache saved" if write_cache(key,project,job) else "CAM cache not saved"
            else:
                status="CAM cache not saved (source geometry unavailable)"
        except (OSError,ValueError,TypeError,KeyError):
            status="CAM cache not saved"
    elif key is not None:
        status="CAM cache skipped (incomplete isolation)"
    return cam,job,status,perf_counter()-started


def save_project(path,project,sources,frame,cam,nc,*,job=None,progress=None,registration=None,double_cam_settings=None):
    path=Path(path)
    if not path.name.lower().endswith(".pcbstudio.json"):
        raise ValueError("Use .pcbstudio.json")
    if not sources:
        raise ValueError("No embedded source files")
    record={"format":"pictronics-pcb-studio","schema_version":1,
            "manufacturing_ready":False,"name":project.name,"sources":sources,
            "work_frame":asdict(frame),"cam":cam_settings(cam),
            "nc":None if nc is None else {"setup":asdict(nc[0]),
                         "settings":[asdict(p) for p in nc[1]],
                         "stages":None if job is None else [[s.operation,s.diameter_mm] for s in job.stages]}}
    if registration is not None:
        registration.for_project(project)
        record["schema_version"]=2
        record["registration"]=asdict(registration)
    if double_cam_settings is not None:
        if registration is None:
            raise ValueError("Double CAM recipe requires registration")
        from pcb_studio.infrastructure.cam.double_side_cache import DoubleCamSettings
        if not isinstance(double_cam_settings,DoubleCamSettings):
            raise ValueError("Invalid double CAM recipe")
        record["schema_version"]=3
        record["double_cam"]=asdict(double_cam_settings)
    verify_sources(project.name,sources,progress=progress)
    payload=json.dumps(record,allow_nan=False,indent=2).encode("utf-8")
    if len(payload)>MAX_PROJECT:
        raise ValueError("Project archive too large")
    fd,temp=tempfile.mkstemp(prefix=".pcb-save-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    # Cache is optional: inability to write it never invalidates a saved project.
    if cache_directory() is not None and (cam is None or job is not None) and _cacheable_job(job):
        if progress:
            progress("Preparing local project cache")
        try:
            if cam is None or describe_geometry_job(project,job,**record["cam"])==cam:
                write_cache(cache_key(project.name,sources,record["cam"]),project,job if cam else None)
        except (OSError,ValueError,TypeError,KeyError,IndexError):
            pass


def load_project(path,*,progress=None,with_cache_status=False,with_registration=False,with_double_cam=False):
    if progress:
        progress('Reading project archive')
    path=Path(path)
    if path.stat().st_size>MAX_PROJECT:
        raise ValueError("Project archive too large")
    d=json.loads(path.read_text(encoding="utf-8"))
    if (d["format"]!="pictronics-pcb-studio" or type(d["schema_version"]) is not int
            or d["schema_version"] not in (1,2,3) or d["manufacturing_ready"] is not False):
        raise ValueError("Unsupported project format/version")
    registration=None
    if d["schema_version"] in (2,3):
        registration=RegistrationSettings.from_record(d.get("registration"))
    elif "registration" in d:
        raise ValueError("Registration requires project schema 2")
    double_settings=None
    if d["schema_version"]==3:
        from pcb_studio.infrastructure.cam.double_side_cache import DoubleCamSettings
        double_settings=DoubleCamSettings.from_record(d.get("double_cam"))
    elif "double_cam" in d:
        raise ValueError("Double CAM requires project schema 3")
    verified=verify_sources(d["name"],d["sources"],progress=progress)
    frame=WorkFrame(tuple(d["work_frame"]["origin"]),d["work_frame"]["mirror"])
    settings=None
    if d["cam"] is not None:
        settings=dict(d["cam"])
        settings["tab_anchors"]=tuple(tuple(xy) for xy in settings["tab_anchors"])
    key=None
    cached=None
    if cache_directory() is not None:
        if progress:
            progress("Checking local geometry and CAM cache")
        try:
            key=cache_key(d["name"],d["sources"],settings)
            tick=perf_counter()
            cached=read_cache(key)
            if progress:
                progress(f"Project cache lookup: {perf_counter()-tick:.6f} s")
        except (OSError,ValueError,TypeError,KeyError):
            pass
    cam,job,nc=None,None,None
    hit=False
    if cached is not None:
        try:
            project,job=cached
            if not _cacheable_job(job):
                raise ValueError("Incomplete cached CAM")
            if project.name!=d["name"] or (job is None)!=(settings is None):
                raise ValueError("Cache identity mismatch")
            if job is not None:
                cam=describe_geometry_job(project,job,**settings)
            hit=True
        except (ValueError,TypeError,KeyError,IndexError,AttributeError):
            cam,job=None,None
    if hit:
        if progress:
            progress("Local cache hit — restoring geometry and CAM")
    else:
        if progress:
            progress("Cache miss — importing original geometry" if key is not None else
                     "Project cache unavailable — importing original geometry")
        project=_import_with_cache(d["name"],d["sources"],verified,progress=progress)
        if settings is not None:
            cam,job=plan_geometry_job(project,progress=progress,**settings)
        if key is not None and _cacheable_job(job):
            if progress:
                progress("Updating local project cache")
            write_cache(key,project,job)
    if registration is not None:
        registration.for_project(project)
    if d["nc"] is not None:
        if progress:
            progress("Checking saved NC settings")
        setup=DepthSetup(**d["nc"]["setup"])
        params=tuple(ProcessSettings(**p) for p in d["nc"]["settings"])
        if job is None:
            raise ValueError("NC settings without CAM")
        identity=[[s.operation,s.diameter_mm] for s in job.stages]
        saved_identity=d["nc"].get("stages")
        if (not _cacheable_job(job) or len(params)!=len(job.stages)
                or (saved_identity is not None and saved_identity!=identity)):
            # A revised planner can restore stages missing in legacy archives.
            # Never shift saved machining settings onto a different tool.
            detail="Saved NC settings discarded: CAM stages changed or isolation rejected; review all NC settings"
            if progress:
                progress(detail)
            job=replace(job,diagnostics=job.diagnostics+(JobDiagnostic("saved_nc_settings_discarded",detail),))
            cam=describe_geometry_job(project,job,**settings)
        else:
            for s,p in zip(job.stages,params):
                validate_depth(s.operation,p.depth_mm,setup)
                if (p.feed_xy_mm_min is None)!=(s.operation=="drill"):
                    raise ValueError("NC feed does not match operation")
            nc=(setup,params)
    result=(project,d["sources"],frame,cam,job,nc)
    if with_cache_status:
        result=(*result,hit)
    if with_registration:
        result=(*result,registration)
    if with_double_cam:
        double_job=None
        if double_settings is not None:
            from pcb_studio.infrastructure.cam.double_side_cache import plan_cached_double_cam
            double_job,_,_=plan_cached_double_cam(project,d["sources"],registration,double_settings,progress=progress)
        result=(*result,double_settings,double_job)
    return result
