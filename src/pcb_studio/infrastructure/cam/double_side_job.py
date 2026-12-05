"""Offline double-side CAM sequence. No executable NC or hardware actions."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from shapely.geometry import Point, LineString
from pcb_studio.domain.pcb import BoardOutline, outline_boards
from pcb_studio.domain.work_frame import RegistrationSettings, DoubleSideRegistration, WorkFrame
from pcb_studio.infrastructure.cam.geometry_comparison import geometry_from_copper, geometry_from_outline
from pcb_studio.infrastructure.cam.job_preview import (
    JobPreview, JobStage, JobDiagnostic, plan_job_preview, plan_isolation_stages,
)
from pcb_studio.infrastructure.cam.multi_tool_preview import MultiToolPreview


@dataclass(frozen=True)
class FacePhase:
    name: str
    face: str
    frame: WorkFrame
    stages: tuple[JobStage, ...]


@dataclass(frozen=True)
class DoubleSideJob:
    project_name: str
    registration: DoubleSideRegistration
    stock: BoardOutline
    top_isolation: MultiToolPreview
    bottom_job: JobPreview
    phases: tuple[FacePhase, ...]
    diagnostics: tuple[tuple[str, JobDiagnostic], ...]

    @property
    def manufacturing_ready(self):
        return False

    @property
    def registration_centers_work(self):
        return self.registration.pin_centers_work

    @property
    def isolation_complete(self):
        blockers = {"no_isolation_paths", "isolation_pass_rejected", "isolation_tool_rejected"}
        return not any(d.code in blockers for _,d in self.diagnostics)

    def paths_work(self, phase, stage):
        """Return the planned stage paths in the fixture work frame."""
        if not any(phase is p for p in self.phases) or not any(stage is s for s in phase.stages):
            raise ValueError("Stage does not belong to this phase")
        if stage.operation == "isolation":
            isolation = self.top_isolation if phase.face == "top" else self.bottom_job.isolation
            paths = (r.coordinates for r in isolation.stages[stage.source_index].rings)
        elif stage.operation in ("drill","mill_slot"):
            refs = self.bottom_job.drilling.stages[stage.source_index].features
            paths = ((r.feature.center,) if stage.operation=="drill"
                     else (r.feature.start,r.feature.end) for r in refs)
        elif stage.operation == "cutout_internal":
            paths = self.bottom_job.cutout.internal_paths
        elif stage.operation == "cutout_external":
            paths = self.bottom_job.cutout.exterior_paths
        else:
            raise ValueError("Unsupported operation")
        return tuple(tuple(phase.frame.to_work(xy) for xy in path) for path in paths)


def plan_double_side_job(project, registration: RegistrationSettings, *,
                         top_tools, bottom_tools, top_target_mm, bottom_target_mm,
                         cutout_diameter_mm, tabs=(), progress=None, parallel=False):
    """Compute two isolations and one shared drill/cutout plan in source XY.

    Register and flip are explicit manual phases, without motion instructions.
    Stock is exactly the rectangular fixture from the registration settings.
    Experimental parallel mode builds independent GEOS geometry on each worker.
    Progress callbacks stay on the calling thread (buffered by face in parallel).
    """
    if type(parallel) is not bool:
        raise ValueError("Invalid parallel planning setting")
    fixture = registration.for_project(project)
    xs,ys=zip(*(xy for board in outline_boards(project.outline) for xy in board.exterior))
    a,b,c,d=registration.stock_bounds((min(xs),min(ys),max(xs),max(ys)))
    stock=BoardOutline("nominal registration stock",((a,b),(c,b),(c,d),(a,d),(a,b)))
    top=next(layer for layer in project.copper if layer.side=="top")
    bottom=next(layer for layer in project.copper if layer.side=="bottom")
    top_tools,bottom_tools,tabs=tuple(top_tools),tuple(bottom_tools),tuple(tabs)
    def plan_top(report):
        if report:
            report("Planning top isolation")
        return plan_isolation_stages(
            geometry_from_copper(top),geometry_from_outline(project.outline),top_tools,
            target_width_mm=top_target_mm,progress=report)

    def plan_bottom(report):
        if report:
            report("Planning bottom isolation and shared drilling/cutout")
        return plan_job_preview(replace(project,copper=(bottom,)),stock,
            isolation_tools=bottom_tools,target_width_mm=bottom_target_mm,
            cutout_diameter_mm=cutout_diameter_mm,tabs=tabs,progress=report)

    if parallel:
        # Only immutable domain records cross the worker boundary. Prepared
        # GEOS geometry and temporary buffers are built and used within a face.
        # Preserve deterministic progress attribution and exception precedence.
        top_messages,bottom_messages=[],[]
        if progress:
            progress("Planning both faces concurrently (experimental)")
        with ThreadPoolExecutor(max_workers=2,thread_name_prefix="pcb-face") as executor:
            top_future=executor.submit(plan_top,top_messages.append if progress else None)
            bottom_future=executor.submit(plan_bottom,bottom_messages.append if progress else None)
            try:
                top_isolation,top_stages,top_diagnostics=top_future.result()
            finally:
                if progress:
                    for message in top_messages:
                        progress(message)
            try:
                job=bottom_future.result()
            finally:
                if progress:
                    for message in bottom_messages:
                        progress(message)
    else:
        top_isolation,top_stages,top_diagnostics=plan_top(progress)
        job=plan_bottom(progress)
    # Check the full compensated cutting path, including tool and pin radii.
    # Clamps, Z, stock flatness and actual pin fit are not modeled.
    minimum=(fixture.pin_diameter_mm+job.cutout.diameter_mm)/2+fixture.clearance_mm
    for path in (*job.cutout.internal_paths,*job.cutout.exterior_paths):
        line=LineString(path)
        if any(line.distance(Point(pin))<minimum-1e-9 for pin in fixture.pin_centers_source):
            raise ValueError("Compensated cutout violates registration pin clearance")
    bottom_stages=tuple(s for s in job.stages if s.operation=="isolation")
    drilling=tuple(s for s in job.stages if s.operation in ("drill","mill_slot"))
    cutout=tuple(s for s in job.stages if s.operation in ("cutout_internal","cutout_external"))
    phases=(FacePhase("registration","top",fixture.top,()),
            FacePhase("top_isolation","top",fixture.top,tuple(top_stages)),
            FacePhase("manual_flip","bottom",fixture.bottom,()),
            FacePhase("bottom_isolation","bottom",fixture.bottom,bottom_stages),
            FacePhase("drilling","bottom",fixture.bottom,drilling),
            FacePhase("cutout","bottom",fixture.bottom,cutout))
    diagnostics=tuple(("top",d) for d in top_diagnostics)+tuple(("bottom/shared",d) for d in job.diagnostics)
    return DoubleSideJob(project.name,fixture,stock,top_isolation,job,phases,diagnostics)
