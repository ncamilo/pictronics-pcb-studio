"""Disposable local cache for offline previews. Never deserialize executable objects."""
from dataclasses import fields, is_dataclass
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import version
import json
from math import isfinite
import os
import re
import stat
from pathlib import Path
import sys
import tempfile
from types import UnionType
from typing import Literal, Union, get_args, get_origin, get_type_hints

from pcb_studio.domain.pcb import PCBProject
from pcb_studio.infrastructure.cam.job_preview import JobPreview

MAX_ENTRY = 128 * 1024 * 1024
MAX_TOTAL = 512 * 1024 * 1024
CACHE_SCHEMA = 1


def configured_cache_directory():
    """Return the configured location, even when cache use is disabled."""
    override = os.environ.get("PCB_STUDIO_CACHE_DIR")
    if override:
        return Path(override)
    root = (os.environ.get("LOCALAPPDATA") if os.name == "nt"
            else os.environ.get("XDG_CACHE_HOME"))
    return (Path(root) if root else Path.home()/".cache")/"PictronicsPCBStudio"/"projects"


def cache_directory():
    return None if os.environ.get("PCB_STUDIO_DISABLE_CACHE") == "1" else configured_cache_directory()


def _owned_entries(root):
    """Only consider regular files matching the content-addressed cache name."""
    for path in root.iterdir():
        if re.fullmatch(r"[0-9a-f]{64}\.cache",path.name):
            try:
                info=path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                yield path,info


def cache_inventory():
    root=configured_cache_directory()
    try:
        entries=list(_owned_entries(root))
        return len(entries),sum(info.st_size for _,info in entries)
    except FileNotFoundError:
        return 0,0


def clear_cache():
    """Remove only recognized cache files; never recurse or delete the folder."""
    root=configured_cache_directory()
    removed=0
    errors=[]
    try:
        entries=list(_owned_entries(root))
    except FileNotFoundError:
        return removed,tuple(errors)
    except OSError as exc:
        return removed,(str(exc),)
    for path,_ in entries:
        try:
            if stat.S_ISREG(path.lstat().st_mode):
                path.unlink()
                removed+=1
        except FileNotFoundError:
            pass
        except OSError as exc:
            errors.append(f"{path.name}: {exc}")
    return removed,tuple(errors)


@lru_cache(maxsize=1)
def engine_fingerprint():
    """Invalidate on implementation or numeric engine changes, not UI state."""
    import shapely
    root = Path(__file__).resolve().parents[2]
    h = sha256()
    h.update(repr((CACHE_SCHEMA,sys.version,sys.platform,shapely.geos_version_string,
                   tuple(version(n) for n in ("gerbonara","numpy","shapely")))).encode())
    for folder in ("domain","application","infrastructure","ports","vendor"):
        for path in sorted((root/folder).rglob("*.py")):
            h.update(str(path.relative_to(root)).encode())
            h.update(sha256(path.read_bytes()).digest())
    return h.hexdigest()


def _single_face_cache_identity(settings):
    """Normalize exact integer/float equivalents only in CAM dimensions.

    Qt spin boxes return floats, while callers and archives may supply ints.
    Keep pass counts, booleans, other recipe types and fractional coordinates
    distinct; never round a dimension or mutate the caller's recipe.
    """
    dimensions=("diameter","target","overlap","cutter","stock_margin","tab_width")
    required=set(dimensions)|{"side","passes","tab_anchors"}
    if type(settings) is not dict or set(settings) not in (required,required|{"isolation_mode"}):
        return settings

    def number(value):
        if type(value) is float and value.is_integer() and abs(value)<=2**53:
            return int(value)
        return value

    identity=dict(settings)
    for field in dimensions:
        identity[field]=number(settings[field])
    anchors=settings["tab_anchors"]
    if isinstance(anchors,(tuple,list)) and all(
            isinstance(xy,(tuple,list)) and len(xy)==2 for xy in anchors):
        identity["tab_anchors"]=tuple(tuple(number(v) for v in xy) for xy in anchors)
    return identity


def cache_key(name,sources,settings):
    record = {"engine":engine_fingerprint(),"name":name,"cam":_single_face_cache_identity(settings),
              "sources":[[s["role"],s["name"],s["sha256"],s.get("repair_outline",False)] for s in sources]}
    return sha256(json.dumps(record,sort_keys=True,allow_nan=False,
                              separators=(",",":")).encode()).hexdigest()


def _json_default(obj):
    if is_dataclass(obj) and not isinstance(obj,type):
        return {f.name:getattr(obj,f.name) for f in fields(obj)}
    raise TypeError("Unsupported cache value")


def _invalid():
    raise ValueError("Invalid cache structure")


