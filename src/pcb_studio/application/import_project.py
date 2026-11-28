"""Assemble a read-only PCB preview through the import port."""
from pathlib import Path
from typing import Literal

from pcb_studio.domain.pcb import PCBProject
from pcb_studio.ports.pcb_import import PCBImporter


def import_project(importer: PCBImporter, name: str, *,
                   copper_files: tuple[tuple[Path, Literal["top", "bottom"]], ...],
                   drill_files: tuple[Path, ...] = (),
                   outline_file: Path | None = None, progress=None, source_label=str) -> PCBProject:
    """Return a complete preview or raise; never publish a partial project."""
    if not name.strip() or not copper_files:
        raise ValueError("Project name and at least one copper file are required")
    sides = [side for _, side in copper_files]
    if len(set(sides)) != len(sides):
        raise ValueError("Duplicate copper side")
    total=len(copper_files)+len(drill_files)+(outline_file is not None)
    done=0

    def report(path,role):
        nonlocal done
        if progress:
            progress(f"Importing {done+1}/{total} {role}: {source_label(path)}")
        done+=1

    copper=[]
    for path,side in copper_files:
        report(path,f"{side} copper")
        copper.append(importer.copper(path,side))
    drills=[]
    for path in drill_files:
        report(path,"drill")
        drills.append(importer.drills(path))
    outline=None
    if outline_file is not None:
        report(outline_file,"outline")
        outline=importer.outline(outline_file)
    if progress:
        progress(f"Imported {done}/{total} layers; validating project")
    copper,drills=tuple(copper),tuple(drills)
    return PCBProject(name, copper, drills, outline)
