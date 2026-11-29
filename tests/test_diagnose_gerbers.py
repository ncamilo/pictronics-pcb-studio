from pathlib import Path
import sys
import pytest
pytest.importorskip("gerbonara")
pytest.importorskip("shapely")
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"research"))
from diagnose_gerbers import inspect_sources


def test_report_all_layers_even_after_failure(tmp_path):
    fixture=ROOT/"examples"/"synthetic_board"
    bad=tmp_path/"open-outline.gbr"
    bad.write_text("%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0.1*%\nD10*\nX0Y0D02*\nX10000000Y0D01*\nM02*\n")
    report=inspect_sources([("outline",bad),("bottom",fixture/"bottom.gbr"),
                            ("drill",fixture/"drills.drl")])
    assert not report["all_layers_ok"] and not report["manufacturing_ready"]
    assert [r["status"] for r in report["layers"]]==["failed","ok","ok"]
    assert "closed and simple" in report["layers"][0]["error"]
    assert report["layers"][2]["counts"]["drills"]==2
