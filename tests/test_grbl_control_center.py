"""Headless Qt tests for the virtual-only GRBL control center."""
import os
os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
import pytest
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication
from pcb_studio.presentation.grbl_control_center import GrblControlCenter,MAX_LOG


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def center(app):
    dialog=GrblControlCenter()
    dialog.show()
    yield dialog
    dialog.close()


def finish(center):
    for _ in range(2000):
        if not center.active:
            return
        center.pump()
    pytest.fail("Virtual stream did not terminate")


def test_control_center_large_stream(center):
    center.demo_count.setValue(10000)
    center.demo.click()
    assert center.active and not center.send.isEnabled()
    center.pump()
    center.hold.click()
    assert center.stream.state=="held" and center.resume.isEnabled()
    saved=(center.emulator.position,center.stream.acknowledged)
    center.pump()
    assert saved==(center.emulator.position,center.stream.acknowledged)
    center.resume.click()
    finish(center)
    assert center.stream.state=="complete"
    assert center.stream.acknowledged==10000 and center.emulator.completed==10000
    assert center.xyz[0].text()=="999.000" and center.xyz[1].text()=="9.000"
    assert center.rx.value()==center.planner.value()==0
    assert center.emulator.overflow_count==0
    assert center.log.blockCount()<=MAX_LOG
    assert center.demo.isEnabled() and not center.cancel.isEnabled()
    assert not center.grab().isNull()


def test_manual_command_and_fault(center):
    center.command.setText("$I")
    center.send.click()
    finish(center)
    assert "OFFLINE-EMULATOR" in center.log.toPlainText()
    center.demo.click()
    center.alarm.click()
    assert center.stream.state=="failed" and "ALARM" in center.log.toPlainText()
    assert not center.emulator.rx and not center.emulator.planner
    center.reset.click()
    assert center.stream is None and center.emulator.state=="Idle"
    center.command.setText("M3")
    center.send.click()
    finish(center)
    assert center.stream.state=="failed" and "error:20" in center.log.toPlainText()


def test_stream_file_lifecycle(center,tmp_path):
    path=tmp_path/"test.preview.nc"
    path.write_text("(OFFLINE PREVIEW ONLY - DO NOT RUN ON CNC)\nG21\nG90\nG94\n"
                    "G0 Z3\nG0 X1 Y2\nG1 Z-0.1 F30\nG1 X2 Y3 F100\nG0 Z3\n"
                    "(END OFFLINE PREVIEW)\n",encoding="ascii")
    assert center.start_file(path)
    stream=center.source_file
    finish(center)
    assert center.stream.state=="complete" and stream.closed
    assert center.emulator.position==(2.,3.,3.)
    assert center.start_file(path)
    stream=center.source_file
    center.cancel.click()
    assert stream.closed and center.stream.state=="cancelled"
    path.write_text("G0 X"+"1"*300+"\n",encoding="ascii")
    assert center.start_file(path)
    finish(center)
    assert center.stream.state=="failed" and center.source_file is None


def test_close_releases_active_stream(center,tmp_path):
    path=tmp_path/"large.nc"
    path.write_text("G0 X1\n"*1000,encoding="ascii")
    assert center.start_file(path)
    handle=center.source_file
    center.close()
    assert not center.timer.isActive() and handle.closed and not center.active


def test_virtual_fault_controls(center):
    center.delay.setValue(4)
    center.timeout.setValue(20)
    center.demo_count.setValue(1000)
    center.demo.click()
    center.pump()
    center.silence.click()
    finish(center)
    assert center.stream.state=="failed" and "timeout" in center.stream.error
    assert not center.demo.isEnabled() and center.reset.isEnabled()
    center.reset.click()
    center.demo.click()
    center.hold.click()
    center.drop.click()
    assert center.stream.state=="failed" and not center.demo.isEnabled()
    center.reset.click()
    assert center.demo.isEnabled()


def test_configurable_virtual_buffers(center):
    center.rx_capacity.setValue(254)
    center.planner_capacity.setValue(35)
    center.apply_buffers.click()
    assert center.rx.maximum()==254 and center.planner.maximum()==35
    center.demo_count.setValue(10000)
    center.demo.click()
    assert not center.apply_buffers.isEnabled()
    finish(center)
    assert center.stream.state=="complete" and center.stream.acknowledged==10000
    assert center.emulator.overflow_count==0 and center.apply_buffers.isEnabled()
