from math import cos,sin,pi
import pytest
pytest.importorskip("shapely")
from shapely.geometry import box
from pcb_studio.domain.work_frame import WorkFrame
from pcb_studio.infrastructure.cam.arc_validation import SweepCheck
from pcb_studio.infrastructure.cam.nc_arc import encode_path,read_arc


@pytest.mark.parametrize("mirror",["none","x","y"])
def test_arc_words_readback_and_corruption(mirror):
    path=tuple((2+0.5*cos(pi*k/256),2+0.5*sin(pi*k/256)) for k in range(129))
    frame=WorkFrame((0.123456789,0.3456789),mirror)
    context=(SweepCheck(box(1,1,1.5,1.5),box(0,0,5,5)),0.001)
    [(word,count)]=list(encode_path(path,frame,0.075,context,"100.000000"))
    assert count==128
    assert word.startswith("G3 " if mirror=="none" else "G2 ")
    last,check=read_arc(word,path,0,frame,0.075,context,100)
    assert last==128 and check.error_mm<=0.001
    for bad in (word.replace("G3 ","G2 ") if mirror=="none" else word.replace("G2 ","G3 "),
                word.replace("F100.000000","F101.000000"),
                word.replace(" I"," K"),word+" M3",
                word.replace("I-0.500000","I-0.490000") if mirror!="x" else word.replace("I0.500000","I0.490000")):
        assert bad!=word
        with pytest.raises(ValueError):
            read_arc(bad,path,0,frame,0.075,context,100)


def test_unsafe_arc_falls_back_to_all_lines():
    path=tuple((2+0.5*cos(pi*k/256),2+0.5*sin(pi*k/256)) for k in range(129))
    context=(SweepCheck(box(2.51,1.9,2.6,2.1),box(0,0,5,5)),0.001)
    words=list(encode_path(path,WorkFrame(),0.075,context,"100.000000"))
    assert len(words)==128 and all(w.startswith("G1 ") and n==1 for w,n in words)


def test_arc_encoder_compacts_straight_runs_without_crossing_arc():
    path=tuple((1+k/8,2) for k in range(9))
    context=(SweepCheck(box(3,3,3.5,3.5),box(0,0,5,5)),0.001)
    assert list(encode_path(path,WorkFrame(),0.075,context,"100.000000"))==[
        ("G1 X2.000000 Y2.000000 F100.000000",8)]



def test_vectorized_endpoint_search_preserves_corruption_checks():
    from pcb_studio.infrastructure.cam.nc_vector import PathReadback
    path=tuple((2+0.5*cos(pi*k/256),2+0.5*sin(pi*k/256)) for k in range(129))
    frame=WorkFrame((0.123456789,0.3456789),"x")
    context=(SweepCheck(box(1,1,1.5,1.5),box(0,0,5,5)),0.001)
    [(word,count)]=list(encode_path(path,frame,0.075,context,"100.000000"))
    workspace=PathReadback(path,frame)
    assert read_arc(word,path,0,frame,0.075,context,100,workspace=workspace)==read_arc(
        word,path,0,frame,0.075,context,100)
    with pytest.raises(ValueError):
        read_arc(word.replace("G2 ","G3 "),path,0,frame,0.075,context,100,workspace=workspace)


def test_readback_certifies_candidate_once(monkeypatch):
    from pcb_studio.infrastructure.cam import arc_validation
    path=tuple((2+0.5*cos(pi*k/256),2+0.5*sin(pi*k/256)) for k in range(129))
    frame=WorkFrame()
    context=(SweepCheck(box(1,1,1.5,1.5),box(0,0,5,5)),0.001)
    [(word,count)]=list(encode_path(path,frame,0.075,context,"100.000000"))
    original=arc_validation.arc_bound
    calls=[]
    def counted(*a,**kw):
        calls.append(1)
        return original(*a,**kw)
    monkeypatch.setattr(arc_validation,"arc_bound",counted)
    assert read_arc(word,path,0,frame,0.075,context,100)[0]==128
    assert len(calls)==1
