"""Assemble a read-only PCB preview through the import port."""
from pathlib import Path
from typing import Literal

from pcb_studio.domain.pcb import PCBProject
from pcb_studio.ports.pcb_import import PCBImporter, PCBImportError, OpenOutlinePreview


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

    def load(path,role,operation):
        report(path,role)
        try:
            return operation()
        except OpenOutlinePreview:
            raise
        except PCBImportError as exc:
            raise PCBImportError(f"{role} [{source_label(path)}]: {exc}") from exc

    copper=[]
    for path,side in copper_files:
        copper.append(load(path,f"{side} copper",lambda:importer.copper(path,side)))
    drills=[]
    for path in drill_files:
        drills.append(load(path,"drill",lambda:importer.drills(path)))
    outline=None
    open_paths,gaps=(),()
    if outline_file is not None:
        try:
            outline=load(outline_file,"outline",lambda:importer.outline(outline_file))
        except OpenOutlinePreview as exc:
            open_paths,gaps=exc.paths,exc.gaps_mm
    if progress:
        progress(f"Imported {done}/{total} layers; validating project")
    copper,drills=tuple(copper),tuple(drills)
    return PCBProject(name, copper, drills, outline, open_paths, gaps)
