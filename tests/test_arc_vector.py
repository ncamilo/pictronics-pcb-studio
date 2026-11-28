import pytest
pytest.importorskip("numpy")
from math import cos,sin,pi
from random import Random
from time import perf_counter
import json
from pcb_studio.infrastructure.cam.arc_study import fit_spans,verify_spans,arc_bound
from pcb_studio.infrastructure.cam.arc_vector import ArcProposalWorkspace


def curve(r,n,sweep,origin=(0.,0.)):
    return tuple((origin[0]+r*cos(sweep*i/n),origin[1]+r*sin(sweep*i/n)) for i in range(n+1))


def test_scalar_equivalence_on_varied_and_adversarial_curves():
    rng=Random(129)
    cases=[]
    for r in (0.005,0.15,1.,5.,100.):
        for n in (64,127,128,256,513):
            for sweep in (0.019999999999,0.02,pi/2,pi/2+1e-10,2*pi):
                p=curve(r,n,sweep,(123.4,-45.6))
                cases.extend((p,p[::-1]))
    for _ in range(60):
        p=curve(rng.uniform(0.1,10),rng.randrange(65,270),rng.uniform(0.02,3))
        k=rng.randrange(1,len(p)-1)
        q=list(p)
        q[k]=(q[k][0]+rng.uniform(-0.002,0.002),q[k][1])
        cases.extend((tuple(q),p[:k]+(p[k-1],)+p[k:]))
    for p in cases:
        scalar=list(fit_spans(p,vectorized=False))
        vector=list(fit_spans(p))
        assert vector==scalar
        assert verify_spans(p,vector)==verify_spans(p,scalar)


def test_borderline_angle_uses_scalar():
    p=curve(5.,128,pi/2)
    ws=ArcProposalWorkspace(p)
    assert ws.fits(p,0,128,(0.,0.),False,0.001) is None
    assert arc_bound(p,0,128,(0.,0.),False,0.001) is not None


def test_long_arc_proposal_benchmark():
    paths=[curve(0.5+(i%10)/10,256,1.4,(i/2,2.0)) for i in range(600)]
    start=perf_counter()
    scalar=[list(fit_spans(p,vectorized=False)) for p in paths]
    scalar_seconds=perf_counter()-start
    start=perf_counter()
    vector=[list(fit_spans(p,vectorized=True)) for p in paths]
    vector_seconds=perf_counter()-start
    assert vector==scalar
    print("ARC PROPOSAL BENCHMARK "+json.dumps(dict(paths=len(paths),
          source_edges=600*256,scalar_seconds=scalar_seconds,
          vector_seconds=vector_seconds,speedup=scalar_seconds/vector_seconds,
          identical=True)),flush=True)
