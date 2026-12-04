import json
from pathlib import Path
import subprocess
import sys
import pytest
pytest.importorskip("PySide6")
pytest.importorskip("psutil")
pytest.importorskip("numpy")
pytest.importorskip("shapely")
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"research"))
from benchmark_graphics import compare,geometry_identity,diagnostic_tail
from benchmark_board_render import fixture
from pcb_studio.domain.work_frame import WorkFrame


def test_geometry_fingerprint_and_comparison():
    p,c=fixture(1200)
    first=geometry_identity(p,c,WorkFrame())
    assert first==geometry_identity(p,c,WorkFrame())
    assert first!=geometry_identity(p,c,WorkFrame((1.,0.)))
    assert not compare({"status":"failed"},{"status":"ok"})["comparable"]
    a=dict(status="ok",geometry=first,system={"qt_platform":"xcb"},device_pixel_ratio=1.,
           memory={"sampled_peak_rss_bytes":100},views=[{"zoom":1,"frames":3,"logical_pixels_per_mm":10.,"median_seconds":0.04}])
    b=a|{"memory":{"sampled_peak_rss_bytes":200},"views":[{"zoom":1,"frames":3,"logical_pixels_per_mm":10.,"median_seconds":0.01}]}
    assert compare(a,b)["views"][0]["cpu_over_gpu"]==4.
    assert compare(a,b)["gpu_additional_peak_rss_bytes"]==100
    assert not compare(a,b|{"geometry":{}})["comparable"]


def test_isolated_cpu_report(tmp_path):
    out=tmp_path/"report.json"
    subprocess.run([sys.executable,str(ROOT/"research/benchmark_graphics.py"),"--engine","cpu",
                    "--headless","--vertices","1200","--frames","2","--raster-compare","--output",str(out)],
                   check=True,timeout=60)
    r=json.loads(out.read_text())
    cpu=r["engines"]["cpu"]
    assert cpu["status"]=="ok" and not cpu["manufacturing_ready"]
    assert cpu["memory"]["sampled_peak_rss_bytes"]>=cpu["memory"]["baseline_rss_bytes"]>0
    assert cpu["geometry"]["isolation_vertices"]>=1200
    assert [v["zoom"] for v in cpu["views"]]==[1,8,64]
    assert all(v["median_seconds"]>0 for v in cpu["views"])
    for v in cpu["views"]:
        profile=v["paint_profile_seconds"]
        assert profile["total"]>0 and profile["copper_0_fill"]>=0
        assert "cam_0_isolation_draw" in profile and "cam_0_isolation_selection" in profile
        assert len(v["raster_comparison"])==7
        assert all(m["median_seconds"]>0 and 0<=m["changed_pixel_fraction"]<=1 for m in v["raster_comparison"])
    assert cpu["geometry_counts"]["boards"]==12
    assert cpu["system"]["cpu_model"]
    assert cpu["cpu_raster_mode"]=="path"


def test_private_zip_cpu_report(tmp_path):
    pytest.importorskip("gerbonara")
    from zipfile import ZipFile
    from test_benchmark_project import rect
    from pcb_studio.infrastructure.cam.project_file import capture_sources
    header="%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0.05*%\nD10*\n"
    outline=tmp_path/"outline.gbr"
    copper=tmp_path/"bottom.gbr"
    outline.write_text(header+rect(0,0)+"\nM02*\n")
    copper.write_text(header+"X225000Y3000000D03*\nM02*\n")
    record=dict(format="pictronics-pcb-studio",schema_version=1,manufacturing_ready=False,
                name="private fixture",sources=capture_sources(bottom=str(copper),outline=str(outline)),
                work_frame=dict(origin=[10.,0.],mirror="x"),
                cam=dict(side="bottom",diameter=0.15,target=0.15,passes=5,overlap=0.1,
                         cutter=1,stock_margin=3,tab_anchors=[],tab_width=2))
    archive=tmp_path/"panel.zip"
    with ZipFile(archive,"w") as z:
        z.writestr("panel.pcbstudio.json",json.dumps(record))
    out=tmp_path/"report.json"
    subprocess.run([sys.executable,str(ROOT/"research/benchmark_graphics.py"),str(archive),
                    "--engine","cpu","--headless","--mode","fixed","--frames","2",
                    "--output",str(out)],check=True,timeout=90)
    raw=out.read_text()
    cpu=json.loads(raw)["engines"]["cpu"]
    assert cpu["status"]=="ok" and cpu["load"]["kind"]=="project"
    assert cpu["load"]["mode"]=="fixed" and cpu["geometry"]["isolation_vertices"]>0
    assert "private fixture" not in raw and "outline.gbr" not in raw
    assert not any("rejected" in code for code in cpu["load"]["diagnostics"])


def test_comparison_requires_equal_view_scale():
    a=dict(status="ok",geometry={},system={"qt_platform":"xcb"},device_pixel_ratio=1.,
           memory={"sampled_peak_rss_bytes":100},views=[{"zoom":1,"frames":3,"logical_pixels_per_mm":10.,"median_seconds":0.04}])
    b=a|{"views":[a["views"][0]|{"logical_pixels_per_mm":11.}]}
    assert not compare(a,b)["comparable"]


def test_diagnostic_tail_preserves_traceback_and_last_phase(tmp_path):
    log=tmp_path/"child.log"
    log.write_text("old output\n"+"GRAPHICS PHASE "+json.dumps({"phase":"gpu_copper_mesh","polygons":12})+
                   "\nTraceback (most recent call last):\nValueError: invalid polygon\n")
    diag=diagnostic_tail(log)
    assert diag["last_phase"]=="gpu_copper_mesh"
    assert diag["phases"][0]["polygons"]==12
    assert "ValueError: invalid polygon" in diag["log_tail"]
    assert not diag["log_truncated"]
    assert diagnostic_tail(log,10)["log_truncated"]


@pytest.mark.parametrize("mode",["path","path_noaa","thin_aa","thin_noaa","polyline","polyline_thin","lines_thin"])
def test_stroke_modes_keep_open_subpaths_independent(mode):
    from PySide6.QtGui import QImage,QPainter,QPainterPath,QPen,QColor
    from pcb_studio.presentation.raster_strokes import draw_isolation
    image=QImage(80,80,QImage.Format.Format_RGB32)
    image.fill(QColor("black"))
    path=QPainterPath()
    path.moveTo(10,10)
    path.lineTo(30,10)
    path.lineTo(30,30)
    path.moveTo(50,50)
    path.lineTo(70,50)
    painter=QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("white"),1.6))
    draw_isolation(painter,path,mode)
    assert painter.pen().widthF()==1.6
    assert painter.testRenderHint(QPainter.RenderHint.Antialiasing)
    painter.end()
    assert image.pixelColor(20,10).red()>0
    assert image.pixelColor(60,50).red()>0
    assert image.pixelColor(20,20).red()==0 # no closure of first open path
    assert image.pixelColor(40,40).red()==0 # no bridge between subpaths
