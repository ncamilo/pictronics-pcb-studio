"""Review ZIP members before publishing a project. All reads are bounded."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile
import base64
import re

from pcb_studio.infrastructure.cam.project_file import MAX_FILE, MAX_PROJECT, _archive_role, verify_sources

ROLES = (
    ("unknown", "Unrecognized"), ("top", "Top Copper"), ("bottom", "Bottom Copper"),
    ("outline", "Board Outline"), ("drill", "Drill - Automatic"),
    ("drill_pth", "Drill - PTH"), ("drill_npth", "Drill - NPTH"),
    ("masktop", "Solder Mask Top (not imported)"), ("maskbottom", "Solder Mask Bottom (not imported)"),
    ("silktop", "Silkscreen Top (not imported)"), ("silkbottom", "Silkscreen Bottom (not imported)"),
    ("pastetop", "Paste Top (not imported)"), ("pastebottom", "Paste Bottom (not imported)"),
    ("auxiliary", "Other auxiliary (not imported)"), ("ignore", "Ignore"),
)
ACTIVE = {"top", "bottom", "outline", "drill", "drill_pth", "drill_npth"}
AUX_SUFFIX = {".gts":"masktop", ".gbs":"maskbottom", ".gto":"silktop",
              ".gbo":"silkbottom", ".gtp":"pastetop", ".gbp":"pastebottom"}
BINARY_SUFFIX = {".png",".jpg",".jpeg",".gif",".pdf",".step",".stp",".3d",".zip"}


@dataclass(frozen=True)
class ArchiveMember:
    name: str
    label: str
    size: int
    data: bytes | None
    role: str
    detail: str
    generator: str | None
    version: str | None = None


def _generator(data):
    # Bound metadata parsing; never infer CAD from filenames or arbitrary text.
    text=data[:65536].decode("utf-8-sig",errors="replace")
    names={"easyeda":"EasyEDA","kicad":"KiCad","altium":"Altium Designer",
           "eagle":"EAGLE","proteus":"Proteus","orcad":"OrCAD","cadence":"Cadence"}
    found={}
    def add(candidate,version):
        tokens=re.findall(r"\b(EasyEDA|KiCad|Altium|EAGLE|Proteus|OrCAD|Cadence)\b",candidate,re.I)
        keys={names[t.lower()] for t in tokens}
        if "OrCAD" in keys:
            keys.discard("Cadence")
        for key in keys:
            versions=found.setdefault(key,set())
            if version:
                versions.add(version)
    for fields in re.findall(r"TF\.GenerationSoftware,([^*\r\n%]+)",text):
        parts=[p.strip() for p in fields.split(",")]
        # X2 is vendor, application, version (version may be absent).
        candidate=" ".join(parts[:2])
        version=parts[2] if len(parts)>=3 and re.fullmatch(r"[vV]?\d+(?:\.\d+)+(?:[-+][\w.-]+)?",parts[2]) else None
        add(candidate,version.lstrip("vV") if version else None)
    for line in text.splitlines():
        match=re.match(r"\s*(?:G04|;)\s*(EasyEDA|KiCad|Altium|EAGLE|Proteus|OrCAD|Cadence)\b(?:\s+(?:v(?:ersion)?\s*)?(\d+(?:\.\d+)+))?",line,re.I)
        if match:
            add(match.group(1),match.group(2))
    if not found:
        return None,None
    if len(found)!=1:
        return "Mixed / conflicting CAD metadata",None
    name,versions=next(iter(found.items()))
    return name,next(iter(versions)) if len(versions)==1 else None


def summarize_generator(rows):
    names={r.generator for r in rows if r.generator}
    if not names:
        return "Unknown",None
    if len(names)!=1 or "Mixed / conflicting CAD metadata" in names:
        return "Mixed / conflicting CAD metadata",None
    name=next(iter(names))
    versions={r.version for r in rows if r.generator==name and r.version}
    return name,next(iter(versions)) if len(versions)==1 else None


def _classify(label,data):
    try:
        role=_archive_role(label,data)
    except ValueError as exc:
        return "unknown",str(exc)
    if role=="auxiliary":
        suffix=Path(label.lower()).suffix
        if suffix in AUX_SUFFIX:
            role=AUX_SUFFIX[suffix]
        else:
            stem=Path(label.lower()).stem
            for ending,kind in (("f_mask","masktop"),("b_mask","maskbottom"),
                ("f_silks","silktop"),("b_silks","silkbottom"),
                ("f_paste","pastetop"),("b_paste","pastebottom")):
                if stem.endswith(ending):
                    role=kind
                    break
        return role,"Recognized auxiliary; excluded from CAM"
    if role is None:
        # Unknown file types are not silently interpreted as machining layers.
        return "ignore","Not a recognized CAD input"
    detail="Detected automatically"
    if role=="drill":
        text=data.decode("utf-8-sig",errors="replace")
        headers=set(re.findall(r"TF\.FileFunction,(NonPlated|Plated)(?=,|\*)",text,re.I))
        explicit={"drill_npth" if h.lower()=="nonplated" else "drill_pth" for h in headers}
        # Also recognize explicit Excellon TYPE comments, independent of CAD.
        types=re.findall(r"(?im)^\s*;\s*TYPE\s*=\s*(PLATED|NON[_ -]?PLATED|NPTH|PTH)\s*$",text)
        explicit.update("drill_pth" if t.upper() in ("PLATED","PTH") else "drill_npth" for t in types)
        named=("drill_npth" if re.search(r"(?:^|[-_])NPTH(?:[-_.]|$)",label,re.I) else
               "drill_pth" if re.search(r"(?:^|[-_])PTH(?:[-_.]|$)",label,re.I) else None)
        if len(explicit)>1 or (explicit and named and named not in explicit):
            return "unknown","Conflicting drill plating indications"
        if explicit:
            role=next(iter(explicit))
            detail="Plating detected from FileFunction"
        elif named:
            role=named
            detail="Plating suggested by filename; checked on import"
    return role,detail


def inspect_archive(path, *, progress=None, cancelled=None):
    def check():
        if cancelled and cancelled():
            raise InterruptedError("Archive inspection cancelled")
    check()
    rows=[]
    total=0
    seen=set()
    with ZipFile(path) as archive:
        members=archive.infolist()
        if len(members)>512:
            raise ValueError("Too many archive members")
        for index,info in enumerate(members,1):
            check()
            if info.is_dir():
                continue
            name=info.filename
            label=name.replace(chr(92),"/").rsplit("/",1)[-1]
            if not label or len(label)>512 or label in (".","..") or name in seen:
                raise ValueError("Invalid or duplicate archive member name")
            seen.add(name)
            if progress:
                progress(f"Inspecting {index}/{len(members)}: {label}")
            if Path(label.lower()).suffix in BINARY_SUFFIX:
                rows.append(ArchiveMember(name,label,info.file_size,None,"ignore","Non-CAD attachment",None))
                continue
            if info.file_size>MAX_FILE or total+info.file_size>MAX_PROJECT//2:
                raise ValueError("Archive exceeds source budget")
            with archive.open(info) as stream:
                chunks=[]
                size=0
                while True:
                    check()
                    chunk=stream.read(min(256*1024,MAX_FILE+1-size))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size+=len(chunk)
                    if size>MAX_FILE or total+size>MAX_PROJECT//2:
                        raise ValueError("Archive exceeds source budget")
                data=b"".join(chunks)
            total+=len(data)
            if len(data)>MAX_FILE or total>MAX_PROJECT//2:
                raise ValueError("Archive exceeds source budget")
            role,detail=_classify(label,data)
            generator,version=_generator(data)
            rows.append(ArchiveMember(name,label,len(data),data,role,detail,generator,version))
    check()
    return tuple(rows)


def reviewed_sources(rows,assignments):
    """Convert reviewed immutable member bytes to the existing portable schema."""
    if len(rows)!=len(assignments):
        raise ValueError("Every archive file needs an assignment")
    allowed={role for role,_ in ROLES}
    sources=[]
    names=set()
    for row,role in zip(rows,assignments):
        if role not in allowed or role=="unknown":
            raise ValueError("Unresolved file: "+row.name)
        if role not in ACTIVE:
            continue
        if row.data is None:
            raise ValueError("Non-CAD attachment cannot be imported: "+row.name)
        if row.label.lower() in names:
            raise ValueError("Duplicate selected filename: "+row.label)
        names.add(row.label.lower())
        sources.append(dict(role=role,name=row.label,sha256=sha256(row.data).hexdigest(),
                            base64=base64.b64encode(row.data).decode("ascii")))
    order={"top":0,"bottom":1,"outline":2,"drill":3,"drill_pth":3,"drill_npth":3}
    sources.sort(key=lambda s:(order[s["role"]],s["name"].lower()))
    verify_sources("Reviewed archive",sources)
    return sources
