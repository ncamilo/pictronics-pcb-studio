"""Offline microbenchmarks for exact spatial queries and finite coordinates."""
from math import isfinite
from statistics import median
from time import perf_counter

import numpy as np
from shapely import get_coordinates
from shapely.geometry import box, Point, MultiPolygon
from pcb_studio.infrastructure.cam.multi_tool_preview import _ProbeIndex


def main():
    pads=[box(2+3*x,2+3*y,3+3*x,3+3*y) for x in range(12) for y in range(8)]
    sweeps=[p.buffer(.08+i*.12,quad_segs=64).boundary.buffer(.075,quad_segs=64)
            for p in pads for i in range(5)]
    probes=tuple(Point(*p.buffer(.11,quad_segs=64).exterior.coords[i])
                 for p in pads for i in range(0,240,10))
    probes+=(probes[0],Point(-50,-50))
    def run(indexed):
        start=perf_counter()
        index=_ProbeIndex(probes,indexed=indexed)
        missing=set(range(len(probes)))
        results=[]
        for swept in sweeps:
            reached=index.reached(swept,missing)
            missing.difference_update(reached)
            results.append(reached)
        return perf_counter()-start,(results,missing)
    timings={False:[],True:[]}
    reference=None
    for trial in range(3):
        for indexed in ((False,True) if trial%2==0 else (True,False)):
            seconds,result=run(indexed)
            timings[indexed].append(seconds)
            if reference is None:
                reference=result
            assert result==reference
    a,b=(median(timings[v]) for v in (False,True))
    print(f"Critical probes: {len(probes)} points, {len(sweeps)} sweeps, "
          f"scan={a:.6f}s, index={b:.6f}s, speedup={a/b:.2f}x; exact results equal")
    shape=MultiPolygon([p.buffer(.15,quad_segs=64) for p in pads])
    timings={False:[],True:[]}
    def old():
        return all(isfinite(v) for pt in get_coordinates(shape) for v in pt)
    def new():
        return np.isfinite(get_coordinates(shape)).all()
    for trial in range(7):
        for vector in ((False,True) if trial%2==0 else (True,False)):
            fn=new if vector else old
            start=perf_counter()
            for _ in range(20):
                assert fn()
            timings[vector].append((perf_counter()-start)/20)
    a,b=(median(timings[v]) for v in (False,True))
    print(f"Finite coordinates: {len(get_coordinates(shape))}; "
          f"scalar={a*1000:.6f}ms; vector={b*1000:.6f}ms; speedup={a/b:.2f}x")
    print("Microbenchmarks only; not full CAM speedup.")


if __name__=="__main__":
    main()
