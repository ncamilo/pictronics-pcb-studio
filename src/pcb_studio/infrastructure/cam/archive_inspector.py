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


def _generator(data):
    # Only metadata or explicit generator comments, not filename heuristics.
    text=data.decode("utf-8-sig",errors="replace")[:65536]
    lines=[line for line in text.splitlines() if
           "TF.GenerationSoftware," in line or re.match(r"\s*(?:G04|;)\s*(?:EasyEDA|KiCad|Altium|EAGLE|Proteus|OrCAD|Cadence)\b",line,re.I)]
    found=set()
    for line in lines:
        for pattern,name in ((r"\bEasyEDA\b","EasyEDA"),(r"\bKiCad\b","KiCad"),
            (r"\bAltium\b","Altium Designer"),(r"\bEAGLE\b","EAGLE"),
            (r"\bProteus\b","Proteus"),(r"\bOrCAD\b","OrCAD"),(r"\bCadence\b","Cadence")):
            if re.search(pattern,line,re.I):
                found.add(name)
    return next(iter(found)) if len(found)==1 else "Mixed / conflicting CAD metadata" if found else None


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


def inspect_archive(path):
    rows=[]
    total=0
    seen=set()
    with ZipFile(path) as archive:
        members=archive.infolist()
        if len(members)>512:
            raise ValueError("Too many archive members")
        for info in members:
            if info.is_dir():
                continue
            name=info.filename
            label=name.replace(chr(92),"/").rsplit("/",1)[-1]
            if not label or len(label)>512 or label in (".","..") or name in seen:
                raise ValueError("Invalid or duplicate archive member name")
            seen.add(name)
            if Path(label.lower()).suffix in BINARY_SUFFIX:
                rows.append(ArchiveMember(name,label,info.file_size,None,"ignore","Non-CAD attachment",None))
                continue
            if info.file_size>MAX_FILE or total+info.file_size>MAX_PROJECT//2:
                raise ValueError("Archive exceeds source budget")
            with archive.open(info) as stream:
                data=stream.read(MAX_FILE+1)
            total+=len(data)
            if len(data)>MAX_FILE or total>MAX_PROJECT//2:
                raise ValueError("Archive exceeds source budget")
            role,detail=_classify(label,data)
            rows.append(ArchiveMember(name,label,len(data),data,role,detail,_generator(data)))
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
