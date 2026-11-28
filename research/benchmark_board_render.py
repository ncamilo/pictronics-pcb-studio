"""Measure the existing CPU QPainter renderer, not CAM or CNC execution.

Synthetic 12-board geometry with open and closed CAM paths. Offscreen
Qt raster capture is a reproducible baseline, not interactive GPU FPS.
"""
import argparse
import json
import os
from math import cos,sin,pi,ceil
from statistics import median
from time import perf_counter

from PySide6.QtWidgets import QApplication
from PySide6.QtCore import qVersion
from pcb_studio.domain.pcb import PCBProject,BoardOutline,PanelOutline,CopperLayer,CopperPolygon
from pcb_studio.domain.work_frame import WorkFrame
from pcb_studio.presentation.board_widget import BoardWidget


def fixture(vertices):
    if not 1200<=vertices<=2_000_000:
        raise ValueError("Expected 1200 to 2000000 synthetic vertices")
    boards=[]
    pads=[]
    paths=[]
    n=max(8,ceil(vertices/240)-1)
    for row in range(3):
        for col in range(4):
            x,y=col*32.,row*24.
            ring=((x,y),(x+28,y),(x+28,y+20),(x,y+20),(x,y))
            boards.append(BoardOutline("synthetic",ring))
            for i in range(20):
                cx,cy=x+3+(i%5)*5,y+3+(i//5)*4.5
                pad=tuple((cx+0.6*cos(2*pi*k/32),cy+0.6*sin(2*pi*k/32)) for k in range(32))
                pads.append(CopperPolygon(pad+(pad[0],)))
                sweep=1.5*pi if i%5==0 else 2*pi
                pts=tuple((cx+1.2*cos(sweep*k/n),cy+1.2*sin(sweep*k/n)) for k in range(n+1))
                if i%5!=0:
                    pts=pts[:-1]+(pts[0],)
                paths.append(pts)
    project=PCBProject("render benchmark",(CopperLayer("synthetic","bottom",tuple(pads)),),
                       outline=PanelOutline("synthetic",tuple(boards)))
    cam=dict(stages=[dict(operation="isolation",paths=tuple(paths))],
             stock_bounds=(-3.,-3.,127.,71.),tab_gaps=[])
    return project,cam


def benchmark(vertices,frames,*,visual_lod=True,visual_culling=True):
    if not 1<=frames<=20:
        raise ValueError("Expected 1 to 20 frames per view")
    os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
    app=QApplication.instance() or QApplication([])
    project,cam=fixture(vertices)
    widget=BoardWidget(visual_lod=visual_lod,visual_culling=visual_culling)
    widget.resize(1200,800)
    start=perf_counter()
    widget.set_project(project)
    project_seconds=perf_counter()-start
    start=perf_counter()
    widget.set_cam(cam)
    cam_seconds=perf_counter()-start
    results=[]
    for label,zoom,mirror in (("fit",1.,"none"),("zoom_8x",8.,"none"),("mirrored_fit",1.,"x"),("zoom_64x",64.,"none")):
        widget.set_work_frame(WorkFrame((124.,0.) if mirror=="x" else (0.,0.),mirror))
        widget.viewport.zoom=zoom
        if label=="zoom_64x":
            # Center on the first actual isolation vertex, not an empty gap.
            from PySide6.QtCore import QRectF
            target=QRectF(*widget.plot_rect()).center()
            current=widget.screen_at(cam["stages"][0]["paths"][0][0])
            widget.viewport.translate(target.x()-current.x(),target.y()-current.y())
        pan=widget.viewport.pan
        times=[]
        for i in range(frames):
            widget.viewport.pan=(pan[0]+float(i*2),pan[1]+float(i))
            start=perf_counter()
            image=widget.grab()
            times.append(perf_counter()-start)
            assert not image.isNull() and image.width()>=1200
        if label=="zoom_64x" and visual_lod and visual_culling:
            assert widget.last_render_stats[0]["visible_paths"]>0
        results.append(dict(view=label,frames=frames,first_seconds=times[0],
                            median_seconds=median(times),max_seconds=max(times),
                            render_stats=widget.last_render_stats))
    metrics=widget.render_metrics()
    widget.close()
    return dict(renderer=("QPainter raster LOD+culling" if visual_culling else "QPainter raster LOD")
                if visual_lod else "QPainter raster reference",qt_version=qVersion(),platform=app.platformName(),
                width=1200,height=800,boards=12,paths=len(cam["stages"][0]["paths"]),
                vertices=sum(map(len,cam["stages"][0]["paths"])),
                project_prepare_seconds=project_seconds,cam_prepare_seconds=cam_seconds,
                views=results,buffers=metrics,manufacturing_ready=False)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vertices",type=int,default=1000000)
    parser.add_argument("--frames",type=int,default=3)
    parser.add_argument("--compare",action="store_true",help="Measure full-resolution reference and LOD")
    args=parser.parse_args()
    if args.compare:
        reference=benchmark(args.vertices,args.frames,visual_lod=False,visual_culling=False)
        print("BOARD RENDER REFERENCE "+json.dumps(reference),flush=True)
        print("BOARD RENDER LOD ONLY "+json.dumps(benchmark(args.vertices,args.frames,visual_culling=False)),flush=True)
    print("BOARD RENDER BENCHMARK "+json.dumps(benchmark(args.vertices,args.frames)),flush=True)
