"""Disposable display-only scene and reduced LOD arrays, never native GL objects."""
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from time import perf_counter
from zipfile import ZipFile,BadZipFile
import sys
import numpy as np
import shapely
from pcb_studio.domain.pcb import outline_boards
from pcb_studio.infrastructure.cam import project_cache as pc
from pcb_studio.presentation import gpu_board as gb
from pcb_studio.presentation.gpu_lod import IsolationLOD,level_from_arrays
from pcb_studio.presentation.render_buffers import LOD_TOLERANCES,MIN_STAGE_VERTICES

LOD_LIMIT=8*1024*1024
DECODE_ERRORS=(ValueError,TypeError,KeyError,IndexError,OverflowError,OSError,EOFError,BadZipFile)


@lru_cache(maxsize=1)
def fingerprint():
    h=sha256(repr(("gpu-cache-v1",sys.version,sys.platform,shapely.geos_version_string,
                    tuple(version(n) for n in ("numpy","shapely","gerbonara")))).encode())
    root=Path(__file__).resolve().parent
    for name in ("gpu_cache.py","gpu_board.py","gpu_lod.py","gpu_preview.py","render_buffers.py"):
        h.update(name.encode())
        h.update((root/name).read_bytes())
    for name in ("pcb.py","work_frame.py"):
        h.update(name.encode())
        h.update((root.parent/"domain"/name).read_bytes())
    return h.digest()


def _add(h,value):
    h.update(repr(value).encode())
    h.update(b"\\0")


def _array(h,values,dtype="<f8"):
    arr=np.asarray(values,dtype=dtype)
    _add(h,arr.shape)
    h.update(arr.tobytes())


def scene_key(project,cam,frame,hidden):
    h=sha256(fingerprint()+b"scene")
    _add(h,frame.mirror)
    _array(h,frame.origin)
    _add(h,tuple(sorted(hidden)))
    boards=outline_boards(project.outline)
    _add(h,len(boards))
    def polygon(p):
        _array(h,p.exterior)
        _add(h,len(p.holes))
        for ring in p.holes:
            _array(h,ring)
    for b in boards:
        polygon(b)
    _add(h,len(project.copper))
    for layer in project.copper:
        _add(h,(layer.side,len(layer.polygons)))
        for p in layer.polygons:
            polygon(p)
    _add(h,len(project.drills))
    for layer in project.drills:
        _add(h,(len(layer.drills),len(layer.slots)))
        for d in layer.drills:
            _array(h,(*d.center,d.diameter_mm))
        for s in layer.slots:
            _array(h,(*s.start,*s.end,s.diameter_mm))
    _add(h,len(cam["stages"]))
    for stage in cam["stages"]:
        _add(h,(stage["operation"],len(stage["paths"])))
        for path in stage["paths"]:
            _array(h,path)
    _add(h,len(cam["tab_gaps"]))
    for gap in cam["tab_gaps"]:
        _array(h,gap)
    return h.hexdigest()


def cached_board(project,cam,frame,hidden=(),*,diagnostic=None):
    phase=diagnostic or (lambda *a,**kw:None)
    if pc.cache_directory() is None:
        phase("gpu_scene_cache",status="disabled")
        return gb.prepare_board(project,cam,frame,hidden,diagnostic=diagnostic)
    hidden=frozenset(hidden)
    start=perf_counter()
    key=scene_key(project,cam,frame,hidden)
    phase("gpu_scene_cache_key",seconds=perf_counter()-start)
    start=perf_counter()
    payload=pc.read_cache_bytes(key,limit=gb.MAX_SNAPSHOT_BYTES+65)
    if payload is not None:
        try:
            result=gb.read_board(BytesIO(payload))
        except DECODE_ERRORS:
            pass
        else:
            phase("gpu_scene_cache",status="hit",seconds=perf_counter()-start,bytes=len(payload))
            return result
    phase("gpu_scene_cache",status="miss",seconds=perf_counter()-start)
    result=gb.prepare_board(project,cam,frame,hidden,diagnostic=diagnostic)
    start=perf_counter()
    try:
        stream=BytesIO()
        gb.write_board_arrays(stream,*result)
        saved=pc.write_cache_bytes(key,stream.getvalue(),limit=gb.MAX_SNAPSHOT_BYTES+65)
    except DECODE_ERRORS:
        saved=False
    phase("gpu_scene_cache",status="saved" if saved else "not_saved",seconds=perf_counter()-start)
    return result


