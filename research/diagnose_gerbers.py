"""Inspect explicitly assigned PCB source files independently, without CAM/cache.

Diagnostic only: successful individual layers do not prove board-level
alignment, completeness or manufacturing readiness. Never upload sources.
"""
import argparse
import json
import tempfile
import traceback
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
    """Diagnose ZIP layers and the same production import, locally.

    Historical function name retained for existing callers; role detection
    is CAD-independent and uses the production archive reader.
    """
    import base64
    from pcb_studio.infrastructure.cam.project_file import capture_archive_sources, import_sources
    progress=[]
    sources=capture_archive_sources(path,progress=progress.append,repair_outline=repair_outline)
    with tempfile.TemporaryDirectory(prefix="pcb-diag-") as tmp:
        roles=[]
        for i,source in enumerate(sources):
            suffix=".drl" if source["role"]=="drill" else ".gbr"
            dest=Path(tmp)/f"{i:03d}{suffix}"
            dest.write_bytes(base64.b64decode(source["base64"],validate=True))
            roles.append((source["role"],dest))
        report=inspect_sources(roles,repair_outline=repair_outline)
        for row,source in zip(report["layers"],sources):
            row["file"]=source["name"]
        try:
            project=import_sources(Path(path).stem,sources,progress=progress.append)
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
    p.add_argument("--zip",metavar="PCB_ZIP",help="Diagnose original PCB archive")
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
