"""Nominal Jog preflight tests; use captured Masuter Pro dimensions as fixture."""
import pytest
from pcb_studio.domain.machine_profile import MachineEnvelope,parse_grbl_settings
from pcb_studio.domain.jog_preview import preview_jog
from test_machine_profile import snapshot,VALUES

@pytest.fixture
def envelope():
    p=parse_grbl_settings(snapshot(VALUES|{130:380,131:380,132:50,110:2000,111:2000,
                                         112:500,120:300,121:300,122:30,102:1600,27:3}))
    return MachineEnvelope(p,(-380.,-380.,-50.))

HOME=(-377.,-377.,-3.)

@pytest.mark.parametrize("axis,delta,target",[
    ("X",1,(-376.,-377.,-3.)),("Y",1,(-377.,-376.,-3.)),("Z",-1,(-377.,-377.,-4.)),
    ("X",-1,(-378.,-377.,-3.)),("Z",1,(-377.,-377.,-2.))])
def test_small_jog_preview(envelope,axis,delta,target):
    result=preview_jog(envelope,HOME,axis,delta,30,margin_mm=1)
    assert result.start==HOME and result.target==target

@pytest.mark.parametrize("axis,delta",[("X",-3),("Y",-5),("Z",3),("X",400),("Z",-50)])
def test_nominal_margin_rejects_outside(envelope,axis,delta):
    with pytest.raises(ValueError,match="outside nominal envelope"):
        preview_jog(envelope,HOME,axis,delta,30,margin_mm=1)

@pytest.mark.parametrize("axis,delta,feed,margin",[("A",1,30,1),("X",0,30,1),
    ("X",float("nan"),30,1),("X",1,0,1),("Z",1,501,1),("X",1,30,0)])
def test_invalid_preview(envelope,axis,delta,feed,margin):
    with pytest.raises(ValueError):
        preview_jog(envelope,HOME,axis,delta,feed,margin_mm=margin)

def test_unknown_or_outside_start_rejected(envelope):
    for start in (None,(-381.,-377.,-3.),(-377.,-380.,-3.)):
        with pytest.raises(ValueError):
            preview_jog(envelope,start,"X",1,30,margin_mm=1)