def lod_key(pos,edges,budget):
    h=sha256(fingerprint()+b"lod")
    _add(h,budget)
    _array(h,pos,"<f4")
    _array(h,edges,"<u4")
    return h.hexdigest()


def _decode_lod(payload,pos,edges,budget):
    # Full resolution is reconstructed from the already validated scene.
    # Only reduced positions and edges are stored, not duplicate full arrays.
    stream=BytesIO(payload)
    with ZipFile(stream) as z:
        if sum(i.file_size for i in z.infolist())>LOD_LIMIT:
            raise ValueError("LOD cache size exceeded")
    stream.seek(0)
    with np.load(stream,allow_pickle=False) as data:
        ts=data["tolerances"]
        if ts.dtype!=np.float64 or ts.ndim!=1 or len(ts)>len(LOD_TOLERANCES):
            raise ValueError("Invalid LOD tolerances")
        if len(set(ts))!=len(ts) or any(t not in LOD_TOLERANCES for t in ts):
            raise ValueError("Invalid LOD tolerances")
        if set(data.files)!={"tolerances"}|{f"{k}{i}" for i in range(len(ts)) for k in ("p","e")}:
            raise ValueError("Invalid LOD cache arrays")
        lod=IsolationLOD(pos,edges,extra_budget=0)
        full=lod.levels[0.]
        full_starts=full.edges[full.edge_offsets[:-1],0]
        full_ends=full.edges[full.edge_offsets[1:]-1,1]
        count=0
        for i,t in enumerate(ts):
            p,e=data[f"p{i}"],data[f"e{i}"]
            count+=len(p)
            if count>budget or len(p)>=len(pos):
                raise ValueError("LOD vertex budget exceeded")
            level,_=level_from_arrays(p,e)
            if len(level.bounds)!=len(full.bounds):
                raise ValueError("LOD path count mismatch")
            starts=level.edges[level.edge_offsets[:-1],0]
            ends=level.edges[level.edge_offsets[1:]-1,1]
            if not (np.array_equal(p[starts],pos[full_starts]) and np.array_equal(p[ends],pos[full_ends])):
                raise ValueError("LOD endpoint mismatch")
            lod.levels[float(t)]=level
        return lod


def cached_lod(pos,edges,budget,*,diagnostic=None):
    phase=diagnostic or (lambda *a,**kw:None)
    if pc.cache_directory() is None or len(pos)<MIN_STAGE_VERTICES:
        phase("gpu_lod_cache",status="disabled" if pc.cache_directory() is None else "small")
        return IsolationLOD(pos,edges,extra_budget=budget)
    start=perf_counter()
    key=lod_key(pos,edges,budget)
    payload=pc.read_cache_bytes(key,limit=LOD_LIMIT+65)
    if payload is not None:
        try:
            lod=_decode_lod(payload,pos,edges,budget)
        except DECODE_ERRORS:
            pass
        else:
            phase("gpu_lod_cache",status="hit",seconds=perf_counter()-start,bytes=len(payload))
            return lod
    phase("gpu_lod_cache",status="miss",seconds=perf_counter()-start)
    lod=IsolationLOD(pos,edges,extra_budget=budget)
    start=perf_counter()
    levels=[(t,l) for t,l in lod.levels.items() if t]
    arrays={"tolerances":np.asarray([t for t,_ in levels],dtype=np.float64)}
    for i,(_,l) in enumerate(levels):
        arrays[f"p{i}"]=l.pos
        arrays[f"e{i}"]=l.edges
    stream=BytesIO()
    np.savez(stream,**arrays)
    saved=pc.write_cache_bytes(key,stream.getvalue(),limit=LOD_LIMIT+65)
    phase("gpu_lod_cache",status="saved" if saved else "not_saved",seconds=perf_counter()-start)
    return lod
