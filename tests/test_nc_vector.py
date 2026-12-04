import pytest
pytest.importorskip("numpy")
pytest.importorskip("shapely")
from math import cos,sin,pi
from time import perf_counter
import json
from pcb_studio.domain.work_frame import WorkFrame
from pcb_studio.infrastructure.cam.nc_stream import _collapsed
from pcb_studio.infrastructure.cam.nc_vector import PathReadback,preflight


@pytest.mark.parametrize("mirror",["none","x","y"])
def test_bounds_endpoints_and_collapsed_edges(mirror):
    path=((0.,0.),(-0.0000001,0.),(0.0000001,0.),(0.0000001,0.),
          (0.0000015,0.0000005),(1.,2.),(1.,2.),(3.,4.))
    frame=WorkFrame((0.123456789,-0.3456789),mirror)
    work=[frame.to_work(p) for p in path]
    ws=PathReadback(path,frame)
    assert preflight(path,frame)==sum(a!=b for a,b in zip(path,path[1:]))
    for first in range(len(path)-1):
        for last in range(first+1,len(path)):
            lo,hi,count=ws.span_summary(first,last,0.001)
            points=work[first:last+1]
            assert lo==tuple(min(p[k] for p in points)-0.001 for k in (0,1))
            assert hi==tuple(max(p[k] for p in points)+0.001 for k in (0,1))
            assert count==sum(_collapsed(a,b) for a,b in zip(path[first:last],path[first+1:last+1]))
            x,y=work[last]
            assert list(ws.endpoints(first,last,x,y))==[
                i for i in range(first,last+1) if abs(work[i][0]-x)<=1e-6 and abs(work[i][1]-y)<=1e-6]


def test_invalid_ranges_and_chunk_seams(monkeypatch):
    import pcb_studio.infrastructure.cam.nc_vector as v
    monkeypatch.setattr(v,"MAX_PATH_VERTICES",3)
    p=((0.,0.),(1.,0.),(2.,0.),(2.,0.),(3.,0.),(4.,0.),(5.,0.))
    assert preflight(p,WorkFrame())==5
    assert v.readback_workspace(p,WorkFrame()) is None
    for bad in (((0.,0.),(float("nan"),0.)),((0.,0.),(1_000_001.,0.))):
        with pytest.raises(ValueError):
            preflight(bad,WorkFrame())
    with pytest.raises(ValueError):
        preflight(p,WorkFrame((2_000_000.,0.)))


def test_vectorized_workspace_benchmark():
    path=tuple((5*cos(i/10000),5*sin(i/10000)) for i in range(131073))
    frame=WorkFrame((0.123456789,-0.3456789),"y")
    windows=[(i,i+128) for i in range(0,len(path)-128,128)]
    start=perf_counter()
    reference=[]
    for first,last in windows:
        x,y=frame.to_work(path[last])
        candidates=[i for i in range(first,last+1)
                    if all(abs(a-b)<=1e-6 for a,b in zip(frame.to_work(path[i]),(x,y)))]
        points=[frame.to_work(p) for p in path[first:last+1]]
        lo=tuple(min(p[k] for p in points)-0.001 for k in (0,1))
        hi=tuple(max(p[k] for p in points)+0.001 for k in (0,1))
        count=sum(_collapsed(a,b) for a,b in zip(path[first:last],path[first+1:last+1]))
        reference.append((candidates,(lo,hi,count)))
    scalar=perf_counter()-start
    start=perf_counter()
    ws=PathReadback(path,frame)
    build=perf_counter()-start
    start=perf_counter()
    actual=[]
    for first,last in windows:
        x,y=frame.to_work(path[last])
        actual.append((list(ws.endpoints(first,last,x,y)),ws.span_summary(first,last,0.001)))
    vector=perf_counter()-start
    assert actual==reference
    print("NC VECTOR BENCHMARK "+json.dumps(dict(vertices=len(path),windows=len(windows),
          scalar_seconds=scalar,build_seconds=build,vector_seconds=vector,
          speedup_including_build=scalar/(build+vector),identical=True)),flush=True)
