"""Phase 0 read-only offline cross-revision comparison (Python 3.11+).

Run with the same virtual environment for two clean, pinned worktrees.
Private inputs and all NC previews remain local; only hashes and metrics are reported.
No CNC connection, no source modifications, no production cache access.
"""
from __future__ import annotations

import argparse
from dataclasses import fields, is_dataclass
from hashlib import sha256
from importlib.metadata import version
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any
from zipfile import ZipFile

BASELINE = "a1ea7af3d78f9b499da191881b176b0ed56d13f7"
CANDIDATE = "73a4b9e2917423ee52b935e8c64dc55a99717077"
LOG = logging.getLogger("phase0")


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def check_checkout(root: Path, expected: str) -> None:
    if git(root, "rev-parse", "HEAD") != expected:
        raise ValueError(f"Unexpected HEAD in {root}; expected {expected}")
    if git(root, "status", "--porcelain", "--untracked-files=no"):
        raise ValueError(f"Tracked changes in {root}; use a clean worktree")


def file_digest(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def model_default(value: Any) -> dict[str, Any]:
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: getattr(value, field.name) for field in fields(value)}
    raise TypeError(f"Unsupported model: {type(value).__name__}")


def model_digest(value: Any) -> str:
    encoder = json.JSONEncoder(default=model_default, sort_keys=True,
                               separators=(",", ":"), allow_nan=False)
    digest = sha256()
    for part in encoder.iterencode(value):
        digest.update(part.encode("utf-8"))
    return digest.hexdigest()


def use_checkout(root: Path, cache: Path) -> None:
    os.environ["PCB_STUDIO_DISABLE_CACHE"] = "1"
    os.environ["PCB_STUDIO_CACHE_DIR"] = str(cache)
    sys.path[:0] = [str(root / "src"), str(root / "research")]
    import pcb_studio.infrastructure.cam.project_file as pf
    if not Path(pf.__file__).resolve().is_relative_to((root / "src").resolve()):
        raise RuntimeError("Imported pcb_studio from the wrong checkout")


def fixture_archives(root: Path, output: Path) -> list[str]:
    from pcb_studio.domain.work_frame import RegistrationSettings, WorkFrame
    from pcb_studio.infrastructure.cam import project_file as pf
    from pcb_studio.infrastructure.cam.cutout_preview import Tab
    from pcb_studio.infrastructure.cam.double_side_cache import DoubleCamSettings
    from pcb_studio.infrastructure.cam.geometry_job import plan_geometry_job
    from pcb_studio.infrastructure.cam.multi_tool_preview import ToolSpec

    fixture = root / "examples" / "synthetic_board"
    top = output / "top.gbr"
    shutil.copyfile(fixture / "bottom.gbr", top)
    sources = pf.capture_sources(top=str(top), bottom=str(fixture / "bottom.gbr"),
                                 outline=str(fixture / "outline.gbr"),
                                 drills=(str(fixture / "drills.drl"),))
    project = pf.import_sources("Phase 0 synthetic PCB", sources)
    anchors = ((15., 0.), (30., 10.), (15., 20.), (0., 10.))
    cam, job = plan_geometry_job(
        project, side="bottom", diameter=.15, target=.15, passes=1, overlap=.2,
        cutter=1., stock_margin=3., tab_anchors=anchors, tab_width=2.,
        isolation_mode="fixed",
    )
    registration = RegistrationSettings((10.,) * 4, "x", 3., 1.)
    recipe = DoubleCamSettings((ToolSpec(.4),), (ToolSpec(.3),), .4, .3, 1.,
                               tuple(Tab(p, 2.) for p in anchors))
    paths = []
    for schema in (1, 2, 3):
        path = output / f"synthetic-v{schema}.pcbstudio.json"
        pf.save_project(path, project, sources, WorkFrame(), cam, None, job=job,
                        registration=registration if schema >= 2 else None,
                        double_cam_settings=recipe if schema == 3 else None)
        paths.append(str(path))
    return paths


def extract_project(path: Path, temporary: Path) -> Path:
    if path.name.lower().endswith(".pcbstudio.json"):
        return path
    if path.suffix.lower() != ".zip":
        raise ValueError("Expected .pcbstudio.json or ZIP containing a saved project")
    with ZipFile(path) as archive:
        members = [m for m in archive.infolist() if not m.is_dir()
                   and m.filename.lower().endswith(".pcbstudio.json")]
        if len(members) != 1 or members[0].file_size > 128 * 1024 * 1024:
            raise ValueError("ZIP must contain exactly one supported saved project")
        out = temporary / "embedded.pcbstudio.json"
        with archive.open(members[0]) as source, out.open("xb") as destination:
            shutil.copyfileobj(source, destination)
    return out


def export_hashes(folder: Path) -> dict[str, str]:
    files = {p.relative_to(folder).as_posix(): file_digest(p)
             for p in sorted(folder.rglob("*")) if p.is_file()}
    if not any(name.endswith(".nc") for name in files):
        raise ValueError("No NC payload generated")
    return files