@lru_cache(maxsize=None)
def _decoder(annotation):
    """Build decoders only from our own model annotations, never file type names."""
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is tuple:
        if len(args)==2 and args[1] is Ellipsis:
            element=_decoder(args[0])
            def variable(v):
                if type(v) is not list:
                    _invalid()
                return tuple(element(x) for x in v)
            return variable
        items=tuple(_decoder(t) for t in args)
        def fixed(v):
            if type(v) is not list or len(v)!=len(items):
                _invalid()
            return tuple(fn(x) for fn,x in zip(items,v))
        return fixed
    if origin in (Union,UnionType):
        choices=tuple(_decoder(t) for t in args)
        def either(v):
            for fn in choices:
                try:
                    return fn(v)
                except (ValueError,TypeError,KeyError,OverflowError):
                    pass
            _invalid()
        return either
    if origin is Literal:
        def literal(v):
            if not any(type(v) is type(x) and v==x for x in args):
                _invalid()
            return v
        return literal
    if annotation is float:
        def number(v):
            if type(v) not in (int,float) or not isfinite(v):
                _invalid()
            return v
        return number
    if annotation in (str,int,bool,type(None)):
        def scalar(v):
            if type(v) is not annotation:
                _invalid()
            return v
        return scalar
    if is_dataclass(annotation):
        hints=get_type_hints(annotation)
        members={f.name:_decoder(hints[f.name]) for f in fields(annotation)}
        def model(v):
            if type(v) is not dict or v.keys()!=members.keys():
                _invalid()
            return annotation(**{k:fn(v[k]) for k,fn in members.items()})
        return model
    raise TypeError(f"Unsupported model annotation: {annotation}")


def _prune(root):
    entries=sorted(((info.st_mtime,info.st_size,p) for p,info in _owned_entries(root)),
                   key=lambda row:row[0])
    total=sum(size for _,size,_ in entries)
    for _,size,path in entries:
        if total<=MAX_TOTAL:
            break
        path.unlink()
        total-=size


def read_cache_bytes(key,*,limit=None):
    if not re.fullmatch(r'[0-9a-f]{64}',key):
        return None
    root=cache_directory()
    if root is None:
        return None
    path=root/(key+".cache")
    limit=MAX_ENTRY if limit is None else min(limit,MAX_ENTRY)
    try:
        if path.stat().st_size>limit:
            return None
        with path.open("rb") as stream:
            data=stream.read(limit+1)
        if len(data)>limit:
            return None
        checksum,payload=data.split(b"\n",1)
        if sha256(key.encode()+payload).hexdigest().encode()!=checksum:
            return None
        try:
            os.utime(path,None)
        except OSError:
            pass
        return payload
    except (OSError,ValueError,TypeError,KeyError,OverflowError,RecursionError):
        return None


def read_cache_payload(key,*,limit=None):
    payload=read_cache_bytes(key,limit=limit)
    try:
        return None if payload is None else json.loads(payload)
    except (ValueError,TypeError,OverflowError,RecursionError):
        return None


def read_cache(key):
    record=read_cache_payload(key)
    try:
        if not isinstance(record,dict) or set(record)!={"project","job"}:
            return None
        project=_decoder(PCBProject)(record["project"])
        job=None if record["job"] is None else _decoder(JobPreview)(record["job"])
        return project,job
    except (ValueError,TypeError,KeyError,OverflowError,RecursionError):
        return None


def write_cache(key,project,job):
    return write_cache_payload(key,{"project":project,"job":job})


def write_cache_payload(key,record,*,limit=None):
    try:
        payload=json.dumps(record,default=_json_default,
                           allow_nan=False,separators=(",",":")).encode()
    except (ValueError,TypeError,OverflowError,RecursionError):
        return False
    return write_cache_bytes(key,payload,limit=limit)


def write_cache_bytes(key,payload,*,limit=None):
    if not re.fullmatch(r"[0-9a-f]{64}",key) or not isinstance(payload,bytes):
        return False
    root=cache_directory()
    if root is None:
        return False
    temp=None
    try:
        data=sha256(key.encode()+payload).hexdigest().encode()+b"\n"+payload
        if len(data)>(MAX_ENTRY if limit is None else min(limit,MAX_ENTRY)):
            return False
        root.mkdir(parents=True,exist_ok=True)
        fd,temp=tempfile.mkstemp(prefix=".cache-",dir=root)
        with os.fdopen(fd,"wb") as stream:
            stream.write(data)
        os.replace(temp,root/(key+".cache"))
        try:
            _prune(root)
        except OSError:
            pass
        return True
    except (OSError,ValueError,TypeError,OverflowError,RecursionError):
        return False
    finally:
        if temp is not None:
            try:
                os.unlink(temp)
            except OSError:
                pass
