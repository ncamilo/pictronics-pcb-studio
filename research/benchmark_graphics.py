"""Offline graphics benchmark: equal CAM, isolated processes, sampled RSS.

Run locally with a native Qt desktop for OpenGL. No CNC or uploads.
CPU-only can run with --headless. Both modes include CPU board buffers,
because the embedded Studio retains them for fallback.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
import tempfile
from threading import Event, Thread, Lock
from math import isclose
from time import perf_counter


def phase(name,**metrics):
    print('GRAPHICS PHASE '+json.dumps(dict(phase=name,**metrics)),flush=True)


def diagnostic_tail(path,limit=65536):
    with Path(path).open('rb') as f:
        f.seek(0,2)
        size=f.tell()
        f.seek(max(0,size-limit))
        output=f.read().decode('utf-8',errors='replace')
    events=[]
    for line in output.splitlines():
        if line.startswith('GRAPHICS PHASE '):
            try:
                events.append(json.loads(line.removeprefix('GRAPHICS PHASE ')))
            except ValueError:
                pass
    return dict(last_phase=events[-1]['phase'] if events else None,
                phases=events[-64:],log_tail=output,log_truncated=size>limit)


def cpu_model():
    if platform.system()=='Windows':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,r'HARDWARE\\DESCRIPTION\\System\\CentralProcessor\\0') as key:
                return winreg.QueryValueEx(key,'ProcessorNameString')[0].strip()
        except OSError:
            pass
    if platform.system()=='Linux':
        try:
            for line in Path('/proc/cpuinfo').read_text().splitlines():
                if line.startswith('model name'):
                    return line.split(':',1)[1].strip()
        except OSError:
            pass
    return platform.processor() or platform.machine()



class MemorySampler:
    """Process RSS snapshots and sampled peak, not VRAM or exact OS peak."""
    def __init__(self):
        try:
            import psutil
        except ImportError as exc:
            raise RuntimeError('Install the benchmark extra: pip install -e ".[benchmark]"') from exc
        self.process=psutil.Process()
        self.total_ram_bytes=psutil.virtual_memory().total
        self.cpu_logical=psutil.cpu_count()
        self.stop_event=Event()
        self.peak=0
        self.lock=Lock()
        self.thread=Thread(target=self.sample,daemon=True)
        self.baseline=self.rss()

    def rss(self):
        value=self.process.memory_info().rss
        with self.lock:
            self.peak=max(self.peak,value)
        return value

    def sample(self):
        while not self.stop_event.wait(0.02):
            self.rss()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self,*_):
        self.stop_event.set()
        self.thread.join()
        self.rss()


def load_geometry(args):
    from pcb_studio.domain.work_frame import WorkFrame
    if not args.project:
        from benchmark_board_render import fixture
        p,cam=fixture(args.vertices)
        return p,cam,WorkFrame(),{"kind":"synthetic","load_seconds":0.0}
    from benchmark_project import read_project
    from pcb_studio.infrastructure.cam import project_file as pf
    t=perf_counter()
    record=read_project(args.project)
    project=pf.import_sources(record["name"],record["sources"])
    imported=perf_counter()-t
    settings=dict(record["cam"])
    settings["tab_anchors"]=tuple(tuple(p) for p in settings["tab_anchors"])
    if args.mode:
        settings["isolation_mode"]=args.mode
    cam,_,status,seconds=pf.plan_cached_cam(project,record["sources"],**settings)
    frame_data=record.get("work_frame")
    frame=WorkFrame(tuple(frame_data["origin"]),frame_data["mirror"]) if frame_data else WorkFrame()
    return project,cam,frame,dict(kind="project",import_seconds=imported,
        cam_seconds=seconds,cache_status=status,mode=settings.get("isolation_mode","legacy"),
        diagnostics=[d["code"] for d in cam["diagnostics"]])


def geometry_identity(project,cam,frame):
    import numpy as np
    # Hash canonical geometry without including source names or filenames.
    h=hashlib.sha256()
    def add(value):
        h.update(repr(value).encode("utf-8"))
        h.update(b"\0")
    def points(path):
        arr=np.asarray(path,dtype="<f8")
        add(arr.shape)
        h.update(arr.tobytes())
    from pcb_studio.domain.pcb import outline_boards
    for board in outline_boards(project.outline):
        add(("outline",len(board.holes)))
        points(board.exterior)
        for ring in board.holes:
            points(ring)
    for layer in project.copper:
        add(("copper",layer.side,len(layer.polygons)))
        for p in layer.polygons:
            add(("polygon",len(p.holes)))
            points(p.exterior)
            for ring in p.holes:
                points(ring)
    for layer in project.drills:
        add(layer.drills)
        add(layer.slots)
    add(frame)
    add(tuple(cam["stock_bounds"]))
    for gap in cam["tab_gaps"]:
        points(gap)
    stages=[]
    for stage in cam["stages"]:
        paths=stage["paths"]
        add((stage["operation"],len(paths)))
        for p in paths:
            points(p)
        stages.append(dict(operation=stage["operation"],paths=len(paths),
                           vertices=sum(map(len,paths))))
    return dict(sha256=h.hexdigest(),stages=stages,
                vertices=sum(s["vertices"] for s in stages),
                isolation_vertices=sum(s["vertices"] for s in stages if s["operation"]=="isolation"))


def image_metrics(reference,image):
    import numpy as np
    from PySide6.QtGui import QImage
    def rgb(pixmap):
        q=pixmap.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        return np.frombuffer(q.constBits(),dtype=np.uint8).reshape(q.height(),q.bytesPerLine())[:,:q.width()*4].reshape(q.height(),q.width(),4)[:,:,:3].copy()
    a,b=rgb(reference),rgb(image)
    delta=np.abs(a.astype(np.int16)-b.astype(np.int16))
    return dict(changed_pixel_fraction=float(np.mean(np.any(delta>0,axis=2))),
                mean_channel_difference=float(delta.mean()))


def run_engine(args,mem):
    phase('dependencies')
    from PySide6.QtWidgets import QApplication,QStackedWidget
    from PySide6.QtCore import qVersion
    from pcb_studio.presentation.board_widget import BoardWidget
    from pcb_studio.infrastructure.persistence.performance import system_info
    from pcb_studio.presentation.graphics_policy import SOFTWARE_RENDERERS
    if args.headless:
        os.environ["QT_QPA_PLATFORM"]="offscreen"
    phase('qt_application')
    app=QApplication.instance() or QApplication([])
    phase('load_geometry')
    t=perf_counter()
    project,cam,frame,load=load_geometry(args)
    load["total_seconds"]=perf_counter()-t
    identity=geometry_identity(project,cam,frame)
    from pcb_studio.domain.pcb import outline_boards
    geometry_counts=dict(boards=len(outline_boards(project.outline)),
        copper=[dict(side=l.side,polygons=len(l.polygons),
                     vertices=sum(len(p.exterior)+sum(map(len,p.holes)) for p in l.polygons),
                     holes=sum(len(p.holes) for p in l.polygons)) for l in project.copper],
        drills=sum(len(l.drills) for l in project.drills),slots=sum(len(l.slots) for l in project.drills))
    phase('geometry_loaded',counts=geometry_counts,cam_vertices=identity['vertices'])
    checkpoints={"geometry":mem.rss()}
    stack=QStackedWidget()
    stack.resize(1200,800)
    board=BoardWidget()
    stack.addWidget(board)
    stack.show()
    app.processEvents()
    gpu=None
    try:
        phase('cpu_project_prepare')
        t=perf_counter()
        board.set_project(project)
        project_prepare=perf_counter()-t
        phase('cpu_cam_prepare')
        t=perf_counter()
        board.set_cam(cam)
        board.set_work_frame(frame)
        if "side" in cam:
            board.hidden_layers.update(("copper",i) for i,l in enumerate(project.copper)
                                       if l.side!=cam["side"])
        cam_prepare=perf_counter()-t
        checkpoints["cpu_buffers"]=mem.rss()
        gl=None
        gpu_prepare=0.0
        gpu_preparation_profile=[]
        gpu_mesh_profile=[]
        gpu_array_memory=None
        gpu_cache_repeat=None
        if args.engine=="gpu":
            from pcb_studio.presentation.embedded_gpu import EmbeddedGPUView
            t=perf_counter()
            events=[]
            def timed_phase(name,**metrics):
                elapsed=perf_counter()-t
                events.append(dict(phase=name,elapsed_seconds=elapsed,**metrics))
                phase(name,elapsed_seconds=elapsed,**metrics)
            gpu=EmbeddedGPUView(stack,project,cam,frame,board.hidden_layers,board=board,diagnostic=timed_phase)
            gpu_prepare=perf_counter()-t
            events.append(dict(phase='gpu_preparation_complete',elapsed_seconds=gpu_prepare))
            for a,b in zip(events,events[1:]):
                gpu_preparation_profile.append(a|{'until_next_seconds':b['elapsed_seconds']-a['elapsed_seconds']})
            gpu_mesh_profile=[event for event in events if event['phase']=='gpu_mesh_timing']
            gpu_array_memory=next((e for e in events if e['phase']=='gpu_prepared'),None)
            if args.gpu_cache_compare:
                # Recreate the native widget in the same process with warmed
                # libraries. Preserve cold timings and use the warm view for capture.
                gpu.close()
                stack.setCurrentWidget(board)
                app.processEvents()
                gpu=None
                events=[]
                t=perf_counter()
                gpu=EmbeddedGPUView(stack,project,cam,frame,board.hidden_layers,board=board,diagnostic=timed_phase)
                gpu_cache_repeat=dict(seconds=perf_counter()-t,events=events)
                gpu_cache_repeat["scene_hit"]=any(e["phase"]=="gpu_scene_cache" and e["status"]=="hit" for e in events)
                gpu_cache_repeat["lod_hit"]=any(e["phase"]=="gpu_lod_cache" and e["status"]=="hit" for e in events)
            phase('gpu_identification')
            gpu.canvas.set_current()
            from vispy.gloo import gl as gl_api
            def info(token):
                val=gl_api.glGetParameter(token)
                return val.decode(errors="replace") if isinstance(val,bytes) else str(val)
            renderer=info(gl_api.GL_RENDERER)
            gl=dict(version=info(gl_api.GL_VERSION),renderer=renderer,
                    vendor=info(gl_api.GL_VENDOR),
                    known_software=any(s in renderer.lower() for s in SOFTWARE_RENDERERS))
            checkpoints["gpu_buffers"]=mem.rss()
        app.processEvents()
        plot=board.plot_rect()
        xmin,ymin,xmax,ymax=board.viewport.bounds
        fit_center=((xmin+xmax)/2,(ymin+ymax)/2)
        base_scale=board.viewport.scale(plot)
        target=next((frame.to_work(p[0]) for s in cam["stages"] if s["operation"]=="isolation"
                     for p in s["paths"] if len(p)>1),fit_center)
        results=[]
        board.profile_paint=(gpu is None)
        board.isolation_raster_mode=args.cpu_raster
        # Match the work-space center and logical pixels/mm; CPU has plot
        # margins and text while OpenGL occupies the entire native widget.
        # A 2-pixel pan per frame exercises navigation and buffer selection.
        for zoom in (1,8,64):
            phase('capture',zoom=zoom,engine=args.engine)
            center=fit_center if zoom==1 else target
            scale=base_scale*zoom
            timings=[]
            captures=[]
            paint_profiles=[]
            reference=None
            for i in range(args.frames):
                tick=perf_counter()
                cx=center[0]+2*i/scale
                cy=center[1]-i/scale
                if gpu is None:
                    board.viewport.zoom=float(zoom)
                    board.viewport.pan=((fit_center[0]-cx)*scale,(cy-fit_center[1])*scale)
                    before_capture=perf_counter()
                    image=board.grab()
                    if image.isNull():
                        raise RuntimeError("Empty QPainter capture")
                    width,height=image.width(),image.height()
                else:
                    w,h=map(float,gpu.view.size)
                    ox,oy=map(float,gpu.center)
                    gpu.view.camera.rect=(cx-ox-w/(2*scale),cy-oy-h/(2*scale),w/scale,h/scale)
                    gpu.update_lod()
                    before_capture=perf_counter()
                    image=gpu.canvas.render()
                    if image.ndim!=3 or not image.size:
                        raise RuntimeError("Empty OpenGL capture")
                    height,width=image.shape[:2]
                end=perf_counter()
                timings.append(end-tick)
                captures.append(end-before_capture)
                # Check memory outside the measured interval.
                mem.rss()
                if gpu is None:
                    paint_profiles.append(dict(board.last_paint_profile))
                    if args.raster_compare and i==0:
                        reference=image
            stats=board.last_render_stats if gpu is None else [c.stats for c in gpu.controllers]
            results.append(dict(zoom=zoom,frames=args.frames,first_seconds=timings[0],
                  median_seconds=median(timings),max_seconds=max(timings),
                  median_capture_seconds=median(captures),width=width,height=height,
                  logical_pixels_per_mm=scale,render_stats=stats,
                  paint_profile_seconds={k:median([p.get(k,0.) for p in paint_profiles])
                                         for k in sorted({k for p in paint_profiles for k in p})}))
            if gpu is None and args.raster_compare:
                from pcb_studio.presentation.raster_strokes import RASTER_MODES
                variants=[dict(mode="path",median_seconds=median(timings),
                    isolation_draw_seconds=median([sum(v for k,v in p.items()
                        if k.endswith("_isolation_draw")) for p in paint_profiles]),
                    changed_pixel_fraction=0.,mean_channel_difference=0.)]
                try:
                    for method in RASTER_MODES[1:]:
                        phase('raster_compare',zoom=zoom,mode=method)
                        board.isolation_raster_mode=method
                        times=[]
                        strokes=[]
                        quality={}
                        for i in range(args.frames):
                            tick=perf_counter()
                            cx=center[0]+2*i/scale
                            cy=center[1]-i/scale
                            board.viewport.pan=((fit_center[0]-cx)*scale,(cy-fit_center[1])*scale)
                            image=board.grab()
                            times.append(perf_counter()-tick)
                            strokes.append(sum(v for k,v in board.last_paint_profile.items()
                                               if k.endswith("_isolation_draw")))
                            if i==0:
                                quality=image_metrics(reference,image)
                        variants.append(dict(mode=method,median_seconds=median(times),
                                             isolation_draw_seconds=median(strokes),**quality))
                finally:
                    board.isolation_raster_mode="path"
                results[-1]["raster_comparison"]=variants
        checkpoints["after_captures"]=mem.rss()
        return dict(status="ok",engine=args.engine,system=system_info()|{
                    "cpu_model":cpu_model(),"python":platform.python_version(),"qt":qVersion(),
                    "qt_platform":app.platformName(),"logical_cpus":mem.cpu_logical,
                    "physical_ram_bytes":mem.total_ram_bytes},
                    geometry=identity,geometry_counts=geometry_counts,load=load,graphics=gl,
                    project_prepare_seconds=project_prepare,cam_prepare_seconds=cam_prepare,
                    gpu_additional_prepare_seconds=gpu_prepare,
                    gpu_preparation_profile=gpu_preparation_profile,gpu_mesh_profile=gpu_mesh_profile,
                    gpu_cache_repeat=gpu_cache_repeat,gpu_array_memory=gpu_array_memory,
                    cpu_raster_mode=args.cpu_raster,
                    cpu_buffers_retained=True,grid_enabled=board.show_grid,
                    views=results,rss_checkpoints_bytes=checkpoints,
                    device_pixel_ratio=board.devicePixelRatioF(),
                    manufacturing_ready=False)
    finally:
        if gpu is not None:
            gpu.close()
        stack.close()


def child(args):
    # Start before importing NumPy/Qt or loading geometry.
    phase('memory_sampler')
    with MemorySampler() as mem:
        result=run_engine(args,mem)
    phase('report')
    result["memory"]=dict(baseline_rss_bytes=mem.baseline,
                          sampled_peak_rss_bytes=mem.peak,
                          sample_interval_seconds=0.02,
                          final_rss_bytes=mem.rss(),vram_measured=False)
    Path(args.output).write_text(json.dumps(result,indent=2),encoding="utf-8")


def compare(cpu,gpu):
    if cpu.get("status")!="ok" or gpu.get("status")!="ok":
        return {"comparable":False,"reason":"One engine did not complete"}
    if cpu["geometry"]!=gpu["geometry"]:
        return {"comparable":False,"reason":"Canonical geometry differs"}
    if (cpu["system"]["qt_platform"]!=gpu["system"]["qt_platform"] or
            cpu["device_pixel_ratio"]!=gpu["device_pixel_ratio"]):
        return {"comparable":False,"reason":"Qt platform or pixel density differs"}
    if len(cpu["views"])!=len(gpu["views"]) or any(
            a["zoom"]!=b["zoom"] or a["frames"]!=b["frames"] or
            not isclose(a["logical_pixels_per_mm"],b["logical_pixels_per_mm"],rel_tol=1e-9)
            for a,b in zip(cpu["views"],gpu["views"])):
        return {"comparable":False,"reason":"Capture view scale or frame count differs"}
    return dict(comparable=True,geometry_equal=True,
                gpu_additional_peak_rss_bytes=gpu["memory"]["sampled_peak_rss_bytes"]-
                                              cpu["memory"]["sampled_peak_rss_bytes"],
                views=[dict(zoom=a["zoom"],cpu_seconds=a["median_seconds"],
                            gpu_seconds=b["median_seconds"],
                            cpu_over_gpu=a["median_seconds"]/b["median_seconds"])
                       for a,b in zip(cpu["views"],gpu["views"])])


def run_parent(args):
    engines=("cpu","gpu") if args.engine=="both" else (args.engine,)
    report=dict(schema_version=1,manufacturing_ready=False,engines={},
        notes=["Capture plus camera update; not displayed FPS or end-to-end input latency.",
               "Same source geometry and work scale; overlays and margins differ.",
               "RSS includes native allocations and retained CPU buffers, not dedicated VRAM.",
               "Disposable cache; second engine may load warm geometry.",
               "CPU paint phase instrumentation adds small timing overhead; medians need not sum exactly.",
               "Error logs may contain local paths or geometry diagnostics; review before sharing."])
    with tempfile.TemporaryDirectory(prefix="pcb-graphics-benchmark-") as tmp:
        env=dict(os.environ,PCB_STUDIO_CACHE_DIR=str(Path(tmp)/"cache"),
                 PCB_STUDIO_DISABLE_CACHE="0",PCB_STUDIO_DISABLE_PERF_HISTORY="1")
        for engine in engines:
            path=Path(tmp)/(engine+".json")
            cmd=[sys.executable,"-X","faulthandler",str(Path(__file__).resolve()),"--child","--engine",engine,
                 "--vertices",str(args.vertices),"--frames",str(args.frames),"--output",str(path)]
            if args.project:
                cmd.append(str(Path(args.project).resolve()))
            if args.mode:
                cmd.extend(("--mode",args.mode))
            if args.headless:
                cmd.append("--headless")
            cmd.extend(("--cpu-raster",args.cpu_raster))
            if args.gpu_cache_compare and engine=="gpu":
                cmd.append("--gpu-cache-compare")
            if args.raster_compare and engine=="cpu":
                cmd.append("--raster-compare")
            print(f"Measuring {engine.upper()} in a separate process...",flush=True)
            log=Path(tmp)/(engine+".log")
            try:
                with log.open("wb") as stream:
                    p=subprocess.run(cmd,env=env,timeout=args.timeout,check=False,
                                     stdout=stream,stderr=subprocess.STDOUT)
                if p.returncode or not path.exists():
                    result=dict(status="failed",exit_code=p.returncode)
                else:
                    result=json.loads(path.read_text(encoding="utf-8"))
            except subprocess.TimeoutExpired:
                result=dict(status="timeout",timeout_seconds=args.timeout)
            except (OSError,ValueError) as exc:
                result=dict(status="failed",reason=str(exc))
            if log.exists():
                diag=diagnostic_tail(log)
                if result["status"]!="ok":
                    result["diagnostic"]=diag
                    print(diag["log_tail"],flush=True)
                else:
                    result["phases"]=diag["phases"]
            report["engines"][engine]=result
    if len(engines)==2:
        report["comparison"]=compare(report["engines"]["cpu"],report["engines"]["gpu"])
    Path(args.output).write_text(json.dumps(report,indent=2),encoding="utf-8")
    print("GRAPHICS BENCHMARK "+json.dumps(report),flush=True)
    if not any(v["status"]=="ok" for v in report["engines"].values()):
        return 1
    if args.require_all and (any(v["status"]!="ok" for v in report["engines"].values()) or
                             not report.get("comparison",{}).get("comparable",True)):
        return 1
    return 0


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("project",nargs="?",help="Project JSON or ZIP; omit for synthetic geometry")
    p.add_argument("--engine",choices=("cpu","gpu","both"),default="both")
    p.add_argument("--mode",choices=("fixed","adaptive","legacy"))
    p.add_argument("--vertices",type=int,default=1_000_000)
    p.add_argument("--frames",type=int,default=5)
    p.add_argument("--headless",action="store_true")
    p.add_argument("--gpu-cache-compare",action="store_true",help="Measure a second GPU preparation using the disposable cache")
    p.add_argument("--raster-compare",action="store_true",help="Compare six alternate CPU isolation stroke methods")
    p.add_argument("--cpu-raster",choices=("path","thin_noaa","polyline"),default="path",help="CPU baseline stroke; use thin_noaa to match Studio default")
    p.add_argument("--output",default="benchmark-graphics.json")
    p.add_argument("--timeout",type=int,default=900,help="Maximum seconds per process")
    p.add_argument("--require-all",action="store_true")
    p.add_argument("--child",action="store_true",help=argparse.SUPPRESS)
    args=p.parse_args()
    if not 1<=args.frames<=30 or not 1<=args.timeout<=3600:
        p.error("frames must be 1–30 and timeout 1–3600")
    if args.raster_compare and args.cpu_raster!="path":
        p.error("--raster-compare requires --cpu-raster path for the reference")
    if args.headless and args.engine!="cpu":
        p.error("--headless is CPU-only")
    if args.child:
        child(args)
        return 0
    return run_parent(args)

if __name__=="__main__":
    raise SystemExit(main())
