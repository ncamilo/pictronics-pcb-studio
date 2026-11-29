"""Optional layered offline GPU snapshot. No canonical geometry is modified."""
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from statistics import median
from zipfile import ZipFile
import argparse
import json
import numpy as np
from shapely import constrained_delaunay_triangles,get_coordinates
from shapely.geometry import Polygon, Point, LineString
from pcb_studio.domain.pcb import outline_boards
from pcb_studio.presentation.render_buffers import PathBuffer
from pcb_studio.presentation.gpu_lod import IsolationLOD,IsolationVisual,camera_view
from pcb_studio.presentation.gpu_preview import MAX_VERTICES, MAX_SNAPSHOT_BYTES, MAX_FLOAT32_ERROR_MM

# Fixed primitive/color vocabulary; batches appear in original draw order.
STYLES={
    "board":("mesh","#304c43"),"outline":("line","#9ab7a5"),
    "bottom":("mesh","#dfb85d"),"top":("mesh","#df895c"),
    "hole":("mesh","#182638"),"hole_edge":("line","#69b9ff"),
    "slot":("mesh","#69b9ff"),"isolation":("line","#56e0b2"),
    "drill":("marker","#69b9ff"),"mill_slot":("line","#c69bff"),
    "cutout_internal":("line","#f1b66e"),"cutout_external":("line","#f1b66e"),
    "tabs":("line","#ff668c"),
}
MAX_BATCHES=4096
MAX_MESH_INDICES=6_000_000


@dataclass(frozen=True)
class Batch:
    style: str
    pos: np.ndarray
    indices: np.ndarray


def _line_batch(style,paths):
    paths=tuple(p for p in paths if len(p)>=2)
    if not paths:
        return None
    if sum(map(len,paths))>MAX_VERTICES:
        raise ValueError("GPU scene vertex budget exceeded")
    b=PathBuffer.from_paths(paths)
    starts=np.arange(len(b.vertices)-1,dtype=np.uint32)
    keep=np.ones(len(starts),dtype=bool)
    keep[b.offsets[1:-1]-1]=False
    starts=starts[keep]
    return Batch(style,b.vertices,np.column_stack((starts,starts+1)))


def _mesh_batch(style,polygons,*,diagnostic=None):
    started=perf_counter()
    validation_seconds=triangulation_seconds=indexing_seconds=0.
    positions=[]
    faces=[]
    count=0
    index_count=0
    for p in polygons:
        tick=perf_counter()
        if p.is_empty or not p.is_valid or p.geom_type!="Polygon":
            raise ValueError("Invalid polygon for GPU preview; use QPainter")
        # Deduplicate exact float64 vertices within each polygon. Do not
        # merge separate polygons, change triangle order, round or simplify.
        validation_seconds+=perf_counter()-tick
        tick=perf_counter()
        triangles=constrained_delaunay_triangles(p)
        triangulation_seconds+=perf_counter()-tick
        tick=perf_counter()
        n=len(triangles.geoms)
        if not n:
            raise ValueError("Empty constrained triangulation")
        index_count+=3*n
        if index_count>MAX_MESH_INDICES:
            raise ValueError(f"GPU mesh index budget exceeded: {style}")
        raw=get_coordinates(triangles)
        if raw.shape!=(4*n,2):
            raise ValueError("Unexpected constrained triangulation coordinates")
        corners=raw.reshape(n,4,2)[:,:3].reshape(-1,2)
        unique,inverse=np.unique(corners,axis=0,return_inverse=True)
        if count+len(unique)>MAX_VERTICES:
            raise ValueError(f"GPU mesh vertex budget exceeded: {style}")
        positions.append(unique)
        faces.append((inverse.reshape(-1,3)+count).astype(np.uint32))
        count+=len(unique)
        indexing_seconds+=perf_counter()-tick
    batch=None if not positions else Batch(style,np.concatenate(positions,axis=0),np.concatenate(faces,axis=0))
    if diagnostic is not None:
        diagnostic('gpu_mesh_timing',style=style,polygons=len(positions),vertices=count,
                   triangles=index_count//3,validation_seconds=validation_seconds,
                   triangulation_seconds=triangulation_seconds,indexing_seconds=indexing_seconds,
                   total_seconds=perf_counter()-started)
    return batch


