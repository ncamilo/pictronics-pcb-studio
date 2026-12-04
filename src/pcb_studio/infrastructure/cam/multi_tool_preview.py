"""Experimental residual-aware isolation planning. No executable machine commands."""
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from math import fsum, isclose, isfinite

from shapely import prepare
from shapely.geometry import LineString, Point, MultiPolygon
from shapely.ops import unary_union
from shapely.strtree import STRtree
from pcb_studio.infrastructure.cam.isolation_preview import (
    _polygonal, generate_isolation_preview, validate_copper_boundary, _PlanBuffers,
    _pass_offset, _center_distance, _timed,
)

XY = tuple[float, float]
PathXY = tuple[XY, ...]


@dataclass(frozen=True)
class ToolSpec:
    diameter_mm: float
    passes: int = 1
    overlap: float = 0.2
    mode: str = "legacy"

    def __post_init__(self):
        if (not isfinite(self.diameter_mm) or self.diameter_mm <= 0
                or type(self.passes) is not int or not 1 <= self.passes <= 100
                or not isfinite(self.overlap) or not 0 <= self.overlap < 1
                or self.mode not in ("legacy", "fixed", "adaptive")):
            raise ValueError("Invalid tool settings")


@dataclass(frozen=True)
class SelectedRing:
    pass_index: int
    coordinates: PathXY
    new_area_mm2: float
    newly_covered_probes: tuple[int, ...]


@dataclass(frozen=True)
class PassReport:
    pass_index: int
    valid_paths: int
    selected_paths: int
    clipped_contours: int
    omitted_contours: int


@dataclass(frozen=True)
class ToolStage:
    tool: ToolSpec
    rings: tuple[SelectedRing, ...]
    candidate_rings: int
    candidate_length_mm: float
    selected_length_mm: float
    new_area_mm2: float
    residual_mm2: float
    rejection: str | None = None
    pass_reports: tuple[PassReport, ...] = ()


@dataclass(frozen=True)
class MultiToolPreview:
    target_mm2: float
    covered_mm2: float
    residual_mm2: float
    residual_wkb_hex: str
    stages: tuple[ToolStage, ...]
    uncovered_probe_indices: tuple[int, ...]

    @property
    def coverage_fraction(self):
        return 1 - self.residual_mm2 / self.target_mm2

    @property
    def manufacturing_ready(self):
        return False


class _Residual:
    """Track disjoint original target components with a static spatial index.

    Subtraction can only shrink a component, so its original bounds remain
    a conservative query envelope for the entire plan. Non-MultiPolygon
    targets use the original global overlay path.
    """
    def __init__(self, target, *, indexed=True, skip_disjoint=True):
        self.skip_disjoint = skip_disjoint
        self.parts = list(target.geoms) if indexed and isinstance(target, MultiPolygon) else [target]
        self.tree = STRtree(self.parts) if len(self.parts)>1 else None

    @property
    def area(self):
        return fsum(part.area for part in self.parts)

    def measure(self, swept):
        indices = sorted(map(int,self.tree.query(swept))) if self.tree is not None else [0]
        gains = []
        if self.skip_disjoint and indices:
            prepare(swept)
        for i in indices:
            part = self.parts[i]
            if part.is_empty:
                continue
            # The static index uses original target bounds; a sweep may
            # overlap those bounds but miss the remaining target entirely.
            # Exact GEOS disjointness permits skipping BOTH overlay calls.
            # Touching or intersecting shapes retain the original calculation,
            # including zero-area contacts and the partition check.
            if self.skip_disjoint and swept.disjoint(part):
                continue
            gains.append((i,part.intersection(swept).area))
        return fsum(gain for _,gain in gains), gains

    def subtract(self, swept, gains):
        for i,gain in gains:
            before=self.parts[i]
            after=before.difference(swept)
            if (not after.is_valid or not isfinite(after.area) or not isfinite(gain)
                    or not isclose(after.area + gain,before.area,rel_tol=1e-9,abs_tol=1e-10)):
                raise ValueError("Invalid residual area partition")
            self.parts[i]=after

    def geometry(self):
        # Reassemble once, rather than overlaying the full panel per ring.
        if self.tree is None:
            return self.parts[0]
        result=unary_union([part for part in self.parts if not part.is_empty])
        if not result.is_valid or not isclose(result.area,self.area,rel_tol=1e-9,abs_tol=1e-10):
            raise ValueError("Invalid residual component assembly")
        return result


