"""CPU-only OpenGL scene preparation, safe to call from a worker thread."""
from time import perf_counter
from pcb_studio.presentation.gpu_cache import cached_board,cached_lod


def prepare_graphics(project,cam,frame,hidden=(),*,diagnostic=None):
    phase=diagnostic or (lambda *a,**kw:None)
    batches,center,error=cached_board(project,cam,frame,hidden,diagnostic=diagnostic)
    budget=262144
    lods={}
    for i,b in enumerate(batches):
        if b.style!="isolation":
            continue
        phase("gpu_lod_build",vertices=len(b.pos))
        tick=perf_counter()
        lod=cached_lod(b.pos,b.indices,budget,diagnostic=diagnostic)
        budget-=sum(len(level.pos) for t,level in lod.levels.items() if t)
        lods[i]=lod
        phase("gpu_lod_ready",seconds=perf_counter()-tick,
              levels=[dict(tolerance_mm=t,vertices=len(level.pos)) for t,level in lod.levels.items()])
    phase("gpu_prepared",batches=len(batches),**array_memory(batches,lods))
    return batches,center,error,lods


def array_memory(batches,lods):
    """Count explicit NumPy arrays once by identity, not driver/Qt allocations."""
    scene={id(a):a.nbytes for b in batches for a in (b.pos,b.indices)}
    levels={id(a):a.nbytes for lod in lods.values() for level in lod.levels.values()
            for a in (level.pos,level.edges,level.bounds,level.edge_offsets)}
    shared=sum(scene[k] for k in scene.keys() & levels.keys())
    return dict(scene_array_bytes=sum(scene.values()),lod_array_bytes=sum(levels.values()),
                shared_array_bytes=shared,unique_array_bytes=sum((scene|levels).values()))


def progress_label(name,metrics):
    labels={
        "gpu_scene_cache_key":"Checking scene identity",
        "gpu_scene_cache":"Scene cache: "+str(metrics.get("status","")),
        "gpu_outline_mesh":"Triangulating board outlines",
        "gpu_copper_mesh":"Triangulating copper "+str(metrics.get("side","")),
        "gpu_source_drills":"Preparing drill geometry",
        "gpu_drill_tessellation":"Drill tessellation complete",
        "gpu_mesh_timing":"Mesh complete: "+str(metrics.get("style","")),
        "gpu_batch":"Prepared layer: "+str(metrics.get("style","")),
        "gpu_cam_stage":"Preparing CAM: "+str(metrics.get("operation","")),
        "gpu_tabs":"Preparing retention tabs",
        "gpu_float32_conversion":"Converting display coordinates",
        "gpu_geometry_ready":"Scene arrays ready",
        "gpu_lod_build":"Preparing isolation LOD",
        "gpu_lod_cache":"LOD cache: "+str(metrics.get("status","")),
        "gpu_lod_ready":"Isolation LOD ready",
        "gpu_prepared":"Buffers ready",
    }
    return labels.get(name,name.replace("_"," "))
