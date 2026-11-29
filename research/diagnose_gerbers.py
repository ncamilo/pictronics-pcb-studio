"""Inspect explicitly assigned PCB source files independently, without CAM/cache.

Diagnostic only: successful individual layers do not prove board-level
alignment, completeness or manufacturing readiness. Never upload sources.
"""
import argparse
import json
from pathlib import Path
from time import perf_counter
from pcb_studio.infrastructure.cam.gerbonara_adapter import GerbonaraImporter
from pcb_studio.domain.pcb import outline_boards


def inspect_sources(roles):
    importer=GerbonaraImporter(allow_panel=True)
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
                counts=dict(boards=len(boards),holes=sum(len(b.holes) for b in boards))
            else:
                raise ValueError("Unknown source role")
            row.update(status="ok",counts=counts)
        except Exception as exc:
            row.update(status="failed",error_type=type(exc).__name__,error=str(exc))
        row["seconds"]=perf_counter()-start
        rows.append(row)
    return dict(manufacturing_ready=False,layers=rows,
                all_layers_ok=bool(rows) and all(r["status"]=="ok" for r in rows))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for role in ("top","bottom","outline","drill"):
        p.add_argument("--"+role,action="append",default=[],metavar="FILE")
    p.add_argument("--output",default="gerber-diagnostic.json")
    args=p.parse_args()
    roles=[(role,path) for role in ("top","bottom","outline","drill") for path in getattr(args,role)]
    if not roles:
        p.error("Assign at least one source file by role")
    report=inspect_sources(roles)
    Path(args.output).write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report,indent=2))
    return 0 if report["all_layers_ok"] else 1


if __name__=="__main__":
    raise SystemExit(main())