def prepare_board(project,cam,frame,hidden=(),*,diagnostic=None):
    hidden=set(hidden)
    batches=[]
    count=0
    mesh_indices=0
    buffer_bytes=0
    def phase(name,**metrics):
        if diagnostic is not None:
            diagnostic(name,**metrics)
    def add(batch):
        nonlocal count,mesh_indices,buffer_bytes
        if batch is not None:
            count+=len(batch.pos)
            if STYLES[batch.style][0]=="mesh":
                mesh_indices+=int(batch.indices.size)
            buffer_bytes+=len(batch.pos)*8+batch.indices.nbytes
            phase("gpu_batch",style=batch.style,vertices=len(batch.pos),indices=int(batch.indices.size),
                  accumulated_vertices=count,vertex_limit=MAX_VERTICES,
                  accumulated_buffer_bytes=buffer_bytes,mesh_indices=mesh_indices)
            if mesh_indices>MAX_MESH_INDICES or buffer_bytes>MAX_SNAPSHOT_BYTES:
                raise ValueError(f"GPU scene index/byte budget exceeded: {batch.style}")
            if count>MAX_VERTICES or len(batches)>=MAX_BATCHES:
                raise ValueError(f"GPU scene vertex/batch budget exceeded: {batch.style}, {count} vertices / {MAX_VERTICES}")
            batches.append(batch)
    if ("outline",0) not in hidden:
        boards=outline_boards(project.outline)
        phase("gpu_outline_mesh",polygons=len(boards))
        add(_mesh_batch("board",(Polygon(b.exterior,b.holes) for b in boards),diagnostic=diagnostic))
        add(_line_batch("outline",(r for b in boards for r in (b.exterior,*b.holes))))
    # Draw bottom first, top last; retain original indices for visibility.
    for i,layer in sorted(enumerate(project.copper),key=lambda item:item[1].side=="top"):
        if ("copper",i) not in hidden:
            phase("gpu_copper_mesh",layer=i,side=layer.side,polygons=len(layer.polygons),
                  source_vertices=sum(len(p.exterior)+sum(map(len,p.holes)) for p in layer.polygons))
            add(_mesh_batch(layer.side,(Polygon(p.exterior,p.holes) for p in layer.polygons),diagnostic=diagnostic))
    for i,layer in enumerate(project.drills):
        if ("drill",i) in hidden:
            continue
        phase("gpu_source_drills",layer=i,drills=len(layer.drills),slots=len(layer.slots))
        # Display-only circle/capsule tessellation at 64 segments per quadrant.
        tick=perf_counter()
        holes=[Point(d.center).buffer(d.diameter_mm/2,quad_segs=64) for d in layer.drills]
        phase("gpu_drill_tessellation",seconds=perf_counter()-tick,count=len(holes))
        add(_mesh_batch("hole",holes,diagnostic=diagnostic))
        add(_line_batch("hole_edge",(p.exterior.coords for p in holes)))
        add(_mesh_batch("slot",(LineString((s.start,s.end)).buffer(s.diameter_mm/2,quad_segs=64)
                                for s in layer.slots),diagnostic=diagnostic))
    for i,stage in enumerate(cam["stages"]):
        if ("cam",i) in hidden:
            continue
        paths=stage["paths"]
        operation=stage["operation"]
        phase("gpu_cam_stage",stage=i,operation=operation,paths=len(paths),vertices=sum(map(len,paths)))
        if operation=="drill":
            points=np.asarray([p[0] for p in paths if len(p)==1],dtype=np.float64)
            if len(points):
                add(Batch("drill",points,np.empty((0,0),dtype=np.uint32)))
        else:
            add(_line_batch(operation,paths))
    phase("gpu_tabs")
    add(_line_batch("tabs",((g[0],g[-1]) for g in cam["tab_gaps"])))
    if not batches:
        raise ValueError("No visible geometry for GPU preview")
    phase("gpu_float32_conversion",vertices=count,batches=len(batches))
    result,center,error=_center_batches(batches,frame)
    phase("gpu_geometry_ready",vertices=count,batches=len(result),float32_error_mm=error)
    return result,center,error


