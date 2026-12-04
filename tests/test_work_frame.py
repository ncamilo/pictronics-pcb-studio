import pytest
from pcb_studio.domain.work_frame import WorkFrame,corner_frame


@pytest.mark.parametrize("mirror,expected",[
    ("none",(3,4)),("x",(-3,4)),("y",(3,-4))])
def test_inverse_and_z(mirror,expected):
    f=WorkFrame((10,-20),mirror)
    assert f.to_work((13,-16))==expected
    assert f.to_board(expected)==(13,-16)
    assert f.xyz((13,-16,-0.1))==(*expected,-0.1)


@pytest.mark.parametrize("mirror",["none","x","y"])
def test_positive_corner(mirror):
    bounds=(100,-50,160.8,-22.9)
    f=corner_frame(bounds,mirror)
    assert f.bounds(bounds)==pytest.approx((0,0,60.8,27.1))
    assert f.to_work(f.origin)==(0,0)


@pytest.mark.parametrize("origin,mirror",[
    ((float("nan"),0),"none"),((0,0),"xy"),((0,),"none")])
def test_invalid(origin,mirror):
    with pytest.raises(ValueError):
        WorkFrame(origin,mirror)


@pytest.mark.parametrize("mirror,expected,axis,pins",[
    ("x",(70.,25.),50.,((50.,5.),(50.,55.))),
    ("y",(30.,35.),30.,((5.,30.),(95.,30.)))])
def test_double_side_registration(mirror,expected,axis,pins):
    from pcb_studio.domain.work_frame import plan_double_side_registration
    p=plan_double_side_registration((10.,10.,90.,50.),(0.,0.,100.,60.),mirror,
                                    pin_diameter_mm=3.,clearance_mm=1.)
    assert p.top.to_work((30.,25.))==(30.,25.)
    assert p.bottom.to_work((30.,25.))==expected
    assert p.axis_mm==axis and p.pin_centers_source==pins
    assert p.pin_centers_work==pins
    assert tuple(p.bottom.to_work(v) for v in pins)==pins
    assert p.top.bounds((0.,0.,100.,60.))==p.bottom.bounds((0.,0.,100.,60.))
    assert p.bottom.to_board(expected)==(30.,25.)


@pytest.mark.parametrize("mirror",["x","y"])
def test_registration_translated_asymmetric_board(mirror):
    from pcb_studio.domain.work_frame import plan_double_side_registration
    stock=(100.,-50.,200.,10.)
    board=(112.,-38.,182.,-2.)
    p=plan_double_side_registration(board,stock,mirror,pin_diameter_mm=3.,clearance_mm=2.)
    assert p.top.bounds(stock)==p.bottom.bounds(stock)==(0.,0.,100.,60.)
    for pin in p.pin_centers_source:
        assert p.top.to_work(pin)==p.bottom.to_work(pin)
    x,y=p.top.to_work((130.,-25.))
    assert p.bottom.to_work((130.,-25.))==((100-x,y) if mirror=="x" else (x,60-y))


@pytest.mark.parametrize("board,stock,mirror,d,c",[
    ((0,0,90,50),(0,0,100,60),"x",3,1),
    ((10,10,90,50),(0,0,100,60),"none",3,1),
    ((10,10,90,50),(0,0,100,60),"x",0,1),
    ((10,10,90,50),(0,0,100,60),"x",3,-1),
    ((10,10,110,50),(0,0,100,60),"y",3,1),
    ((10,10,90,50),(0,0,100,60),"y",8,2),
    ((10,10,90,50),(0,0,float("nan"),60),"y",3,1),
    ((1,10,3,50),(0,0,4,60),"x",3,1)])
def test_registration_rejects_invalid_or_insufficient_stock(board,stock,mirror,d,c):
    from pcb_studio.domain.work_frame import plan_double_side_registration
    with pytest.raises(ValueError):
        plan_double_side_registration(board,stock,mirror,pin_diameter_mm=d,clearance_mm=c)