def inspect_project(path: Path, temporary: Path) -> dict[str, Any]:
    from benchmark_project import _default_process
    from pcb_studio.domain.depth import DepthSetup
    from pcb_studio.infrastructure.cam import project_file as pf
    from pcb_studio.infrastructure.cam.double_side_nc import export_double_side_nc, face_jobs
    from pcb_studio.infrastructure.cam.nc_stream import export_stream

    saved = extract_project(path, temporary)
    if saved.stat().st_size > pf.MAX_PROJECT:
        raise ValueError("Project exceeds size limit")
    record = json.loads(saved.read_text(encoding="utf-8"))
    project, sources, frame, cam, job, nc, registration, recipe, dual = pf.load_project(
        saved, with_registration=True, with_double_cam=True,
    )
    result = {
        "schema": record["schema_version"], "archive_sha256": file_digest(saved),
        "project_sha256": model_digest(project), "frame_sha256": model_digest(frame),
        "registration_sha256": model_digest(registration),
        "double_recipe_sha256": model_digest(recipe),
        "saved_nc_settings_sha256": model_digest(nc),
        "cam_sha256": model_digest(cam), "job_sha256": model_digest(job),
        "double_job_sha256": model_digest(dual), "source_count": len(sources),
    }
    # Preserve the existing recipe/default sequential path. Export for visualization only.
    if job is not None:
        result["single_metrics"] = {
            "stages": [(s.operation, s.feature_count, s.cutting_xy_mm) for s in job.stages],
            "residual_mm2": job.isolation.residual_mm2,
            "diagnostics": [d.code for d in job.diagnostics],
        }
        setup, settings = nc if nc is not None else (DepthSetup(1.6, 3, .1),
                                                    _default_process(job))
        try:
            folder = export_stream(temporary, job, setup, settings,
                                   start_xy=tuple(cam["stock_bounds"][:2]), frame=frame)
            result["single_nc"] = export_hashes(folder)
        except (ValueError, OSError) as exc:
            result["single_nc_error"] = str(exc)
    if dual is not None:
        result["double_metrics"] = {
            "isolation_complete": dual.isolation_complete,
            "diagnostics": [(side, d.code) for side, d in dual.diagnostics],
        }
        try:
            top, bottom = face_jobs(dual)
            setup = DepthSetup(1.6, 3, .1)
            folder = export_double_side_nc(temporary, dual, setup, _default_process(top),
                                           setup, _default_process(bottom))
            result["double_nc"] = export_hashes(folder)
        except (ValueError, OSError) as exc:
            result["double_nc_error"] = str(exc)
    result["has_cam"] = job is not None or dual is not None
    result["manufacturing_ready"] = False
    return result


def worker(mode: str, root: Path, path: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="phase0-worker-") as temp:
        temporary = Path(temp)
        use_checkout(root, temporary / "cache")
        if mode == "fixtures":
            result = fixture_archives(root, path)
        else:
            result = {"versions": {n: version(n) for n in ("gerbonara", "numpy", "shapely")},
                      "python": sys.version, "comparison": inspect_project(path, temporary)}
        print(json.dumps(result, allow_nan=False))


def run_worker(mode: str, root: Path, path: Path) -> Any:
    command = [sys.executable, "-I", "-B", str(Path(__file__).resolve()),
               "--worker", mode, str(root), str(path)]
    return json.loads(subprocess.check_output(command, text=True, encoding="utf-8"))


def compare(main: Path, feature: Path, inputs: list[Path], output: Path) -> bool:
    check_checkout(main, BASELINE)
    check_checkout(feature, CANDIDATE)
    if output.exists():
        raise FileExistsError(f"Choose a new report: {output}")
    rows = []
    with tempfile.TemporaryDirectory(prefix="phase0-fixtures-") as temp:
        generated = run_worker("fixtures", main, Path(temp))
        for path in [*(Path(p) for p in generated), *inputs]:
            LOG.info("Comparing %s", path.name)
            row: dict[str, Any] = {"input": path.name}
            try:
                a, b = (run_worker("inspect", root, path) for root in (main, feature))
                x, y = a["comparison"], b["comparison"]
                differences = sorted(k for k in x.keys() | y.keys() if x.get(k) != y.get(k))
                errors = sorted(k for k in x.keys() | y.keys() if k.endswith("_error"))
                same_env = a["versions"] == b["versions"] and a["python"] == b["python"]
                row.update(baseline=a, candidate=b, differences=differences,
                           export_errors=errors, same_environment=same_env,
                           passed=same_env and not differences and not errors
                           and x["has_cam"] and y["has_cam"])
            except (subprocess.CalledProcessError, ValueError, OSError) as exc:
                row.update(passed=False, error=str(exc))
            rows.append(row)
            LOG.info("%s: %s", path.name, "MATCH" if row["passed"] else "REVIEW REQUIRED")
    report = {"baseline": BASELINE, "candidate": CANDIDATE, "offline_only": True,
              "all_equal": all(row["passed"] for row in rows), "cases": rows}
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")
    LOG.info("Report: %s", output)
    return report["all_equal"]


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main", type=Path)
    parser.add_argument("--feature", type=Path)
    parser.add_argument("--projects", type=Path, nargs="*", default=[])
    parser.add_argument("--output", type=Path)
    parser.add_argument("--worker", nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        mode, root, path = args.worker
        worker(mode, Path(root).resolve(), Path(path).resolve())
        return 0
    if args.main is None or args.feature is None or args.output is None:
        parser.error("--main, --feature and --output are required")
    return 0 if compare(args.main.resolve(), args.feature.resolve(),
                        [p.resolve() for p in args.projects], args.output.resolve()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
