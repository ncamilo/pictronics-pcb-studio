import json
import pytest
from pcb_studio.domain.autolevel import ScanPlan,plan_grid_counts
from pcb_studio.domain.height_map_file import SavedMap,save_map,load_map

def example():
    return SavedMap(ScanPlan(plan_grid_counts(10,50,10,55,6,6),-2,1,5),
        (-377.,-377.,-40.),tuple(-.084-i*.004 for i in range(36)),
        "2026-11-29T23:00:00+00:00")

def test_roundtrip_preserves_signed_heights_and_shifted_grid(tmp_path):
    p=tmp_path/"height.json"
    s=example()
    save_map(p,s)
    assert load_map(p)==s
    h=load_map(p).height_map()
    assert h.interpolate(10,10)==pytest.approx(-.084)
    assert h.interpolate(50,55)==pytest.approx(-.224)
    assert h.reference is None
    with pytest.raises(ValueError):
        h.interpolate(0,0)

@pytest.mark.parametrize("key,value",[("version",True),("units","inch"),("heights",[0]),
    ("heights",[float("nan")]*36),("heights",[-3]*36),("g54",[0,0]),("x",[10,10]),
    ("completed_at","2026-11-29T23:00:00"),("plan",{})])
def test_reject_invalid_map(tmp_path,key,value):
    p=tmp_path/"bad.json"
    obj=example().to_dict()
    obj[key]=value
    p.write_text(json.dumps(obj))
    with pytest.raises(ValueError):
        load_map(p)

def test_size_and_duplicate_keys(tmp_path):
    p=tmp_path/"bad.json"
    p.write_text(" "* (1024*1024+1))
    with pytest.raises(ValueError,match="too large"):
        load_map(p)
    p.write_text('{"format":"x","format":"y"}')
    with pytest.raises(ValueError,match="Duplicate"):
        load_map(p)
