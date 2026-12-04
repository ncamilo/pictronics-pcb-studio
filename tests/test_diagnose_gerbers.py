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


def test_easyeda_zip_diagnoses_actual_import_path(tmp_path,monkeypatch):
    from zipfile import ZipFile
    from diagnose_gerbers import inspect_easyeda_zip
    from test_gerbonara_adapter import EASYEDA_OUTLINE,EASYEDA_DRILL
    monkeypatch.setenv("PCB_STUDIO_DISABLE_CACHE","1")
    archive=tmp_path/"easyeda.zip"
    fixture=ROOT/"examples"/"synthetic_board"
    with ZipFile(archive,"w") as z:
        z.write(fixture/"bottom.gbr","layers/Gerber_BottomLayer.GBL")
        z.write(fixture/"bottom.gbr","layers/Gerber_TopLayer.GTL")
        z.writestr("layers/Gerber_BoardOutlineLayer.GKO",EASYEDA_OUTLINE)
        z.writestr("layers/Drill_PTH_Through.DRL",EASYEDA_DRILL)
        z.writestr("layers/Gerber_TopSilkscreenLayer.GTO","not a CAM source")
    raw=inspect_easyeda_zip(archive)
    assert raw["project"]["status"]=="ok"
    assert not raw["project"]["outline_closed"]
    assert raw["project"]["copper_layers"]==2 and raw["project"]["drills"]==3
    assert any(row["status"]=="open_outline" for row in raw["layers"])
    fixed=inspect_easyeda_zip(archive,repair_outline=True)
    assert fixed["project"]["status"]=="ok" and fixed["project"]["outline_closed"]
    assert fixed["all_layers_ok"] and not fixed["manufacturing_ready"]


def test_easyeda_zip_rejects_ambiguous_layer(tmp_path):
    from zipfile import ZipFile
    from diagnose_gerbers import inspect_easyeda_zip
    archive=tmp_path/"duplicate.zip"
    with ZipFile(archive,"w") as z:
        z.writestr("a/Gerber_BottomLayer.GBL","first")
        z.writestr("b/Gerber_BottomLayer.GBL","second")
    with pytest.raises(ValueError,match="Ambiguous"):
        inspect_easyeda_zip(archive)
