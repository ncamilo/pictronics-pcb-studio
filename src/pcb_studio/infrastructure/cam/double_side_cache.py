"""Disposable cache and portable recipe for nominal double-sided CAM."""
from dataclasses import asdict, dataclass
from math import isfinite
from time import perf_counter

from pcb_studio.infrastructure.cam import project_cache as pc
from pcb_studio.infrastructure.cam.double_side_job import DoubleSideJob, plan_double_side_job
from pcb_studio.infrastructure.cam.multi_tool_preview import ToolSpec
from pcb_studio.infrastructure.cam.cutout_preview import Tab


@dataclass(frozen=True)
class DoubleCamSettings:
    top_tools: tuple[ToolSpec,...]
    bottom_tools: tuple[ToolSpec,...]
    top_target_mm: float
    bottom_target_mm: float
    cutout_diameter_mm: float
    tabs: tuple[Tab,...]=()

    def __post_init__(self):
        for tools in (self.top_tools,self.bottom_tools):
            if (type(tools) is not tuple or not 1<=len(tools)<=32
                    or any(not isinstance(t,ToolSpec) for t in tools)):
                raise ValueError("Invalid double CAM tools")
        for value in (self.top_target_mm,self.bottom_target_mm,self.cutout_diameter_mm):
            if type(value) not in (int,float) or not isfinite(value) or value<=0:
                raise ValueError("Invalid double CAM dimension")
        if (type(self.tabs) is not tuple or len(self.tabs)>10000
                or any(not isinstance(t,Tab) for t in self.tabs)):
            raise ValueError("Invalid double CAM tabs")

    @classmethod
    def from_record(cls,record):
        return pc._decoder(cls)(record)

    def kwargs(self):
        # Preserve typed ToolSpec and Tab instances.
        return dict(top_tools=self.top_tools,bottom_tools=self.bottom_tools,
                    top_target_mm=self.top_target_mm,bottom_target_mm=self.bottom_target_mm,
                    cutout_diameter_mm=self.cutout_diameter_mm,tabs=self.tabs)


def key_for(project,sources,registration,settings):
    return pc.cache_key(project.name,sources,dict(kind="double-side-cam-v1",
                       registration=asdict(registration),recipe=asdict(settings)))


def plan_cached_double_cam(project,sources,registration,settings,*,progress=None):
    """Return job, cache status and elapsed time. Incomplete isolation is never cached."""
    from pcb_studio.infrastructure.cam.project_file import verify_sources
    tick=perf_counter()
    fixture=registration.for_project(project)
    key=None
    status="Double CAM cache unavailable"
    if sources and pc.cache_directory() is not None:
        verify_sources(project.name,sources,progress=progress)
        try:
            # Do not associate an edited in-memory geometry with unrelated source bytes.
            imported=pc.read_cache(pc.cache_key(project.name,sources,None))
            if imported==(project,None):
                key=key_for(project,sources,registration,settings)
                if progress:
                    progress("Checking double-sided CAM cache")
                record=pc.read_cache_payload(key)
                if record is not None:
                    job=pc._decoder(DoubleSideJob)(record)
                    if (job.project_name!=project.name or job.registration!=fixture
                            or job.bottom_job.copper_side!="bottom" or not job.isolation_complete
                            or tuple(p.name for p in job.phases)!=("registration","top_isolation",
                              "manual_flip","bottom_isolation","drilling","cutout")
                            or tuple(p.frame for p in job.phases)!=(fixture.top,fixture.top,
                              fixture.bottom,fixture.bottom,fixture.bottom,fixture.bottom)):
                        raise ValueError("Double CAM cache identity mismatch")
                    if progress:
                        progress("Double-sided CAM cache hit")
                    return job,"Double CAM cache hit",perf_counter()-tick
        except (ValueError,TypeError,KeyError,OSError,IndexError,AttributeError,OverflowError,RecursionError):
            pass
    if progress:
        progress("Calculating double-sided CAM")
    job=plan_double_side_job(project,registration,progress=progress,**settings.kwargs())
    if key is not None:
        if not job.isolation_complete:
            status="Double CAM cache skipped (incomplete isolation)"
        else:
            status="Double CAM cache saved" if pc.write_cache_payload(key,job) else "Double CAM cache not saved"
    return job,status,perf_counter()-tick