class _ProbeIndex:
    """Query immutable diagnostic points without scanning every missing probe.

    Keep duplicates and return original indices in deterministic order.
    The exact covers predicate includes boundary points. The small-list
    path remains the reference and avoids a tree for ordinary CAM jobs.
    """
    def __init__(self, probes, *, indexed=True):
        self.probes = tuple(probes)
        self.tree = STRtree(self.probes) if indexed and len(self.probes)>=32 else None

    def reached(self, swept, missing):
        if not missing:
            return ()
        if self.tree is None:
            return tuple(i for i in sorted(missing) if swept.covers(self.probes[i]))
        # STRtree first filters by bounding boxes, then evaluates the exact
        # GEOS predicate in query-geometry -> stored-point direction.
        return tuple(sorted(int(i) for i in self.tree.query(swept,predicate="covers")
                            if int(i) in missing))


def plan_multi_tool_preview(copper, board, tools, *, target_width_mm,
                            clearance_mm=0.002, min_gain_mm2=1e-5,
                            critical_points=(), clockwise=True, allow_edge_overlap=False,
                            profile=None,residual_workers=1):
    """Select validated paths by fixed passes or residual gain.

    Tools execute in supplied order. A geometrically rejected candidate is
    recorded and skipped. Fixed and adaptive modes clip at the board;
    legacy retains strict whole-pass validation. Nominal swept areas are approximate, not measured cutting.
    Critical points are explicit diagnostics, not automatically inferred nets.
    Optional profile dict records inclusive wall time and call counts of
    individual phases. It is not part of the immutable result or cache key.
    Experimental residual_workers > 1 is opt-in, single fixed tool only,
    without critical probes. Serial remains the production default.
    """
    _timed(profile,"planner.inputs",_polygonal,copper)
    _timed(profile,"planner.inputs",_polygonal,board)
    tools = tuple(tools)
    if not tools or any(not isinstance(t, ToolSpec) for t in tools):
        raise ValueError("Expected one or more ToolSpec entries")
    if type(residual_workers) is not int or not 1<=residual_workers<=8:
        raise ValueError("Expected 1-8 residual workers")
    critical_points=tuple(critical_points)
    if residual_workers>1 and (len(tools)!=1 or tools[0].mode!="fixed" or critical_points):
        raise ValueError("Parallel residual research requires one fixed tool and no critical probes")
    if type(allow_edge_overlap) is not bool:
        raise ValueError("Invalid edge-overlap setting")
    _timed(profile,"planner.boundary",validate_copper_boundary,copper,board,
           allow_edge_overlap=allow_edge_overlap and all(t.mode!="legacy" for t in tools))
    if (not all(isfinite(v) for v in (target_width_mm, clearance_mm, min_gain_mm2))
            or not 0 < clearance_mm < target_width_mm or min_gain_mm2 < 0
            or type(clockwise) is not bool):
        raise ValueError("Invalid plan settings")
    buffers = _PlanBuffers(copper, board)
    requests = [("copper", target_width_mm), ("copper", clearance_mm)]
    for tool in tools:
        if tool.mode != "legacy":
            requests.append(("board", _center_distance(tool.diameter_mm, clearance_mm)))
        requests.extend(("copper", _pass_offset(tool.diameter_mm, clearance_mm,
                                                tool.overlap, i)) for i in range(tool.passes))
    buffers.restrict_to_repeated(requests)
    outer=_timed(profile,"target.buffer",buffers.buffer,"copper",target_width_mm)
    inner=_timed(profile,"target.buffer",buffers.buffer,"copper",clearance_mm)
    target=_timed(profile,"target.difference",outer.difference,inner)
    target=_timed(profile,"target.intersection",target.intersection,board)
    if target.is_empty or not target.is_valid or not isfinite(target.area) or target.area <= 0:
        raise ValueError("Empty or invalid isolation target")
    probes = []
    for xy in critical_points:
        if len(xy) != 2 or not all(isfinite(v) for v in xy):
            raise ValueError("Invalid critical point")
        point = Point(*xy)
        if not target.covers(point):
            raise ValueError("Critical point outside isolation target")
        probes.append(point)

    residual = _timed(profile,"residual.index",_Residual,target)
    missing = set(range(len(probes)))
    probe_index = _timed(profile,"probes.index",_ProbeIndex,probes)
    stages = []
    for tool in tools:
        before = residual.area
        rejected = []
        def reject(index, reason):
            suffix="; subsequent passes not evaluated" if tool.mode=="legacy" else ""
            rejected.append(f"Pass {index+1}/{tool.passes}: {reason}{suffix}")
        try:
            previews = _timed(profile,"contours.total",generate_isolation_preview,
                copper, board, tool.diameter_mm, passes=tool.passes,
                overlap=tool.overlap, clearance_mm=clearance_mm, clockwise=clockwise,
                on_rejected_pass=reject,clip_boundary=tool.mode!="legacy",
                allow_edge_overlap=allow_edge_overlap,_buffers=buffers,_profile=profile)
        except ValueError as exc:
            stages.append(ToolStage(tool, (), 0, 0.0, 0.0, 0.0, before, str(exc)))
            continue
        selected = []
        candidate_count = 0
        candidate_length = selected_length = 0.0
        reports=[]
        executor_context=(ThreadPoolExecutor(max_workers=residual_workers)
                          if residual_workers>1 else nullcontext(None))
        with executor_context as executor:
            for p in previews:
                selected_before=len(selected)
                if executor is not None:
                    from pcb_studio.infrastructure.cam.residual_parallel import fixed_pass_results
                    # Materialize only (length,gain) pairs; the helper retains
                    # nominal swept geometry in bounded batches.
                    def calculate():
                        return tuple(fixed_pass_results(residual,p.paths,tool.diameter_mm/2,executor))
                    measured=_timed(profile,"residual.parallel_pass",calculate)
                    if len(measured)!=len(p.paths):
                        raise AssertionError("Incomplete parallel residual results")
                    for path,(length,gain) in zip(p.paths,measured):
                        candidate_count+=1
                        candidate_length+=length
                        selected.append(SelectedRing(p.index,path,gain,()))
                        selected_length+=length
                else:
                    for path in p.paths:
                        line = _timed(profile,"coverage.line_construction",LineString,path)
                        candidate_count += 1
                        length=line.length
                        candidate_length += length
                        swept = _timed(profile,"coverage.swept_buffer",line.buffer,tool.diameter_mm / 2,quad_segs=64)
                        gain, affected = _timed(profile,"residual.measure",residual.measure,swept)
                        reached = _timed(profile,"probes.reached",probe_index.reached,swept,missing)
                        if tool.mode!="fixed" and gain <= min_gain_mm2 and not reached:
                            continue
                        _timed(profile,"residual.subtract",residual.subtract,swept,affected)
                        selected.append(SelectedRing(p.index, path, gain, reached))
                        selected_length += length
                        missing.difference_update(reached)
                reports.append(PassReport(p.index,len(p.paths),len(selected)-selected_before,
                                          p.clipped_contours,p.omitted_contours))
        stages.append(ToolStage(tool, tuple(selected), candidate_count,
                                candidate_length, selected_length,
                                max(0.0, before - residual.area), residual.area,
                                "; ".join(rejected) if rejected else None,tuple(reports)))
    residual = _timed(profile,"residual.assemble",residual.geometry)
    if residual.area > target.area and not isclose(residual.area, target.area,
                                                  rel_tol=1e-9, abs_tol=0):
        raise ValueError("Residual exceeds target")
    if residual.area > target.area:
        # GEOS roundoff only. Keep the original target geometry and area.
        residual = target
    return MultiToolPreview(target.area, target.area - residual.area, residual.area,
                            residual.wkb_hex, tuple(stages), tuple(sorted(missing)))
