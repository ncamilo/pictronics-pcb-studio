"""Compose the experimental CAM engines without creating executable instructions."""
from dataclasses import dataclass
from math import isfinite
from time import perf_counter
from typing import Literal

from shapely.geometry import LineString, Point
from pcb_studio.domain.pcb import BoardOutline, PanelOutline, PCBProject, validate_xy
from pcb_studio.infrastructure.cam.geometry_comparison import (
    geometry_from_copper, geometry_from_outline,
)
from pcb_studio.infrastructure.cam.multi_tool_preview import (
    MultiToolPreview, ToolSpec, plan_multi_tool_preview,
)
from pcb_studio.infrastructure.cam.drilling_preview import (
    DrillingPreview, plan_drilling_preview,
)
from pcb_studio.infrastructure.cam.cutout_preview import (
    CutoutPreview, Tab, plan_cutout_preview,
)

Operation = Literal["isolation", "drill", "mill_slot", "cutout_internal", "cutout_external"]


@dataclass(frozen=True)
class JobStage:
    operation: Operation
    diameter_mm: float
    source_index: int | None
    feature_count: int
    cutting_xy_mm: float


@dataclass(frozen=True)
class JobDiagnostic:
    code: str
    detail: str


@dataclass(frozen=True)
class JobPreview:
    project_name: str
    copper_side: Literal["top", "bottom"]
    isolation: MultiToolPreview
    drilling: DrillingPreview
    cutout: CutoutPreview
    stages: tuple[JobStage, ...]
    diagnostics: tuple[JobDiagnostic, ...]

    @property
    def cutting_xy_mm(self):
        """Sum of nominal centerline cutting lengths, excluding Z and rapids."""
        return sum(s.cutting_xy_mm for s in self.stages)

    @property
    def manufacturing_ready(self):
        return False


def plan_job_preview(project: PCBProject, stock: BoardOutline, *,
                     isolation_tools: tuple[ToolSpec, ...],
                     target_width_mm: float, cutout_diameter_mm: float,
                     tabs: tuple[Tab, ...] = (), start=(0.0, 0.0),
                     clearance_mm=0.002, critical_points=(),
                     residual_report_threshold_mm2=1e-6, progress=None,
                     residual_workers=1):
    """Integrate one copper side in canonical XY, without transforms or motion.

    Return all geometric subplans or raise on invalid geometry. Rejected
    isolation candidates, incomplete coverage and duplicate drills remain
    explicit diagnostic findings, not a permission to execute. Stage indices
    refer to the unmodified isolation/drilling records. All cutouts precede
    no other operations except their own exterior phase. No depth, fixtures,
    actual tool assignment, time estimate, or machine connection.
    """
    if not isinstance(project, PCBProject) or not project.name.strip():
        raise ValueError("Expected named PCBProject")
    if project.outline is None:
        raise ValueError("Board outline required")
    if not isinstance(project.outline, (BoardOutline, PanelOutline)):
        raise ValueError("Unsupported board outline")
    if len(project.copper) != 1:
        raise ValueError("Job preview requires exactly one copper side")
    if not isinstance(stock, BoardOutline):
        raise ValueError("Explicit stock outline required")
    validate_xy(start)
    if (not isfinite(residual_report_threshold_mm2)
            or residual_report_threshold_mm2 < 0):
        raise ValueError("Invalid residual reporting threshold")
    tabs = tuple(tabs)
    if progress:
        progress('Preparing board and copper geometry')
    tick=perf_counter()
    board = geometry_from_outline(project.outline)
    copper = geometry_from_copper(project.copper[0])
    if progress:
        progress(f'Board and copper geometry: {perf_counter()-tick:.2f} s')
    # Validate stock and all cutout paths up front. No partial object is returned.
    if progress:
        progress('Calculating compensated cutout and holding tabs')
    tick=perf_counter()
    cutout = plan_cutout_preview(project.outline, stock, cutout_diameter_mm,
                                  tabs=tabs, margin_mm=clearance_mm)
    if progress:
        progress(f'Cutout and tabs: {perf_counter()-tick:.2f} s')
        progress('Grouping and optimizing drilling paths')
    tick=perf_counter()
    drilling = plan_drilling_preview(project.drills, project.outline,
                                      start=start, edge_clearance_mm=clearance_mm)
    if progress:
        progress(f'Drilling paths: {perf_counter()-tick:.2f} s')
    isolation, stages, diagnostics = plan_isolation_stages(
        copper, board, isolation_tools, target_width_mm=target_width_mm,
        clearance_mm=clearance_mm, critical_points=critical_points,
        residual_report_threshold_mm2=residual_report_threshold_mm2, progress=progress,
        residual_workers=residual_workers)
    for i, s in enumerate(drilling.stages):
        stages.append(JobStage(s.operation, s.diameter_mm, i,
                               len(s.features), s.cutting_xy_mm))
    if not drilling.stages:
        diagnostics.append(JobDiagnostic("no_drill_features", "No drills or slots in input"))
    if drilling.duplicate_features:
        diagnostics.append(JobDiagnostic("duplicate_drill_features",
                                         f"{len(drilling.duplicate_features)} duplicate pairs"))
    if cutout.internal_paths:
        stages.append(JobStage("cutout_internal", cutout.diameter_mm, None,
                               len(cutout.internal_paths),
                               sum(LineString(p).length for p in cutout.internal_paths)))
        diagnostics.append(JobDiagnostic("internal_slug_retention_unverified",
                                         "Internal waste retention not modeled"))
    stages.append(JobStage("cutout_external", cutout.diameter_mm, None,
                           len(cutout.exterior_paths),
                           sum(LineString(p).length for p in cutout.exterior_paths)))
    if not cutout.tab_gaps:
        diagnostics.append(JobDiagnostic("no_external_tabs", "No external bridge specified"))
    if isinstance(project.outline, PanelOutline):
        missing=[i+1 for i,b in enumerate(project.outline.boards)
                 if not any(LineString(b.exterior).distance(Point(t.anchor))<=1e-8 for t in tabs)]
        if missing:
            diagnostics.append(JobDiagnostic("panel_boards_without_tabs",str(missing)))
    return JobPreview(project.name, project.copper[0].side, isolation, drilling,
                      cutout, tuple(stages), tuple(diagnostics))


