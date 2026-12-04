import pytest
from pcb_studio.presentation.graphics_policy import Capabilities,select_renderer,parse_probe

HW=Capabilities("4.6","Example hardware","Example vendor",0.01)
SW=Capabilities("4.5","llvmpipe (LLVM)","Mesa",0.02)
SLOW=Capabilities("4.6","Example hardware","Example vendor",0.08)
OLD=Capabilities("2.1","GDI Generic","Microsoft",0.01)

@pytest.mark.parametrize("mode,n,caps,expected",[
    ("cpu",1000000,HW,"cpu"),("auto",99999,None,"cpu"),
    ("auto",1000000,None,"probe"),("auto",1000000,HW,"gpu"),
    ("auto",1000000,SW,"cpu"),("auto",1000000,SLOW,"cpu"),
    ("auto",1000000,OLD,"cpu"),("gpu",1,None,"probe"),
    ("gpu",1,SW,"gpu"),("gpu",1,OLD,"cpu")])
def test_selection(mode,n,caps,expected):
    assert select_renderer(mode,n,caps)[0]==expected

def test_parse_probe():
    s='GRAPHICS PROBE {"version":"4.5 (Compatibility Profile)","renderer":"llvmpipe","vendor":"Mesa","capture_seconds":0.02}'
    caps=parse_probe("warning\n"+s)
    assert caps.supported and caps.software
    for bad in ("",s+"\n"+s,s.replace("0.02","NaN"),s.replace("4.5","2.1"),s.replace("0.02","true")):
        with pytest.raises(ValueError):
            parse_probe(bad)
