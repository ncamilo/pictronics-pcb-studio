"""Portable, explicitly saved offline GRBL profile snapshots."""
import json
import os
from pathlib import Path
import tempfile
from pcb_studio.domain.machine_profile import parse_grbl_settings

MAX_PROFILE_BYTES=512*1024
FORMAT="pictronics-machine-profile"


def save_profile(path,name,settings):
    profile=parse_grbl_settings(settings,name)
    payload=json.dumps(dict(format=FORMAT,schema_version=1,name=profile.name,
                            settings=settings,hardware_verified=False),
                       ensure_ascii=False,allow_nan=False,indent=2)+"\n"
    data=payload.encode("utf-8")
    if len(data)>MAX_PROFILE_BYTES:
        raise ValueError("Profile archive too large")
    path=Path(path)
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(mode="wb",dir=path.parent,prefix=".machine-profile-",
                                         delete=False) as stream:
            tmp=Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp,path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return profile


def load_profile(path):
    with Path(path).open("rb") as stream:
        data=stream.read(MAX_PROFILE_BYTES+1)
    if len(data)>MAX_PROFILE_BYTES:
        raise ValueError("Profile archive too large")
    def unique(pairs):
        result={}
        for k,v in pairs:
            if k in result:
                raise ValueError("Duplicate profile field")
            result[k]=v
        return result
    record=json.loads(data.decode("utf-8"),object_pairs_hook=unique)
    if (not isinstance(record,dict)
            or set(record)!={"format","schema_version","name","settings","hardware_verified"}
            or record["format"]!=FORMAT or type(record["schema_version"]) is not int
            or record["schema_version"]!=1 or record["hardware_verified"] is not False):
        raise ValueError("Unsupported offline machine profile")
    profile=parse_grbl_settings(record["settings"],record["name"])
    return profile,record["settings"]
