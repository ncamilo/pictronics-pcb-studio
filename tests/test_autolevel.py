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


def test_independent_counts_and_scan_geometry():
    from pcb_studio.domain.autolevel import plan_grid_counts,ScanPlan
    g=plan_grid_counts(0,20,0,10,5,3)
    assert g.count==15 and g.x==(0,5,10,15,20) and g.y==(0,5,10)
    p=ScanPlan(g,-1,2,10)
    assert p.nominal_xy_mm()==70
    assert p.perimeter()==((0,0,2),(20,0,2),(20,10,2),(0,10,2),(0,0,2))
    with pytest.raises(ValueError):
        ScanPlan(g,2,2,10)

def test_map_reference_is_non_destructive_and_invalidated_on_edit():
    h=HeightMap(plan_grid(0,10,0,10,10))
    for r,c,z in ((0,0,0),(0,1,.2),(1,0,-.1),(1,1,.5)):
        h.set_sample(r,c,z)
    old=dict(h.samples)
    assert h.set_zero(5,5)==pytest.approx(.15)
    assert h.compensated_z(5,5,-.1)==pytest.approx(-.1)
    assert h.samples==old
    h.set_sample(0,0,.1)
    assert h.reference is None


@pytest.mark.parametrize("corner,first",[
    ("min-min",(4,7)),("max-min",(14,7)),("min-max",(4,17)),("max-max",(14,17))])
def test_scan_start_corner_and_unchanged_grid(corner,first):
    from pcb_studio.domain.autolevel import ScanPlan
    g=plan_grid(4,14,7,17,5)
    p=ScanPlan(g,-2,1,10,1000,300,corner)
    assert p.first_xy==first
    assert p.perimeter()[0]==(*first,1)
    assert len(set(p.scan_points()))==g.count
    assert set(p.scan_points())==set(g.scan_points())
    assert p.max_probe_travel==3
    assert p.nominal_xy_mm()==40
    assert p.full_depth_seconds()==pytest.approx(169.8)

def test_scan_machine_preflight_checks_z_window_and_rates():
    from pcb_studio.domain.autolevel import ScanPlan
    from pcb_studio.infrastructure.cnc.grbl_jog import envelope_from_home
    from test_grbl_jog import SETTINGS,HOME
    e=envelope_from_home(SETTINGS,HOME)
    g=plan_grid(0,10,0,10,5)
    assert not ScanPlan(g,-2,1,10).check_machine(e,(-377.,-377.,-40.))
    assert any("Z" in v for v in ScanPlan(g,-2,1,10).check_machine(e,(-377.,-377.,-47.293)))
    assert "XY feed exceeds axis rate" in ScanPlan(g,-2,1,10,2500,300).check_machine(e,(-377.,-377.,-40.))
    assert "Z feed exceeds axis rate" in ScanPlan(g,-2,1,10,1000,600).check_machine(e,(-377.,-377.,-40.))


def test_scan_preview_orders_xy_probe_and_conditional_retract():
    from pcb_studio.domain.autolevel import ScanPlan
    p=ScanPlan(plan_grid(0,10,0,5,5),-2,1,10,1000,300,"max-min")
    steps=list(p.preview_steps())
    assert len(steps)==3*p.grid.count
    for i,(r,c) in enumerate(p.scan_indices()):
        a,b,z=steps[3*i:3*i+3]
        x,y=p.grid.x[c],p.grid.y[r]
        assert (a.kind,b.kind,z.kind)==("travel_xy","probe_z","retract_if_contact")
        assert a.target==z.target==(x,y,1)
        assert b.target==(x,y,-2) and b.sample==(r,c)
        assert (a.feed_mm_min,b.feed_mm_min,z.feed_mm_min)==(1000,10,300)


def test_automatic_and_explicit_scan_timeouts():
    from pcb_studio.domain.autolevel import ScanPlan,plan_grid_counts
    from dataclasses import replace
    p=ScanPlan(plan_grid_counts(0,20,0,20,3,3),-2,1,5,1000,300)
    assert p.effective_point_timeout_s==69
    assert p.effective_scan_timeout_s==652
    q=replace(p,point_timeout_s=90,scan_timeout_s=900)
    assert (q.effective_point_timeout_s,q.effective_scan_timeout_s)==(90,900)
    with pytest.raises(ValueError,match="Timeout"):
        replace(p,point_timeout_s=-1)
