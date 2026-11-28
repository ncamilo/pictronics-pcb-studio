import pytest
pytest.importorskip("shapely")
from pcb_studio.domain.work_frame import WorkFrame
from pcb_studio.infrastructure.cam.nc_linear import linear_spans,read_linear_end,MAX_LINE_EDGES


def word(path,last,frame):
    x,y=frame.to_work(path[last])
    return f"G1 X{x:.6f} Y{y:.6f} F100.000000"


@pytest.mark.parametrize("mirror",["none","x","y"])
@pytest.mark.parametrize("vertical",[False,True])
def test_grid_lines_and_readback(mirror,vertical):
    path=tuple((2,k/8) if vertical else (k/8,2*k/8) for k in range(33))
    frame=WorkFrame((0.123456789,-0.345678901),mirror)
    assert list(linear_spans(path,0,32,frame))==[(0,32)]
    assert read_linear_end(word(path,32,frame),path,0,frame,100)==32


def test_corner_reversal_and_duplicates():
    p=((0,0),(1,0),(2,0),(2,1),(2,2),(2,1),(2,0),(2,0),(3,0))
    frame=WorkFrame()
    assert list(linear_spans(p,0,len(p)-1,frame))==[(0,2),(2,4),(4,6),(7,8)]
    with pytest.raises(ValueError):
        read_linear_end(word(p,4,frame),p,0,frame,100)
    with pytest.raises(ValueError):
        read_linear_end(word(p,8,frame),p,0,frame,100)


def test_near_collinear_is_not_collinear_on_grid():
    p=((0,0),(1,0.000001),(2,0))
    assert list(linear_spans(p,0,2,WorkFrame()))==[(0,1),(1,2)]
    with pytest.raises(ValueError):
        read_linear_end(word(p,2,WorkFrame()),p,0,WorkFrame(),100)


def test_collapsed_edge_not_merged():
    p=((0,0),(0.0000001,0),(1,0),(2,0))
    assert list(linear_spans(p,0,3,WorkFrame()))==[(0,1),(1,3)]
    assert read_linear_end(word(p,1,WorkFrame()),p,0,WorkFrame(),100)==1


def test_bounded_runs_and_corruption():
    p=tuple((k/8,0) for k in range(MAX_LINE_EDGES+12))
    frame=WorkFrame()
    assert list(linear_spans(p,0,len(p)-1,frame))==[(0,MAX_LINE_EDGES),(MAX_LINE_EDGES,len(p)-1)]
    with pytest.raises(ValueError):
        read_linear_end(word(p,len(p)-1,frame),p,0,frame,100)
    for bad in (word(p,5,frame).replace("F100.","F101."),word(p,5,frame)+" M3",
                "G1 X0.625000 Y0.000001 F100.000000"):
        with pytest.raises(ValueError):
            read_linear_end(bad,p,0,frame,100)
