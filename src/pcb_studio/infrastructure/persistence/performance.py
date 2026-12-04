"""Bounded local performance history. No source paths, project names or geometry."""
import csv
from datetime import datetime, timezone
from functools import lru_cache
from importlib.metadata import version, PackageNotFoundError
import os
from pathlib import Path
import platform
import sqlite3
from contextlib import closing

MAX_RECORDS=1000
PHASES={
    "Board and copper geometry":"geometry_s",
    "Cutout and tabs":"cutout_s",
    "Drilling paths":"drilling_s",
    "Isolation and residual coverage":"isolation_s",
    "Import cache lookup":"import_cache_s",
    "CAM cache lookup":"cam_cache_s",
    "Project cache lookup":"project_cache_s",
}
FACE_COLUMNS=("top_isolation_s","bottom_isolation_s")
COLUMNS=("utc","os","cpu","version","engine","operation","outcome",
         "cache_status","worker_s","view_update_s","total_s",
         *PHASES.values(),"isolation_paths","stages",*FACE_COLUMNS)


def history_path():
    override=os.environ.get("PCB_STUDIO_PERF_HISTORY")
    if override:
        return Path(override)
    from pcb_studio.infrastructure.cam.project_cache import configured_cache_directory
    return configured_cache_directory()/"performance.sqlite3"


@lru_cache(maxsize=1)
def system_info():
    try:
        software=version("pictronics-pcb-studio")
    except PackageNotFoundError:
        software="unknown"
    try:
        from pcb_studio.infrastructure.cam.project_cache import engine_fingerprint
        engine=engine_fingerprint()[:12]
    except Exception:
        engine="unknown"
    return dict(os=platform.system()+" "+platform.release(),
                cpu=os.environ.get("PROCESSOR_IDENTIFIER") or platform.processor() or platform.machine(),
                version=software,engine=engine)


def _connect(path):
    db=sqlite3.connect(path,timeout=0.1)
    try:
        db.execute("CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, "+
                   ",".join(name+(" REAL" if name.endswith("_s") else
                   " INTEGER" if name in ("isolation_paths","stages") else " TEXT")
                   for name in COLUMNS)+")")
        # Add only new timing columns to existing local histories. Older
        # records stay NULL rather than presenting invented face timings.
        with db:
            existing={row[1] for row in db.execute("PRAGMA table_info(runs)")}
            for name in FACE_COLUMNS:
                if name not in existing:
                    db.execute("ALTER TABLE runs ADD COLUMN "+name+" REAL")
        return db
    except Exception:
        db.close()
        raise


def record_run(**values):
    if os.environ.get("PCB_STUDIO_DISABLE_PERF_HISTORY")=="1":
        return False
    try:
        path=history_path()
        path.parent.mkdir(parents=True,exist_ok=True)
        row=dict(utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 **system_info(),**values)
        with closing(_connect(path)) as db, db:
            db.execute("INSERT INTO runs ("+",".join(COLUMNS)+") VALUES ("+
                       ",".join("?" for _ in COLUMNS)+")",
                       tuple(row.get(k) for k in COLUMNS))
            db.execute("DELETE FROM runs WHERE id NOT IN (SELECT id FROM runs ORDER BY id DESC LIMIT ?)",
                       (MAX_RECORDS,))
        return True
    except (OSError,sqlite3.Error,ValueError,TypeError):
        return False


def read_history():
    path=history_path()
    if not path.exists():
        return []
    with closing(_connect(path)) as db:
        return [dict(zip(COLUMNS,row)) for row in db.execute(
            "SELECT "+",".join(COLUMNS)+" FROM runs ORDER BY id DESC LIMIT ?",(MAX_RECORDS,))]


def export_csv(path):
    rows=read_history()
    with Path(path).open("w",encoding="utf-8-sig",newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)
