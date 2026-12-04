"""Compare old ZIP import and reviewed ZIP import on local boards; no CNC output."""
import argparse
import json
from dataclasses import replace
from pathlib import Path

from pcb_studio.infrastructure.cam.archive_inspector import (
    ACTIVE, inspect_archive, reviewed_sources, summarize_generator)
from pcb_studio.infrastructure.cam.project_file import capture_archive_sources, import_sources


def strip_plating(project):
    return replace(project,drills=tuple(replace(layer,
        drills=tuple(replace(d,plated=None) for d in layer.drills),
        slots=tuple(replace(s,plated=None) for s in layer.slots))
        for layer in project.drills))


def compare(path):
    path=Path(path)
    rows=inspect_archive(path)
    generator,version=summarize_generator(rows)
    report=dict(archive=path.name,generator=generator,version=version,
                files=[dict(name=row.name,role=row.role,detail=row.detail) for row in rows])
    if any(row.role=="unknown" for row in rows):
        raise ValueError("Archive needs manual layer assignment: "+path.name)
    sources=reviewed_sources(rows,[r.role for r in rows])
    baseline=capture_archive_sources(path)
    def identity(items):
        return sorted((s["name"],s["sha256"]) for s in items)
    if identity(sources)!=identity(baseline):
        raise AssertionError("Reviewed and legacy import selected different source bytes")
    old=import_sources(path.stem,baseline)
    new=import_sources(path.stem,sources)
    if strip_plating(old)!=strip_plating(new):
        raise AssertionError("Reviewed import changed canonical PCB geometry")
    for a,b in zip(old.drills,new.drills):
        for x,y in zip((*a.drills,*a.slots),(*b.drills,*b.slots)):
            if x.plated is not None and x.plated!=y.plated:
                raise AssertionError("Known drill plating changed")
    report.update(geometry_equal=True,source_bytes_equal=True,
                  drill_metadata_enriched=old.drills!=new.drills,
                  selected_files=len(sources),ignored_files=sum(r.role not in ACTIVE for r in rows),
                  copper_layers=len(new.copper),drills=sum(len(d.drills) for d in new.drills),
                  slots=sum(len(d.slots) for d in new.drills),
                  outline_closed=new.outline is not None,outline_gaps_mm=list(new.outline_gaps_mm),
                  manufacturing_ready=False)
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives",nargs="+",type=Path)
    args=parser.parse_args()
    for path in args.archives:
        print(json.dumps(compare(path),ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
