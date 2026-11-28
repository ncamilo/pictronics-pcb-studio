import pytest
pytest.importorskip("numpy")
pytest.importorskip("shapely")
import numpy as np
from pcb_studio.domain.work_frame import WorkFrame
from pcb_studio.presentation.gpu_preview import prepare_snapshot,write_snapshot,read_snapshot


@pytest.mark.parametrize("mirror",["none","x","y"])
def test_gpu_snapshot_no_cross_path_edges(tmp_path,mirror):
    paths=(((100000.,200000.),(100001.,200001.),(100002.,200000.)),
           ((100010.,200010.),(100011.,200011.)))
    frame=WorkFrame((100000.123456,200000.654321),mirror)
    pos,edges,center,error=prepare_snapshot(paths,frame)
    assert pos.dtype==np.float32 and edges.dtype==np.uint32
    assert edges.tolist()==[[0,1],[1,2],[3,4]]
    assert np.allclose(pos.astype(float)+center,
                       [frame.to_work(p) for path in paths for p in path],rtol=0,atol=0.0001)
    assert error<=0.0001
    file=tmp_path/"snapshot.npz"
    write_snapshot(file,paths,frame)
    p,e,c,err=read_snapshot(file)
    assert np.array_equal(p,pos) and np.array_equal(e,edges) and np.array_equal(c,center) and err==error


def test_gpu_precision_limit_and_invalid_buffers(tmp_path):
    with pytest.raises(ValueError):
        prepare_snapshot((((0.,0.),),),WorkFrame())
    with pytest.raises(ValueError):
        prepare_snapshot((((-1000000.123456,0.),(0.123456,0.),(1000000.123456,0.)),),WorkFrame())
    path=tmp_path/"bad.npz"
    np.savez(path,pos=np.zeros((2,2),np.float32),edges=np.array([[0,2]],np.uint32),
             center=np.zeros(2),error=np.asarray(0.0))
    with pytest.raises(ValueError):
        read_snapshot(path)


def test_gpu_launcher_missing_dependency(monkeypatch):
    pytest.importorskip("PySide6")
    from pcb_studio.presentation import gpu_launcher
    monkeypatch.setattr(gpu_launcher,"find_spec",lambda name:None)
    assert "QPainter remains active" in gpu_launcher.open_gpu_snapshot(None)


def test_gpu_launcher_headless_fallback(monkeypatch):
    pytest.importorskip("PySide6")
    from pcb_studio.presentation import gpu_launcher
    monkeypatch.setattr(gpu_launcher,"find_spec",lambda name:object())
    class Headless:
        @staticmethod
        def platformName():
            return "offscreen"
    monkeypatch.setattr(gpu_launcher,"QApplication",Headless)
    assert "requires a native windowing backend" in gpu_launcher.open_gpu_snapshot(None)
