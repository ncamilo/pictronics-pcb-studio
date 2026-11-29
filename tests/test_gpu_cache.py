import pytest
pytest.importorskip("numpy")
pytest.importorskip("shapely")
import numpy as np
from pcb_studio.domain.work_frame import WorkFrame
from pcb_studio.presentation import gpu_cache as gc
from pcb_studio.presentation import gpu_board as gb
from pcb_studio.infrastructure.cam import project_cache as pc
from test_gpu_board import fixture


@pytest.fixture
def root(tmp_path,monkeypatch):
    monkeypatch.setenv("PCB_STUDIO_CACHE_DIR",str(tmp_path))
    monkeypatch.delenv("PCB_STUDIO_DISABLE_CACHE",raising=False)
    return tmp_path


def same(a,b):
    assert np.array_equal(a[1],b[1]) and a[2]==b[2]
    assert len(a[0])==len(b[0])
    assert all(x.style==y.style and np.array_equal(x.pos,y.pos) and
               np.array_equal(x.indices,y.indices) for x,y in zip(a[0],b[0]))


def test_scene_warm_no_triangulation(root,monkeypatch):
    p,c=fixture()
    frame=WorkFrame((1.,2.),"x")
    a=gc.cached_board(p,c,frame)
    def fail(*a,**kw):
        raise AssertionError("warm scene must not retriangulate")
    monkeypatch.setattr(gb,"prepare_board",fail)
    events=[]
    same(a,gc.cached_board(p,c,frame,diagnostic=lambda n,**kw:events.append((n,kw))))
    assert events[-1][1]["status"]=="hit"
    assert pc.cache_inventory()[0]==1


def test_scene_key_and_recovery(root,monkeypatch):
    p,c=fixture()
    frame=WorkFrame()
    key=gc.scene_key(p,c,frame,())
    assert key!=gc.scene_key(p,c,WorkFrame((1.,2.),"x"),())
    assert key!=gc.scene_key(p,c,frame,{("copper",0)})
    changed=c|{"tab_gaps":[((1.,1.),(2.,2.))]}
    assert key!=gc.scene_key(p,changed,frame,())
    changed=c|{"stages":[dict(operation="isolation",paths=(((0.,0.),(2.,2.)),)),*c["stages"][1:]]}
    assert key!=gc.scene_key(p,changed,frame,())
    a=gc.cached_board(p,c,frame)
    (root/(key+".cache")).write_bytes(b"corrupted")
    same(a,gc.cached_board(p,c,frame))
    assert pc.write_cache_bytes(key,b"not npz")
    same(a,gc.cached_board(p,c,frame))
    pc.clear_cache()
    monkeypatch.setenv("PCB_STUDIO_DISABLE_CACHE","1")
    same(a,gc.cached_board(p,c,frame))
    assert pc.cache_inventory()==(0,0)


def test_lod_roundtrip_and_budget(root,monkeypatch):
    t=np.linspace(0,2*np.pi,8193)
    p=np.column_stack((np.cos(t),np.sin(t)))
    p[-1]=p[0]
    batch=gb._line_batch("isolation",(p,((10.,10.),(11.,11.))))
    pos=batch.pos.astype(np.float32)
    a=gc.cached_lod(pos,batch.indices,262144)
    assert len(a.levels)>1
    events=[]
    b=gc.cached_lod(pos,batch.indices,262144,diagnostic=lambda n,**kw:events.append((n,kw)))
    assert events[-1][1]["status"]=="hit"
    assert a.levels.keys()==b.levels.keys()
    for t in a.levels:
        for attr in ("pos","edges","bounds","edge_offsets"):
            assert np.array_equal(getattr(a.levels[t],attr),getattr(b.levels[t],attr))
    assert gc.lod_key(pos,batch.indices,0)!=gc.lod_key(pos,batch.indices,262144)
    assert len(gc.cached_lod(pos,batch.indices,0).levels)==1
    key=gc.lod_key(pos,batch.indices,262144)
    assert pc.write_cache_bytes(key,b"bad npz")
    assert gc.cached_lod(pos,batch.indices,262144).levels.keys()==a.levels.keys()


def test_prepared_scene_array_accounting_cold_and_warm(root):
    from pcb_studio.presentation.gpu_prepare import prepare_graphics,array_memory
    p,c=fixture()
    for _ in range(2):
        batches,center,error,lods=prepare_graphics(p,c,WorkFrame())
        i=next(i for i,b in enumerate(batches) if b.style=="isolation")
        full=lods[i].levels[0.]
        assert full.pos is batches[i].pos and full.edges is batches[i].indices
        m=array_memory(batches,lods)
        assert m["shared_array_bytes"]==full.pos.nbytes+full.edges.nbytes
        assert m["unique_array_bytes"]==m["scene_array_bytes"]+m["lod_array_bytes"]-m["shared_array_bytes"]
