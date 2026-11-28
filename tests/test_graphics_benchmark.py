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
from benchmark_graphics import compare,geometry_identity
from benchmark_board_render import fixture
from pcb_studio.domain.work_frame import WorkFrame


def test_geometry_fingerprint_and_comparison():
    p,c=fixture(1200)
    first=geometry_identity(p,c,WorkFrame())
    assert first==geometry_identity(p,c,WorkFrame())
    assert first!=geometry_identity(p,c,WorkFrame((1.,0.)))
    assert not compare({"status":"failed"},{"status":"ok"})["comparable"]
    a=dict(status="ok",geometry=first,system={"qt_platform":"xcb"},device_pixel_ratio=1.,
           memory={"sampled_peak_rss_bytes":100},views=[{"zoom":1,"median_seconds":0.04}])
    b=a|{"memory":{"sampled_peak_rss_bytes":200},"views":[{"zoom":1,"median_seconds":0.01}]}
    assert compare(a,b)["views"][0]["cpu_over_gpu"]==4.
    assert compare(a,b)["gpu_additional_peak_rss_bytes"]==100
    assert not compare(a,b|{"geometry":{}})["comparable"]


def test_isolated_cpu_report(tmp_path):
    out=tmp_path/"report.json"
    subprocess.run([sys.executable,str(ROOT/"research/benchmark_graphics.py"),"--engine","cpu",
                    "--headless","--vertices","1200","--frames","2","--output",str(out)],
                   check=True,timeout=60)
    r=json.loads(out.read_text())
    cpu=r["engines"]["cpu"]
    assert cpu["status"]=="ok" and not cpu["manufacturing_ready"]
    assert cpu["memory"]["sampled_peak_rss_bytes"]>=cpu["memory"]["baseline_rss_bytes"]>0
    assert cpu["geometry"]["isolation_vertices"]>=1200
    assert [v["zoom"] for v in cpu["views"]]==[1,8,64]
    assert all(v["median_seconds"]>0 for v in cpu["views"])
