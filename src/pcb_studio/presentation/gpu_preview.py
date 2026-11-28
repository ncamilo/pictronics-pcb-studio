"""Optional, isolated VisPy centerline research viewer, never a CAM engine."""
import argparse
import json
from pathlib import Path
from time import perf_counter
from statistics import median
import numpy as np
from pcb_studio.presentation.render_buffers import PathBuffer

MAX_VERTICES=2_000_000
MAX_SNAPSHOT_BYTES=64*1024*1024
MAX_FLOAT32_ERROR_MM=0.0001


def prepare_snapshot(paths,frame):
    paths=tuple(paths)
    if not paths or any(len(p)<2 for p in paths):
        raise ValueError("GPU isolation preview requires nonempty polylines")
    n=sum(map(len,paths))
    if not 2<=n<=MAX_VERTICES:
        raise ValueError("GPU preview vertex budget exceeded")
    buffer=PathBuffer.from_paths(paths)
    work=(buffer.vertices-np.asarray(frame.origin))*np.asarray(frame.signs)
    center=(work.min(axis=0)+work.max(axis=0))/2
    local=work-center
    pos=local.astype(np.float32)
    error=float(np.max(np.abs(pos.astype(np.float64)-local)))
    if not np.isfinite(pos).all() or error>MAX_FLOAT32_ERROR_MM:
        raise ValueError("GPU float32 display precision limit exceeded; use QPainter")
    starts=np.arange(n-1,dtype=np.uint32)
    keep=np.ones(n-1,dtype=bool)
    keep[buffer.offsets[1:-1]-1]=False
    starts=starts[keep]
    edges=np.column_stack((starts,starts+1)).astype(np.uint32,copy=False)
    return pos,edges,center,error


def write_snapshot(path,paths,frame):
    pos,edges,center,error=prepare_snapshot(paths,frame)
    np.savez(path,pos=pos,edges=edges,center=center,error=np.asarray(error))


def read_snapshot(path):
    if Path(path).stat().st_size>MAX_SNAPSHOT_BYTES:
        raise ValueError("Oversized GPU snapshot")
    with np.load(path,allow_pickle=False) as data:
        if set(data.files)!={"pos","edges","center","error"}:
            raise ValueError("Invalid GPU snapshot")
        pos,edges,center,error=(data[k] for k in ("pos","edges","center","error"))
    if (pos.dtype!=np.float32 or pos.ndim!=2 or pos.shape[1]!=2 or
            not 2<=len(pos)<=MAX_VERTICES or not np.isfinite(pos).all() or
            edges.dtype!=np.uint32 or edges.ndim!=2 or edges.shape[1]!=2 or
            not 1<=len(edges)<len(pos) or np.any(edges>=len(pos)) or
            not np.all(edges[:,1]==edges[:,0]+1) or
            not np.all(edges[1:,0]>edges[:-1,0]) or
            center.shape!=(2,) or not np.isfinite(center).all() or
            error.shape!=() or not 0<=float(error)<=MAX_FLOAT32_ERROR_MM):
        raise ValueError("Invalid GPU buffer")
    return pos,edges,center,float(error)


def make_canvas(pos,edges,center):
    import vispy
    vispy.use(app="pyside6")
    from vispy import scene
    canvas=scene.SceneCanvas(title="Pictronics — experimental GPU isolation snapshot (offline)",
                             size=(1200,800),keys="interactive",show=True,bgcolor="#182638")
    view=canvas.central_widget.add_view()
    view.camera=scene.PanZoomCamera(aspect=1)
    scene.visuals.Line(pos=pos,connect=edges,color="#56e0b2",width=1,
                       method="gl",antialias=False,parent=view.scene)
    # Work zero is drawn only when it lies within a reasonable display range.
    zero=-center
    extent=np.maximum(pos.max(axis=0)-pos.min(axis=0),0.001)
    if np.all(np.abs(zero)<=2*extent):
        marker=scene.visuals.Markers(parent=view.scene)
        marker.set_data(zero.reshape(1,2).astype(np.float32),face_color="#ffffff",size=6)
    lo=pos.min(axis=0)-extent*0.06
    hi=pos.max(axis=0)+extent*0.06
    view.camera.rect=(float(lo[0]),float(lo[1]),float(hi[0]-lo[0]),float(hi[1]-lo[1]))
    return canvas,view


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot",type=Path)
    parser.add_argument("--smoke",action="store_true")
    parser.add_argument("--frames",type=int,default=1,help="Number of captures for the smoke benchmark (1–20)")
    args=parser.parse_args()
    if not 1<=args.frames<=20:
        parser.error('--frames must be between 1 and 20')
    pos,edges,center,error=read_snapshot(args.snapshot)
    from vispy import app
    start=perf_counter()
    canvas,view=make_canvas(pos,edges,center)
    try:
        app.process_events()
        # Force a real context and shader draw, rather than trusting import.
        image=canvas.render()
        first_capture=perf_counter()-start
        if image.ndim!=3 or image.shape[2]<3:
            raise RuntimeError("Invalid GPU capture")
        # Identify the green isolation lines, not just a nonuniform image
        # or the white origin marker.
        rgb=image[:,:,:3].astype(np.int16)
        line_pixels=int(np.count_nonzero((rgb[:,:,1]-rgb[:,:,0]>60)&
                                         (rgb[:,:,1]-rgb[:,:,2]>20)))
        if not line_pixels:
            raise RuntimeError("GPU preview did not render isolation lines")
        capture_times=[]
        for _ in range(args.frames):
            capture_start=perf_counter()
            canvas.render()
            capture_times.append(perf_counter()-capture_start)
        canvas.set_current()
        from vispy.gloo import gl
        def info(token):
            value=gl.glGetParameter(token)
            return value.decode(errors="replace") if isinstance(value,bytes) else str(value)
        print("GPU PREVIEW "+json.dumps(dict(vertices=len(pos),segments=len(edges),
              float32_error_mm=error,first_capture_seconds=first_capture,
              line_pixels=line_pixels,capture_frames=args.frames,
              median_capture_seconds=median(capture_times),max_capture_seconds=max(capture_times),
              gl_version=info(gl.GL_VERSION),renderer=info(gl.GL_RENDERER),
              vendor=info(gl.GL_VENDOR),manufacturing_ready=False)),flush=True)
        if not args.smoke:
            app.run()
    finally:
        canvas.close()


if __name__=="__main__":
    main()
