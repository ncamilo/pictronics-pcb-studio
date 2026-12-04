import pytest
pytest.importorskip("PySide6")
pytest.importorskip("shapely")
pytest.importorskip("gerbonara")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from pcb_studio.presentation.tab_dialog import TabDialog
from pcb_studio.presentation.cam_dialog import CamDialog
from pcb_studio.infrastructure.cam.tab_layout import snap_exterior,preview_tabs,preset_anchors
from test_desktop_preview import app,window
from test_desktop_import import load


@pytest.fixture
def editor(window,app):
    assert load(window)
    d=TabDialog(window.project,(),2,1,3)
    d.show()
    app.processEvents()
    yield d
    d.close()


def test_snap_and_reject_distant(editor):
    assert snap_exterior(editor.outline,(15,0.1),0.2)==pytest.approx((15,0))
    with pytest.raises(ValueError):
        snap_exterior(editor.outline,(15,10),0.2)


@pytest.mark.parametrize("mode,count",[("lr",2),("tb",2),("four",4)])
def test_presets(editor,mode,count):
    assert editor.apply_preset(mode),editor.status.text()
    assert len(editor.anchors)==count
    assert editor.canvas.cutout.tab_gaps==preview_tabs(editor.outline,
            preset_anchors(editor.outline,mode),2,1,3).tab_gaps
    assert len(editor.canvas.cutout.exterior_paths)==count


def test_mouse_add_remove(editor,app):
    canvas=editor.canvas
    pos=canvas.screen_at((15,0)).toPoint()
    QTest.mouseClick(canvas,Qt.MouseButton.LeftButton,pos=pos)
    assert len(editor.anchors)==1
    assert editor.anchors[0]==pytest.approx((15,0),abs=0.1)
    QTest.mouseClick(canvas,Qt.MouseButton.RightButton,pos=pos)
    assert not editor.anchors
    app.processEvents()
    assert not editor.grab().isNull()


def test_rejected_changes_keep_last_valid(editor):
    assert editor.apply_preset("four")
    old=editor.anchors
    cut=editor.canvas.cutout
    assert not editor.try_layout(old+(old[0],))
    assert editor.anchors==old and editor.canvas.cutout is cut
    assert not editor.try_layout(((0,0),))
    assert editor.anchors==old


def test_selection_into_cam(window,editor):
    assert editor.apply_preset("four")
    dialog=CamDialog(window.project)
    dialog.anchors.setText("; ".join(f"{x!r},{y!r}" for x,y in editor.anchors))
    assert window.generate_cam(**dialog.selection()),window.message.text()
    assert window.cam_job.cutout.tab_gaps==editor.canvas.cutout.tab_gaps
    assert len(window.cam_geometry["tab_gaps"])==4
    assert not any(d["code"]=="no_external_tabs" for d in window.cam_geometry["diagnostics"])
    dialog.close()

def test_picker_accept_cancel(window,monkeypatch):
    assert load(window)
    d=CamDialog(window.project)
    def accept_four(self):
        assert self.apply_preset("four")
        return self.DialogCode.Accepted
    monkeypatch.setattr(TabDialog,"exec",accept_four)
    d.pick_tabs.click()
    assert len(d.read_anchors())==4
    old=d.anchors.text()
    def cancel_clear(self):
        assert self.try_layout(())
        return self.DialogCode.Rejected
    monkeypatch.setattr(TabDialog,"exec",cancel_clear)
    d.pick_tabs.click()
    assert d.anchors.text()==old
    d.close()


@pytest.mark.parametrize("mirror",["none","x","y"])
def test_main_work_frame_reaches_tab_editor(window,app,monkeypatch,mirror):
    from pcb_studio.domain.work_frame import WorkFrame
    from pcb_studio.infrastructure.cam.geometry_job import assumed_stock
    assert load(window)
    frame=WorkFrame((27.5,18.5),mirror)
    window.set_work_frame(frame)
    project=window.project
    chosen=[]
    def inspect_tabs(dialog):
        canvas=dialog.canvas
        assert canvas.work_frame==frame
        stock=assumed_stock(project.outline,3)
        xs,ys=zip(*stock.exterior)
        assert canvas.source_bounds==(min(xs),min(ys),max(xs),max(ys))
        assert canvas.work_at(canvas.screen_at(frame.origin))==pytest.approx((0,0),abs=1e-9)
        assert canvas.world_at(canvas.screen_at((15,0)))==pytest.approx((15,0))
        dialog.show()
        app.processEvents()
        pos=canvas.screen_at((15,0)).toPoint()
        QTest.mouseClick(canvas,Qt.MouseButton.LeftButton,pos=pos)
        assert len(dialog.anchors)==1
        assert dialog.anchors[0]==pytest.approx((15,0),abs=.15)
        QTest.mouseClick(canvas,Qt.MouseButton.RightButton,pos=pos)
        assert not dialog.anchors
        assert dialog.apply_preset("four"),dialog.status.text()
        chosen.extend(dialog.anchors)
        assert dialog.canvas.cutout.tab_gaps==preview_tabs(project.outline,
            tuple(chosen),2,1,3).tab_gaps
        dialog.close()
        return dialog.DialogCode.Accepted
    def inspect_cam(dialog):
        assert dialog.frame==frame
        dialog.pick_tabs.click()
        assert dialog.read_anchors()==tuple(chosen)
        return dialog.DialogCode.Accepted
    settings=[]
    monkeypatch.setattr(TabDialog,"exec",inspect_tabs)
    monkeypatch.setattr(CamDialog,"exec",inspect_cam)
    monkeypatch.setattr(window,"start_cam",lambda **kw:settings.append(kw))
    window.open_cam()
    assert len(settings)==1
    assert settings[0]["tab_anchors"]==preset_anchors(project.outline,"four")
    assert window.work_frame==frame and window.project is project
    assert window.generate_cam(**settings[0]),window.message.text()
    assert window.cam_job.cutout.tab_gaps==preview_tabs(project.outline,tuple(chosen),2,1,3).tab_gaps
    assert window.work_frame==frame
