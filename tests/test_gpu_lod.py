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


def test_full_level_shares_scene_arrays_and_zero_budget_skips_float64(monkeypatch):
    from pcb_studio.presentation.render_buffers import PathBuffer
    b=_line_batch("isolation",(((0.,0.),(1.,1.)),((9.,9.),(10.,10.))))
    pos=b.pos.astype(np.float32)
    def fail(*a,**kw):
        raise AssertionError("No float64 path copy needed for full level")
    monkeypatch.setattr(PathBuffer,"from_paths",fail)
    lod=IsolationLOD(pos,b.indices,extra_budget=0)
    full=lod.levels[0.]
    assert full.pos is pos and full.edges is b.indices
    assert full.bounds.tolist()==[[0.,0.,1.,1.],[9.,9.,10.,10.]]
    assert full.edge_offsets.tolist()==[0,1,2]
    assert full.bounds.dtype==np.float64


@pytest.mark.parametrize("edges",[
    [[0,1],[1,2],[4,5]], # gap greater than one omitted edge
    [[0,1],[2,3],[4,4]], # invalid segment
    [[0,1],[2,3],[2,3],[4,5]], # duplicate
    [[0,1],[3,4],[4,5]], # skipped singleton
])
def test_shared_level_rejects_invalid_connectivity(edges):
    from pcb_studio.presentation.gpu_lod import level_from_arrays
    with pytest.raises(ValueError):
        level_from_arrays(np.zeros((6,2),np.float32),np.asarray(edges,np.uint32))