def _center_batches(batches,frame):
    """Consume the temporary source batch list, preserving exact old mapping.

    Determine bounds from extrema rather than materializing every transformed
    layer. Convert in bounded chunks; release each float64 batch when done.
    """
    origin=np.asarray(frame.origin,dtype=np.float64)
    signs=np.asarray(frame.signs,dtype=np.float64)
    lo=np.full(2,np.inf)
    hi=np.full(2,-np.inf)
    for b in batches:
        a=(b.pos.min(axis=0)-origin)*signs
        c=(b.pos.max(axis=0)-origin)*signs
        lo=np.minimum(lo,np.minimum(a,c))
        hi=np.maximum(hi,np.maximum(a,c))
    center=lo+(hi-lo)/2
    error=0.
    for i in range(len(batches)):
        b=batches[i]
        pos=np.empty(b.pos.shape,dtype=np.float32)
        for a in range(0,len(pos),65536):
            z=min(a+65536,len(pos))
            local=(b.pos[a:z]-origin)*signs
            local-=center
            pos[a:z]=local
            if not np.isfinite(pos[a:z]).all():
                raise ValueError("Nonfinite GPU display coordinates")
            # Measure conversion error using the same float64 arithmetic,
            # reusing the temporary rather than allocating full-size copies.
            np.subtract(local,pos[a:z],out=local)
            np.abs(local,out=local)
            error=max(error,float(local.max()))
            if error>MAX_FLOAT32_ERROR_MM:
                raise ValueError(f"GPU display precision limit exceeded: {b.style}, error {error:g} mm; use QPainter")
        batches[i]=Batch(b.style,pos,b.indices)
    return batches,center,error


def write_board(path,project,cam,frame,hidden=()):
    batches,center,error=prepare_board(project,cam,frame,hidden)
    write_board_arrays(path,batches,center,error)


def write_board_arrays(path,batches,center,error):
    arrays=dict(styles=np.asarray([b.style for b in batches],dtype="U16"),
                center=center,error=np.asarray(error))
    for i,b in enumerate(batches):
        arrays[f"p{i}"]=b.pos
        arrays[f"i{i}"]=b.indices
    np.savez(path,**arrays)
    size=path.tell() if hasattr(path,"tell") else Path(path).stat().st_size
    if size>MAX_SNAPSHOT_BYTES:
        raise ValueError("GPU scene snapshot size exceeded")


def read_board(path):
    if hasattr(path,"seek"):
        path.seek(0,2)
        size=path.tell()
        path.seek(0)
    else:
        size=Path(path).stat().st_size
    if size>MAX_SNAPSHOT_BYTES:
        raise ValueError("GPU scene snapshot size exceeded")
    with ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist())>MAX_SNAPSHOT_BYTES:
            raise ValueError("GPU scene uncompressed size exceeded")
    if hasattr(path,"seek"):
        path.seek(0)
    with np.load(path,allow_pickle=False) as data:
        styles=data["styles"]
        center=data["center"]
        error=data["error"]
        if (styles.ndim!=1 or not 1<=len(styles)<=MAX_BATCHES or
                styles.dtype.kind!="U" or center.shape!=(2,) or
                not np.isfinite(center).all() or error.shape!=() or
                not 0<=float(error)<=MAX_FLOAT32_ERROR_MM):
            raise ValueError("Invalid GPU scene metadata")
        expected={"styles","center","error"}|{f"{prefix}{i}" for i in range(len(styles)) for prefix in ("p","i")}
        if set(data.files)!=expected:
            raise ValueError("Invalid GPU scene arrays")
        batches=[]
        total=0
        mesh_indices=0
        for i,style in enumerate(styles):
            if style not in STYLES:
                raise ValueError("Unknown GPU scene style")
            pos,indices=data[f"p{i}"],data[f"i{i}"]
            total+=len(pos)
            kind=STYLES[style][0]
            if kind=="mesh":
                mesh_indices+=indices.size
                if mesh_indices>MAX_MESH_INDICES:
                    raise ValueError("GPU scene mesh index budget exceeded")
            width={"mesh":3,"line":2,"marker":0}[kind]
            if (pos.dtype!=np.float32 or pos.ndim!=2 or pos.shape[1]!=2 or
                    not 1<=len(pos) or total>MAX_VERTICES or not np.isfinite(pos).all() or
                    indices.dtype!=np.uint32 or indices.ndim!=2 or indices.shape[1]!=width or
                    (kind=="marker" and indices.shape!=(0,0)) or
                    (kind!="marker" and (not len(indices) or np.any(indices>=len(pos))))):
                raise ValueError("Invalid GPU scene batch")
            if kind=="line" and (not np.all(indices[:,1]==indices[:,0]+1) or
                                  not np.all(indices[1:,0]>indices[:-1,0])):
                raise ValueError("Invalid GPU scene connectivity")
            batches.append(Batch(str(style),pos,indices))
    return batches,center,float(error)


