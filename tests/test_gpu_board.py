import pytest
pytest.importorskip("numpy")
pytest.importorskip("shapely")
import numpy as np
from shapely.geometry import Polygon
from shapely.ops import unary_union
from pcb_studio.domain.pcb import PCBProject,BoardOutline,CopperPolygon,CopperLayer,DrillLayer,Drill,Slot
from pcb_studio.domain.work_frame import WorkFrame
from pcb_studio.presentation.gpu_board import prepare_board,write_board,read_board

OUTER=((0.,0.),(20.,0.),(20.,20.),(0.,20.),(0.,0.))
HOLE=((8.,8.),(12.,8.),(12.,12.),(8.,12.),(8.,8.))


def fixture():
    project=PCBProject("gpu",(
        CopperLayer("a","bottom",(CopperPolygon(OUTER,(HOLE,)),)),
        CopperLayer("b","top",(CopperPolygon(HOLE),))),
        drills=(DrillLayer("d",(Drill((4.,4.),1.),),(Slot((14.,14.),(16.,14.),1.),)),),
        outline=BoardOutline("b",OUTER,(HOLE,)))
    cam=dict(stages=[dict(operation="isolation",paths=(((2.,3.),(3.,3.)),((5.,6.),(6.,6.)))),
                     dict(operation="drill",paths=(((4.,4.),),)),
                     dict(operation="mill_slot",paths=(((14.,14.),(16.,14.)),)),
                     dict(operation="cutout_external",paths=(OUTER,))],
             tab_gaps=[((0.,2.),(0.,4.))])
    return project,cam


@pytest.mark.parametrize("mirror",["none","x","y"])
def test_mesh_holes_alignment_visibility_and_roundtrip(tmp_path,mirror):
    project,cam=fixture()
    frame=WorkFrame((12.,3.),mirror)
    hidden={("copper",1),("cam",2)}
    batches,center,error=prepare_board(project,cam,frame,hidden)
    styles=[b.style for b in batches]
    assert styles==["board","outline","bottom","hole","hole_edge","slot","isolation","drill","cutout_external","tabs"]
    copper=next(b for b in batches if b.style=="bottom")
    triangles=[Polygon([frame.to_board(tuple(xy)) for xy in copper.pos[face].astype(float)+center])
               for face in copper.indices]
    assert unary_union(triangles).symmetric_difference(Polygon(OUTER,(HOLE,))).area<1e-6
    iso=next(b for b in batches if b.style=="isolation")
    assert iso.indices.tolist()==[[0,1],[2,3]]
    assert np.allclose(iso.pos.astype(float)+center,[frame.to_work(p) for line in cam["stages"][0]["paths"] for p in line],rtol=0,atol=1e-6)
    path=tmp_path/"scene.npz"
    write_board(path,project,cam,frame,hidden)
    other,c,e=read_board(path)
    assert np.array_equal(center,c) and e==error
    assert all(a.style==b.style and np.array_equal(a.pos,b.pos) and np.array_equal(a.indices,b.indices) for a,b in zip(batches,other))
    assert project.copper[0].polygons[0].holes==(HOLE,)


def test_empty_scene_and_bad_indices(tmp_path):
    project,cam=fixture()
    with pytest.raises(ValueError):
        prepare_board(project,dict(stages=[],tab_gaps=[]),WorkFrame(),{("outline",0),("copper",0),("copper",1),("drill",0)})
    p=tmp_path/"bad.npz"
    np.savez(p,styles=np.asarray(["isolation"]),center=np.zeros(2),error=np.asarray(0.),
             p0=np.zeros((2,2),np.float32),i0=np.array([[0,5]],np.uint32))
    with pytest.raises(ValueError):
        read_board(p)


def test_prepare_board_diagnostics_identify_batches():
    project,cam=fixture()
    events=[]
    prepare_board(project,cam,WorkFrame(),diagnostic=lambda name,**kw:events.append((name,kw)))
    assert events[0][0]=="gpu_outline_mesh"
    assert any(name=="gpu_copper_mesh" and kw["side"]=="bottom" for name,kw in events)
    assert any(name=="gpu_batch" and kw["style"]=="isolation" for name,kw in events)
    assert events[-1][0]=="gpu_geometry_ready"
    assert events[-1][1]["vertices"]>0


