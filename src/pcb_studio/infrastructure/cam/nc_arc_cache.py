"""Bounded disposable cache of compact XY word templates, never certificates.

The writer can reuse templates but the disk verifier still parses every
command and checks its source span, rounded geometry and copper clearance.
Templates exclude feed, Z and spindle settings. Never cache executable code.
"""
from hashlib import sha256
from itertools import pairwise
from struct import pack
import re

from pcb_studio.infrastructure.cam import project_cache as pc
from pcb_studio.infrastructure.cam.nc_arc import encode_path
from pcb_studio.infrastructure.cam.gcode_readback import NUM

MAX_COMMANDS=200_000
MAX_PATHS=100_000
MAX_BYTES=24*1024*1024
WORD=re.compile(r"(?:G1 X"+NUM+r" Y"+NUM+r"|G[23] X"+NUM+r" Y"+NUM+r" I"+NUM+r" J"+NUM+r")")


def stage_key(paths,frame,radius,context,*,vectorized=True):
    h=sha256()
    def add(data):
        h.update(pack(">Q",len(data)))
        h.update(data)
    add(b"nc-xy-templates-v1")
    add(b"vector-proposal" if vectorized else b"scalar-proposal")
    add(pc.engine_fingerprint().encode())
    add(pack(">dddd",*frame.origin,radius,context[1]))
    add(frame.mirror.encode())
    sweep=context[0]
    for polygons in (sweep.copper,sweep.boards):
        add(pack(">Q",len(polygons)))
        for polygon in polygons:
            add(polygon.wkb)
    add(pack(">Q",len(paths)))
    for path in paths:
        add(pack(">Q",len(path)))
        # Fixed-size binary encoding preserves exact source order and values.
        for xy in path:
            h.update(pack(">dd",*xy))
    return h.hexdigest()


def _valid(record,paths):
    if not isinstance(record,dict) or record.keys()!={"kind","rows"} or record["kind"]!="nc-xy-v1":
        return False
    rows=record["rows"]
    if type(rows) is not list or len(rows)!=len(paths) or len(rows)>MAX_PATHS:
        return False
    total=0
    for row,path in zip(rows,paths):
        if type(row) is not list:
            return False
        total+=len(row)
        if total>MAX_COMMANDS:
            return False
        count=0
        for item in row:
            if (type(item) is not list or len(item)!=2 or type(item[0]) is not str
                    or len(item[0])>128 or WORD.fullmatch(item[0]) is None
                    or type(item[1]) is not int or not 1<=item[1]<=256):
                return False
            count+=item[1]
        if count!=sum(a!=b for a,b in pairwise(path)):
            return False
    return True


class ArcPlanCache:
    def __init__(self,paths,frame,radius,context,*,vectorized=True):
        self.vectorized=vectorized
        self.key=None
        self.rows={}
        self.total=0
        self.hit=False
        self.status="disabled"
        self.paths=paths
        self.frame=frame
        self.radius=radius
        self.context=context
        self.collect=len(paths)<=MAX_PATHS
        if not self.collect:
            self.status="resource_limit"
        elif pc.cache_directory() is not None:
            try:
                self.key=stage_key(paths,frame,radius,context,vectorized=vectorized)
                record=pc.read_cache_payload(self.key,limit=MAX_BYTES)
                if _valid(record,paths):
                    self.rows=dict(enumerate(record["rows"]))
                    self.hit=True
                    self.status="hit"
                else:
                    self.status="miss"
            except (OSError,ValueError,TypeError,OverflowError,ImportError):
                self.key=None
                self.status="unavailable"

    def words(self,index,feed):
        if index in self.rows:
            for word,count in self.rows[index]:
                yield f"{word} F{feed}",count
            return
        row=[]
        for word,count in encode_path(self.paths[index],self.frame,self.radius,self.context,"1.000000",
                                      vectorized=self.vectorized):
            template=word.rsplit(" F",1)[0]
            if self.collect:
                if self.total+len(row)>=MAX_COMMANDS:
                    self.collect=False
                    self.rows.clear()
                    row.clear()
                    self.status="resource_limit"
                else:
                    row.append([template,count])
            yield f"{template} F{feed}",count
        if self.collect:
            self.rows[index]=row
            self.total+=len(row)

    def save_verified(self):
        if self.hit or self.key is None or not self.collect or len(self.rows)!=len(self.paths):
            return
        record={"kind":"nc-xy-v1","rows":[self.rows[i] for i in range(len(self.paths))]}
        if pc.write_cache_payload(self.key,record,limit=MAX_BYTES):
            self.status="saved"
        else:
            self.status="unavailable"

    def invalidate(self):
        # A structurally valid but semantically invalid hit cannot publish
        # an NC file. Remove it so the next export recomputes from geometry.
        root=pc.cache_directory()
        if self.hit and root is not None and self.key is not None:
            try:
                (root/(self.key+".cache")).unlink()
            except OSError:
                pass