def make_board_canvas(batches,center,*,error=0.,optimize=True,parent=None,show=True,diagnostic=None,cache_lod=False,prepared_lods=None):
    phase=diagnostic or (lambda *a,**kw:None)
    phase('gpu_vispy_import')
    import vispy
    vispy.use(app="pyside6")
    from vispy import scene
    phase('gpu_scene_canvas')
    canvas=scene.SceneCanvas(title="Pictronics — experimental layered GPU snapshot (offline)",
                             size=(1200,800),keys="interactive" if parent is None else None,
                             parent=parent,show=show,bgcolor="#182638")
    try:
        phase('gpu_view_camera')
        view=canvas.central_widget.add_view()
        controllers=[]
        class LodCamera(scene.PanZoomCamera):
            lod_callback=None

            def view_changed(self):
                super().view_changed()
                callback=getattr(self,"lod_callback",None)
                if callback is not None:
                    callback()
        view.camera=LodCamera(aspect=1)
        extra_budget=262144
        for order,b in enumerate(batches):
            kind,color=STYLES[b.style]
            phase('gpu_visual_creation',style=b.style,vertices=len(b.pos))
            tick=perf_counter()
            if kind=="mesh":
                visual=scene.visuals.Mesh(vertices=b.pos,faces=b.indices,color=color,parent=view.scene)
            elif kind=="line":
                visual=scene.visuals.Line(pos=b.pos,connect=b.indices,color=color,width=1,
                                         method="gl",antialias=False,parent=view.scene)
            else:
                visual=scene.visuals.Markers(parent=view.scene)
                visual.set_data(b.pos,face_color=color,edge_color=color,size=7)
            phase('gpu_visual_created',style=b.style,seconds=perf_counter()-tick)
            if optimize and b.style=="isolation":
                phase('gpu_lod_build',vertices=len(b.pos))
                tick=perf_counter()
                if prepared_lods is not None:
                    lod=prepared_lods[order]
                elif cache_lod:
                    from pcb_studio.presentation.gpu_cache import cached_lod
                    lod=cached_lod(b.pos,b.indices,extra_budget,diagnostic=diagnostic)
                else:
                    lod=IsolationLOD(b.pos,b.indices,extra_budget=extra_budget)
                extra_budget-=sum(len(level.pos) for t,level in lod.levels.items() if t)
                controllers.append(IsolationVisual(visual,lod))
                phase('gpu_lod_ready',seconds=perf_counter()-tick,
                      levels=[dict(tolerance_mm=t,vertices=len(level.pos)) for t,level in lod.levels.items()])
            visual.order=order
            visual.set_gl_state(depth_test=False,blend=True,blend_func=("src_alpha","one_minus_src_alpha"))
        phase('gpu_camera_fit')
        lo=np.min([b.pos.min(axis=0) for b in batches],axis=0)
        hi=np.max([b.pos.max(axis=0) for b in batches],axis=0)
        extent=np.maximum(hi-lo,0.001)
        zero=-center
        if np.all(np.abs(zero)<=2*extent):
            marker=scene.visuals.Markers(parent=view.scene)
            marker.set_data(zero.reshape(1,2).astype(np.float32),face_color="#ffffff",size=6)
            marker.order=len(batches)
            marker.set_gl_state(depth_test=False)
        lo=lo-extent*0.06
        hi=hi+extent*0.06
        view.camera.rect=(*map(float,lo),*map(float,hi-lo))
        def update_lod():
            r=view.camera.rect
            info=camera_view((r.left,r.bottom,r.width,r.height),view.size,canvas.pixel_scale)
            if info:
                bounds,scale=info
                for controller in controllers:
                    controller.update(bounds,scale,error)
        view.camera.lod_callback=update_lod
        update_lod()
        phase('gpu_canvas_ready')
        return canvas,view,controllers,update_lod
    except Exception:
        canvas.close()
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot",type=Path)
    parser.add_argument("--smoke",action="store_true")
    parser.add_argument("--frames",type=int,default=3)
    parser.add_argument("--full-resolution",action="store_true",help="Disable visual LOD and culling")
    args=parser.parse_args()
    if not 1<=args.frames<=20:
        parser.error("frames must be between 1 and 20")
    batches,center,error=read_board(args.snapshot)
    from vispy import app
    start=perf_counter()
    canvas,view,controllers,update_lod=make_board_canvas(batches,center,error=error,optimize=not args.full_resolution)
    try:
        app.process_events()
        update_lod()
        image=canvas.render()
        first=perf_counter()-start
        # Exact palette checks: independent colors must actually reach the framebuffer.
        rgb=image[:,:,:3].astype(np.int16)
        pixels={}
        for style in dict.fromkeys(b.style for b in batches):
            color=STYLES[style][1]
            target=np.array([int(color[i:i+2],16) for i in (1,3,5)])
            pixels[style]=int(np.count_nonzero(np.all(np.abs(rgb-target)<=4,axis=2)))
        if args.smoke:
            for style in ("board","bottom","isolation","hole_edge","cutout_external","tabs"):
                if style in pixels and not pixels[style]:
                    raise RuntimeError(f"Layer {style} did not render")
        results=[]
        r=view.camera.rect
        fit=(r.left,r.bottom,r.width,r.height)
        iso=next((b for b in batches if b.style=="isolation"),None)
        target=iso.pos[0] if iso is not None else np.array([fit[0]+fit[2]/2,fit[1]+fit[3]/2])
        for zoom in (1,8,64) if args.smoke else (1,):
            if zoom==1:
                view.camera.rect=fit
            else:
                w,h=fit[2]/zoom,fit[3]/zoom
                view.camera.rect=(float(target[0])-w/2,float(target[1])-h/2,w,h)
            update_lod()
            times=[]
            for _ in range(args.frames):
                t=perf_counter()
                capture=canvas.render()
                times.append(perf_counter()-t)
            stats=[dict(c.stats) for c in controllers]
            if args.smoke and iso is not None:
                if not np.any((capture[:,:,1].astype(np.int16)-capture[:,:,0]>60)&
                              (capture[:,:,1].astype(np.int16)-capture[:,:,2]>20)):
                    raise RuntimeError("Isolation missing in zoom capture")
                if controllers and not sum(s["submitted_segments"] for s in stats):
                    raise RuntimeError("Visible isolation was culled")
            results.append(dict(zoom=zoom,median_seconds=median(times),isolation=stats))
        view.camera.rect=fit
        update_lod()
        print("GPU BOARD "+json.dumps(dict(batches=len(batches),vertices=sum(len(b.pos) for b in batches),
              styles=list(pixels),pixels=pixels,float32_error_mm=error,
              first_capture_seconds=first,median_capture_seconds=results[0]['median_seconds'],
              optimized=not args.full_resolution,views=results,
              manufacturing_ready=False)),flush=True)
        if not args.smoke:
            app.run()
    finally:
        canvas.close()

if __name__=="__main__":
    main()
