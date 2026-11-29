import pytest
from pcb_studio.domain.autolevel import plan_grid,HeightMap,Grid

def test_grid_spacing_endpoints_and_serpentine():
    g=plan_grid(0,12,-2,5,5)
    assert g.x==pytest.approx((0,4,8,12))
    assert g.y==pytest.approx((-2,1.5,5))
    assert g.count==12
    assert g.scan_points()[:8]==((0,-2),(4,-2),(8,-2),(12,-2),
                                  (12,1.5),(8,1.5),(4,1.5),(0,1.5))

@pytest.mark.parametrize("args",[(0,0,0,1,1),(0,1,2,1,1),(0,1,0,1,0),
    (0,100,0,100,.1),(0,float("nan"),0,1,1),(0,10001,0,1,1)])
def test_invalid_grid(args):
    with pytest.raises(ValueError):
        plan_grid(*args)

def test_signed_bilinear_and_compensation():
    g=plan_grid(0,10,0,10,10)
    h=HeightMap(g)
    for r,c,z in ((0,0,0),(0,1,.2),(1,0,-.1),(1,1,.5)):
        h.set_sample(r,c,z)
    assert h.complete and h.stats()==pytest.approx((-.1,.5,.6))
    assert h.interpolate(5,5)==pytest.approx(.15)
    assert h.interpolate(10,10)==pytest.approx(.5)
    assert h.compensated_z(5,5,-.1)==pytest.approx(.05)
    with pytest.raises(ValueError,match="outside"):
        h.interpolate(10.001,5)
    h.set_sample(0,1,None)
    assert not h.complete
    with pytest.raises(ValueError,match="Complete"):
        h.interpolate(5,5)

def test_missing_and_invalid_samples():
    h=HeightMap(plan_grid(0,1,0,1,1))
    assert h.stats() is None
    with pytest.raises(ValueError):
        h.set_sample(0,0,float("inf"))
    with pytest.raises(ValueError):
        h.set_sample(-1,0,0.)
    assert not h.samples

def test_invalid_grid_order():
    with pytest.raises(ValueError):
        Grid((0.,0.),(0.,1.))
