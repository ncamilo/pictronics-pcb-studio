"""Inspect explicitly assigned PCB source files independently, without CAM/cache.

Diagnostic only: successful individual layers do not prove board-level
alignment, completeness or manufacturing readiness. Never upload sources.
"""
import argparse
import json
import tempfile
import traceback
from zipfile import ZipFile
from pathlib import Path
from time import perf_counter
from pcb_studio.infrastructure.cam.gerbonara_adapter import GerbonaraImporter
from pcb_studio.domain.pcb import outline_boards
from pcb_studio.ports.pcb_import import OpenOutlinePreview


def inspect_sources(roles, *, repair_outline=False):
    importer=GerbonaraImporter(allow_panel=True,repair_outline=repair_outline)
    rows=[]
    for role,path in roles:
        p=Path(path)
        start=perf_counter()
        row=dict(role=role,file=p.name)
        try:
            if role in ("top","bottom"):
                layer=importer.copper(p,role)
                counts=dict(polygons=len(layer.polygons),holes=sum(len(v.holes) for v in layer.polygons),
                            vertices=sum(len(v.exterior)+sum(map(len,v.holes)) for v in layer.polygons))
            elif role=="drill":
                layer=importer.drills(p)
                counts=dict(drills=len(layer.drills),slots=len(layer.slots))
            elif role=="outline":
                layer=importer.outline(p)
                boards=outline_boards(layer)
                counts=dict(boards=len(boards),holes=sum(len(b.holes) for b in boards),
                            repair_gaps_mm=list(getattr(layer,"repair_gaps_mm",())))
            else:
                raise ValueError("Unknown source role")
            row.update(status="ok",counts=counts)
        except OpenOutlinePreview as exc:
            row.update(status="open_outline",gaps_mm=exc.gaps_mm,
                       counts=dict(open_paths=len(exc.paths)),error=str(exc))
        except Exception as exc:
            row.update(status="failed",error_type=type(exc).__name__,error=str(exc),
                       traceback=traceback.format_exc())
        row["seconds"]=perf_counter()-start
        rows.append(row)
    return dict(manufacturing_ready=False,layers=rows,
                all_layers_ok=bool(rows) and all(r["status"]=="ok" for r in rows))


def inspect_easyeda_zip(path, *, repair_outline=False):
    """Diagnose an actual EasyEDA ZIP without publishing its contents.

    Extract selected members into numbered temporary files only, never
    archive paths. Reject ambiguous roles and oversized source data.
    Test independent layers AND the production capture/import/cache path.
    """
    from pcb_studio.infrastructure.cam.project_file import MAX_FILE, MAX_PROJECT
    from pcb_studio.presentation.offline_tasks import import_inputs
    names={"gerber_toplayer.gtl":"top","gerber_bottomlayer.gbl":"bottom",
           "gerber_boardoutlinelayer.gko":"outline"}
    with ZipFile(path) as archive,tempfile.TemporaryDirectory(prefix="pcb-diag-") as tmp:
        roles=[]
        seen=set()
        total=0
        for i,member in enumerate(archive.infolist()):
            basename=member.filename.replace(chr(92),"/").rsplit("/",1)[-1]
            lower=basename.lower()
            role=names.get(lower,"drill" if lower.startswith("drill_") and lower.endswith(".drl") else None)
            if member.is_dir() or role is None:
                continue
            if lower in seen or (role!="drill" and any(r==role for r,_ in roles)):
                raise ValueError("Ambiguous EasyEDA ZIP member: "+basename)
            seen.add(lower)
            total+=member.file_size
            if member.file_size>MAX_FILE or total>MAX_PROJECT//2 or len(roles)>=128:
                raise ValueError("ZIP exceeds source budget")
            # Use a numeric directory so capture_sources retains the actual basename.
            dest=Path(tmp)/str(i)/basename
            dest.parent.mkdir()
            dest.write_bytes(archive.read(member))
            roles.append((role,dest))
        if not any(role in ("top","bottom") for role,_ in roles):
            raise ValueError("No recognized EasyEDA copper layer in ZIP")
        report=inspect_sources(roles,repair_outline=repair_outline)
        settings={role:str(p) for role,p in roles if role!="drill"}
        settings["drills"]=tuple(str(p) for role,p in roles if role=="drill")
        progress=[]
        try:
            project,sources=import_inputs(progress.append,name=Path(path).stem,
                                          repair_outline=repair_outline,**settings)
            report["project"]=dict(status="ok",copper_layers=len(project.copper),
                drills=sum(len(v.drills) for v in project.drills),
                slots=sum(len(v.slots) for v in project.drills),
                outline_closed=project.outline is not None,
                open_outline_paths=len(project.open_outline_paths),
                gaps_mm=list(project.outline_gaps_mm or getattr(project.outline,"repair_gaps_mm",())),
                manufacturing_ready=False)
        except Exception as exc:
            report["project"]=dict(status="failed",error_type=type(exc).__name__,
                                   error=str(exc),traceback=traceback.format_exc())
        report["progress"]=progress
        report["archive"]=Path(path).name
        report["repair_outline"]=repair_outline
        return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for role in ("top","bottom","outline","drill"):
        p.add_argument("--"+role,action="append",default=[],metavar="FILE")
    p.add_argument("--zip",metavar="EASYEDA_ZIP",help="Diagnose original EasyEDA archive")
    p.add_argument("--repair-outline",action="store_true",help="Explicitly approve bounded offline outline correction")
    p.add_argument("--output",default="gerber-diagnostic.json")
    args=p.parse_args()
    roles=[(role,path) for role in ("top","bottom","outline","drill") for path in getattr(args,role)]
    if args.zip and roles:
        p.error("Use either --zip or explicit source roles")
    if not roles and not args.zip:
        p.error("Assign at least one source file by role or --zip")
    if args.zip:
        report=inspect_easyeda_zip(args.zip,repair_outline=args.repair_outline)
    else:
        report=inspect_sources(roles,repair_outline=args.repair_outline)
    Path(args.output).write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report,indent=2))
    return 0 if (report.get("project",{}).get("status")=="ok" if args.zip else report["all_layers_ok"]) else 1


if __name__=="__main__":
    raise SystemExit(main())