def plan_isolation_stages(copper, board, isolation_tools, *, target_width_mm,
                          clearance_mm=0.002, critical_points=(),
                          residual_report_threshold_mm2=1e-6, progress=None,
                          residual_workers=1):
    """Shared isolation-only geometry and diagnostics; no drilling or cutout."""
    if progress:
        progress('Calculating isolation and residual coverage')
    tick=perf_counter()
    from pcb_studio.infrastructure.cam.isolation_preview import validate_copper_boundary, MAX_EDGE_OVERLAP_MM
    isolation_tools=tuple(isolation_tools)
    allow_edge_overlap=bool(isolation_tools) and all(t.mode!="legacy" for t in isolation_tools)
    outside_area=validate_copper_boundary(copper,board,allow_edge_overlap=allow_edge_overlap)
    isolation = plan_multi_tool_preview(
        copper, board, isolation_tools, target_width_mm=target_width_mm,
        clearance_mm=clearance_mm, critical_points=critical_points,
        allow_edge_overlap=allow_edge_overlap,residual_workers=residual_workers)
    if progress:
        progress(f'Isolation and residual coverage: {perf_counter()-tick:.2f} s')
    stages = []
    diagnostics = []
    if not board.covers(copper):
        diagnostics.append(JobDiagnostic("copper_edge_overlap",
            f"{outside_area:.12g} mm2 outside nominal outline; within {MAX_EDGE_OVERLAP_MM:g} mm offline edge limit. "
            "Original copper retained; isolation clipped to board. Review cutout and electrical edge clearance before fabrication."))
    for i, s in enumerate(isolation.stages):
        if s.rejection is not None:
            code = "isolation_pass_rejected" if s.rings else "isolation_tool_rejected"
            diagnostics.append(JobDiagnostic(code, f"Stage {i}: {s.rejection}"))
        for report in s.pass_reports:
            if report.clipped_contours or report.omitted_contours:
                diagnostics.append(JobDiagnostic("isolation_boundary_clipped",
                    f"Stage {i}, pass {report.pass_index+1}: {report.clipped_contours} clipped, "
                    f"{report.omitted_contours} outside; {report.valid_paths} valid / "
                    f"{report.selected_paths} selected paths"))
            if not report.valid_paths:
                diagnostics.append(JobDiagnostic("isolation_pass_empty",
                    f"Stage {i}, pass {report.pass_index+1}: no valid paths inside boundary"))
        if s.rings:
            stages.append(JobStage("isolation", s.tool.diameter_mm, i,
                                   len(s.rings), s.selected_length_mm))
    if not stages:
        diagnostics.append(JobDiagnostic("no_isolation_paths", "No isolation contour selected"))
    if isolation.residual_mm2 > residual_report_threshold_mm2:
        diagnostics.append(JobDiagnostic("residual_isolation",
            f"{isolation.residual_mm2:.12g} mm2 above reporting threshold"))
    if isolation.uncovered_probe_indices:
        diagnostics.append(JobDiagnostic("uncovered_critical_points",
                                         str(isolation.uncovered_probe_indices)))
    return isolation, stages, diagnostics
