import pytest
pytest.importorskip("numpy")
pytest.importorskip("shapely")
import numpy as np
from math import pi,cos,sin,sqrt
from pcb_studio.presentation.gpu_lod import camera_view,IsolationLOD,IsolationVisual
from pcb_studio.presentation.gpu_board import _line_batch


def test_view_aspect_and_pixel_scale():
    bounds,scale=camera_view((0,0,10,10),(200,100),2)
    assert scale==20
    assert bounds==pytest.approx((-5.8,-0.8,15.8,10.8))
    assert camera_view((0,0,10,10),(0,100),1) is None


def test_lod_and_culling_preserve_connectivity():
    p=tuple((cos(2*pi*i/8192),sin(2*pi*i/8192)) for i in range(8192))
    paths=(p+(p[0],),((-10.,0.),(10.,0.)),((50.,50.),(51.,51.)))
    b=_line_batch("isolation",paths)
    lod=IsolationLOD(b.pos.astype(np.float32),b.indices)
    assert lod.choose(1,0.0001)==0.064
    assert lod.choose(1000,0.0001)==0.
    assert len(lod.levels[0.064].pos)<len(b.pos)
    for t,level in lod.levels.items():
        selected,edges=level.select((-2,-2,2,2))
        assert selected==(0,1)
        assert np.all(edges[:,1]==edges[:,0]+1)
        assert len(edges)<len(level.edges)
        assert level.select((100,100,101,101))[1].size==0
        assert level.select((-100,-100,100,100))[1] is level.edges
    assert np.array_equal(lod.levels[0.].edges,b.indices)
    assert len(IsolationLOD(b.pos.astype(np.float32),b.indices,extra_budget=0).levels)==1


def test_visual_reuses_buffers_and_updates_only_selection():
    b=_line_batch("isolation",(((0.,0.),(1.,1.)),((9.,9.),(10.,10.))))
    class Visual:
        def __init__(self):
            self.calls=[]
        def set_data(self,**kw):
            self.calls.append(kw)
    v=Visual()
    c=IsolationVisual(v,IsolationLOD(b.pos.astype(np.float32),b.indices))
    c.update((-1,-1,2,2),10,0)
    c.update((-2,-2,3,3),10,0)
    assert len(v.calls)==1 and v.visible
    c.update((8,8,11,11),10,0)
    assert len(v.calls)==2 and "pos" not in v.calls[-1]
    c.update((20,20,21,21),10,0)
    assert not v.visible
    assert c.stats["submitted_segments"]==0


def test_hidden_level_change_reuploads_correct_vertices():
    p=tuple((cos(2*pi*i/8192),sin(2*pi*i/8192)) for i in range(8192))
    b=_line_batch("isolation",(p+(p[0],),))
    class Visual:
        def __init__(self):
            self.calls=[]
        def set_data(self,**kw):
            self.calls.append(kw)
    v=Visual()
    c=IsolationVisual(v,IsolationLOD(b.pos.astype(np.float32),b.indices))
    c.update((-2,-2,2,2),1,0)
    assert len(v.calls[-1]["pos"])<len(b.pos)
    c.update((20,20,21,21),1000,0)
    assert not v.visible
    c.update((-2,-2,2,2),1000,0)
    assert v.visible and len(v.calls[-1]["pos"])==len(b.pos)