def test_indexed_mesh_preserves_triangles_and_reuses_vertices():
    from shapely import constrained_delaunay_triangles
    from pcb_studio.presentation.gpu_board import _mesh_batch
    polygon=Polygon(OUTER,(HOLE,))
    batch=_mesh_batch("bottom",[polygon])
    original=np.asarray([list(t.exterior.coords)[:3] for t in constrained_delaunay_triangles(polygon).geoms])
    assert np.array_equal(batch.pos[batch.indices],original)
    assert len(batch.pos)==8
    assert batch.indices.size==24
    assert batch.indices.dtype==np.uint32


def test_dense_drill_scene_fits_unchanged_vertex_limit(monkeypatch):
    from dataclasses import replace
    from pcb_studio.presentation import gpu_board
    project,cam=fixture()
    # Equivalent to the real panel's 504 circular source holes. The old
    # expanded triangles alone required 384048 vertices.
    drills=tuple(Drill((float(i%24)*2,float(i//24)*2),1.) for i in range(504))
    project=replace(project,drills=(DrillLayer("dense",drills,()),))
    monkeypatch.setattr(gpu_board,"MAX_VERTICES",300000)
    batches,_,_=prepare_board(project,cam,WorkFrame())
    hole=next(b for b in batches if b.style=="hole")
    assert len(hole.pos)==504*256
    assert hole.indices.size==504*254*3
    assert sum(len(b.pos) for b in batches)<300000


def test_mesh_timing_contains_triangulation_and_indexing():
    from pcb_studio.presentation.gpu_board import _mesh_batch
    events=[]
    b=_mesh_batch("bottom",[Polygon(OUTER,(HOLE,))],diagnostic=lambda name,**kw:events.append((name,kw)))
    name,metrics=events[0]
    assert name=="gpu_mesh_timing" and metrics["vertices"]==len(b.pos)
    assert metrics["triangles"]==len(b.indices) and metrics["polygons"]==1
    assert all(metrics[k]>=0 for k in ("validation_seconds","triangulation_seconds","indexing_seconds","total_seconds"))
    assert metrics["total_seconds"]>=metrics["triangulation_seconds"]


@pytest.mark.parametrize("mirror",["none","x","y"])
def test_chunked_center_matches_old_conversion(mirror):
    from pcb_studio.presentation.gpu_board import Batch,_center_batches
    rng=np.random.default_rng(32)
    original=[Batch("isolation",rng.uniform(-40,80,(70001,2)),np.array([[0,1]],np.uint32)),
              Batch("outline",rng.uniform(-20,30,(8,2)),np.array([[0,1]],np.uint32))]
    frame=WorkFrame((100.1234,-52.9876),mirror)
    work=[(b.pos-np.asarray(frame.origin))*np.asarray(frame.signs) for b in original]
    lo=np.min([p.min(axis=0) for p in work],axis=0)
    hi=np.max([p.max(axis=0) for p in work],axis=0)
    center=lo+(hi-lo)/2
    expected=[(p-center).astype(np.float32) for p in work]
    err=max(float(np.max(np.abs(p.astype(np.float64)-(w-center)))) for p,w in zip(expected,work))
    actual,c,e=_center_batches(list(original),frame)
    assert np.array_equal(c,center) and e==err
    for a,p,b in zip(actual,expected,original):
        assert np.array_equal(a.pos,p) and a.indices is b.indices
        assert b.pos.dtype==np.float64


@pytest.mark.parametrize("reverse",[False,True])
def test_copper_draw_order_independent_of_import_order(reverse):
    from dataclasses import replace
    project,cam=fixture()
    if reverse:
        project=replace(project,copper=tuple(reversed(project.copper)))
    batches,_,_=prepare_board(project,cam,WorkFrame())
    assert [b.style for b in batches if b.style in ("top","bottom")]==["bottom","top"]
    for index,layer in enumerate(project.copper):
        batches,_,_=prepare_board(project,cam,WorkFrame(),{("copper",index)})
        assert [b.style for b in batches if b.style in ("top","bottom")]==[
            other.side for other in project.copper if other.side!=layer.side]
