"""Offline planar CAM exchange; not machine instructions."""
from dataclasses import replace
from math import isfinite
from pcb_studio.domain.pcb import BoardOutline, outline_boards
from pcb_studio.infrastructure.cam.multi_tool_preview import ToolSpec
from pcb_studio.infrastructure.cam.cutout_preview import Tab
from pcb_studio.infrastructure.cam.job_preview import plan_job_preview


def plan_geometry_job(project, *, side, diameter, target, passes, overlap, cutter,
                 stock_margin, tab_anchors=(), tab_width=2.0, isolation_mode="legacy", progress=None,
                 residual_workers=1):
    """Choose one side without mirroring; model assumed rectangular stock."""
    if progress:
        progress('Checking CAM settings and stock')
    layers=tuple(layer for layer in project.copper if layer.side==side)
    if len(layers)!=1 or project.outline is None:
        raise ValueError("Select one imported copper side and supply an outline")
    stock=assumed_stock(project.outline,stock_margin)
    tabs=tuple(Tab(tuple(xy),tab_width) for xy in tab_anchors)
    job=plan_job_preview(replace(project,copper=layers),stock,
                         isolation_tools=(ToolSpec(diameter,passes,overlap,isolation_mode),),
                         target_width_mm=target,cutout_diameter_mm=cutter,tabs=tabs,progress=progress,
                         residual_workers=residual_workers)
    if progress:
        progress('Preparing CAM preview data')
    return describe_geometry_job(project,job,side=side,diameter=diameter,target=target,
        passes=passes,overlap=overlap,cutter=cutter,stock_margin=stock_margin,
        tab_anchors=tab_anchors,tab_width=tab_width,isolation_mode=isolation_mode),job


def describe_geometry_job(project,job,*,side,diameter,target,passes,overlap,cutter,
                          stock_margin,tab_anchors=(),tab_width=2.0, isolation_mode="legacy"):
    """Reconstruct the exchange data from an already validated local job."""
    if job.project_name!=project.name or job.copper_side!=side:
        raise ValueError("Cached job identity mismatch")
    if any(s.tool.mode!=isolation_mode for s in job.isolation.stages):
        raise ValueError("Cached isolation mode mismatch")
    stock=assumed_stock(project.outline,stock_margin)
    xs,ys=zip(*stock.exterior)
    x0,y0,x1,y1=min(xs),min(ys),max(xs),max(ys)
    stages=[]
    for s in job.stages:
        if s.operation=="isolation":
            paths=[r.coordinates for r in job.isolation.stages[s.source_index].rings]
            features=[]
        elif s.operation in ("drill","mill_slot"):
            refs=job.drilling.stages[s.source_index].features
            paths=[(r.feature.center,) if s.operation=="drill" else (r.feature.start,r.feature.end) for r in refs]
            features=[{"layer_index":r.layer_index,"feature_index":r.feature_index,
                       "plated":r.feature.plated} for r in refs]
        else:
            paths=job.cutout.internal_paths if s.operation=="cutout_internal" else job.cutout.exterior_paths
            features=[]
        stages.append({"operation":s.operation,"diameter_mm":s.diameter_mm,
                       "feature_count":s.feature_count,"cutting_xy_mm":s.cutting_xy_mm,
                       "paths":paths,"features":features})
    data = {"schema_version":1,"format":"offline-cam-geometry","units":"mm",
            "manufacturing_ready":False,"project":project.name,"side":side,
            "coordinate_system":"canonical board XY, unmirrored",
            "stock_bounds":[x0,y0,x1,y1],"stock_assumed":True,
            "settings":{"effective_isolation_diameter_mm":diameter,"target_width_mm":target,
                        "passes":passes,"overlap":overlap,"cutout_diameter_mm":cutter,
                        "isolation_mode":isolation_mode,
                        "stock_margin_mm":stock_margin,"tab_anchors":tab_anchors,"tab_width_mm":tab_width},
            "stages":stages,"tab_gaps":job.cutout.tab_gaps,
            "isolation_passes":[{"pass":r.pass_index+1,"valid_paths":r.valid_paths,
                "selected_paths":r.selected_paths,"clipped_contours":r.clipped_contours,
                "omitted_contours":r.omitted_contours}
                for s in job.isolation.stages for r in s.pass_reports],
            "isolation_residual_mm2":job.isolation.residual_mm2,
            "diagnostics":[{"code":d.code,"detail":d.detail} for d in job.diagnostics]}

    return data


def geometry_job(project, **settings):
    return plan_geometry_job(project, **settings)[0]


def assumed_stock(outline,stock_margin):
    """Shared nominal rectangular stock model for preview and tab editor."""
    if outline is None or not isfinite(stock_margin) or stock_margin<=0:
        raise ValueError("Outline and positive modeled stock margin required")
    xs,ys=zip(*(xy for board in outline_boards(outline) for xy in board.exterior))
    x0,y0,x1,y1=min(xs)-stock_margin,min(ys)-stock_margin,max(xs)+stock_margin,max(ys)+stock_margin
    return BoardOutline("assumed rectangular stock",((x0,y0),(x1,y0),(x1,y1),(x0,y1),(x0,y0)))
