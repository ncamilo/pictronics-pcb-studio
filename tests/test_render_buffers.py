import pytest
pytest.importorskip("numpy")
pytest.importorskip("shapely")
pytest.importorskip("PySide6")
import numpy as np
from math import cos,sin,pi
from shapely.geometry import LineString
from pcb_studio.presentation.render_buffers import PathBuffer,choose_tolerance,PIXEL_TOLERANCE,path_bounds,visible_indices
from pcb_studio.presentation.board_widget import BoardWidget
from pcb_studio.domain.work_frame import WorkFrame
from test_desktop_preview import app,window
from test_desktop_import import load


def circle(n=4096):
    p=tuple((5+cos(2*pi*i/n),5+sin(2*pi*i/n)) for i in range(n))
    return p+(p[0],)


def test_buffer_offsets_markers_and_readonly():
    paths=(((1.,2.),),((3.,4.),(4.,5.)),circle(64))
    b=PathBuffer.from_paths(paths)
    assert b.offsets.tolist()==[0,1,3,68]
    assert b.vertices.dtype==np.float64
    assert not b.vertices.flags.writeable and not b.offsets.flags.writeable
    assert [p.tolist() for p in b.paths()]==[np.asarray(p).tolist() for p in paths]
    with pytest.raises(ValueError):
        b.vertices[0,0]=0


def test_lod_preserves_endpoints_and_independent_paths():
    p=circle()
    paths=(p,p[:1025],((8.,9.),),((0.,0.),(0.001,0.),(0.,0.001),(0.,0.)))
    b=PathBuffer.from_paths(paths)
    for t in (0.001,0.004,0.016,0.064):
        lod=b.simplified(t)
        assert len(lod.vertices)<len(b.vertices)
        for source,simplified in zip(b.paths(),lod.paths()):
            assert np.array_equal(source[0],simplified[0])
            assert np.array_equal(source[-1],simplified[-1])
            if len(source)>1:
                assert LineString(source).hausdorff_distance(LineString(simplified))<=t+1e-9
            if len(source)>3 and np.array_equal(source[0],source[-1]):
                assert len(simplified)>=4
        assert len(lod.offsets)==len(b.offsets)


def test_lod_selection_and_device_pixels():
    for scale in (0.5,1.,8.,32.,100.,1000.):
        for dpr in (1.,2.):
            assert choose_tolerance(scale,dpr)*scale*dpr<=PIXEL_TOLERANCE
    assert choose_tolerance(1000)==0
    assert choose_tolerance(8,2)<=choose_tolerance(8,1)


def test_board_lod_keeps_canonical_geometry_and_view_changes(window,app):
    assert load(window)
    b=BoardWidget()
    b.resize(1000,700)
    b.set_project(window.project)
    p=circle(8192)
    data=dict(stages=[dict(operation="isolation",paths=(p,p[:4097]))],
              stock_bounds=(-3.,-3.,33.,23.),tab_gaps=[])
    b.set_cam(data)
    cached=b._cam_buffers
    assert b.cam is data and b.cam["stages"][0]["paths"][0] is p
    assert b.cam_render_path(0,1) is not b._cam_paths[0]
    assert b.cam_render_path(0,1000) is b._cam_paths[0]
    for mirror in ("none","x","y"):
        b.set_work_frame(WorkFrame((30.,20.),mirror))
        b.viewport.translate(5,-8)
        assert not b.grab().isNull()
        assert b._cam_buffers is cached
        assert b.world_at(b.screen_at((5.,5.)))==pytest.approx((5.,5.))
    b.set_project(window.project)
    assert b._cam_buffers==() and b._cam_lods==()
    b.close()


def test_culling_bounds_crossing_touching_and_singletons():
    paths=(((-10.,0.),(10.,0.)),((2.,2.),(3.,3.)),((1.,1.),),
           ((-4.,-4.),(-3.,-3.)),((1.,-2.),(1.,2.)))
    bounds=path_bounds(PathBuffer.from_paths(paths))
    assert bounds.tolist()==[[-10.,0.,10.,0.],[2.,2.,3.,3.],[1.,1.,1.,1.],
                             [-4.,-4.,-3.,-3.],[1.,-2.,1.,2.]]
    assert not bounds.flags.writeable
    assert visible_indices(bounds,(-1.,-1.,1.,1.)).tolist()==[0,2,4]
    assert visible_indices(bounds,(20.,20.,21.,21.)).tolist()==[]


@pytest.mark.parametrize("mirror",["none","x","y"])
def test_culling_preserves_view_and_crossing_paths(window,app,mirror):
    from PySide6.QtCore import QRectF
    assert load(window)
    b=BoardWidget()
    b.resize(1000,700)
    b.set_project(window.project)
    p=circle(8192)
    crossing=((-100.,5.),(100.,5.))
    marker=((5.,5.),)
    off=tuple((x+50,y+50) for x,y in p)
    data=dict(stages=[dict(operation="isolation",paths=(p,crossing,marker,off))],
              stock_bounds=(-3.,-3.,60.,60.),tab_gaps=[])
    b.set_cam(data)
    b.set_work_frame(WorkFrame((30.,20.),mirror))
    b.viewport.zoom=64
    center=QRectF(*b.plot_rect()).center()
    current=b.screen_at((5.,5.))
    b.viewport.translate(center.x()-current.x(),center.y()-current.y())
    scale=b.viewport.scale(b.plot_rect())
    view=b.visible_board_bounds(QRectF(*b.plot_rect()),scale)
    assert view[0]<5<view[2] and view[1]<5<view[3]
    cached=b._cam_culling
    path,markers=b.visible_cam_path(0,scale,view)
    assert markers[0].tolist()==[5.,5.]
    assert path.boundingRect().left()<=-100 and path.boundingRect().right()>=100
    assert b.last_render_stats[-1]["visible_paths"]==3
    optimized=b.grab().toImage()
    b.visual_culling=False
    reference=b.grab().toImage()
    assert optimized==reference
    assert b._cam_culling is cached and b.cam is data
    b.set_project(window.project)
    assert b._cam_culling==()
    b.close()
