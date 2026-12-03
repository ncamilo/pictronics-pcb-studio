"""Restricted experimental import adapter, not a manufacturing validator."""
import math
import warnings
from pathlib import Path

from gerbonara import ExcellonFile, GerberFile
from gerbonara.utils import MM
from shapely import affinity
from shapely.errors import GEOSException
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import linemerge

from pcb_studio.domain.pcb import (
    BoardOutline, PanelOutline, CopperLayer, CopperPolygon, Drill, DrillLayer, Slot,
)
from pcb_studio.ports.pcb_import import PCBImportError, OpenOutlinePreview
from pcb_studio.infrastructure.cam.copper_composition import compose_copper

# Fixed preview resolution, not a certified machining tolerance.
QUAD_SEGS = 64


def _known_kicad_absolute_warning(path, warning):
    """Accept only the harmless G90 placement in explicit metric KiCad files."""
    if not str(warning.message).endswith('"G90": G90 header statement found after end of header'):
        return False
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return False
    commands = [line.strip() for line in lines
                if line.strip() and not line.lstrip().startswith(";")]
    return (commands[:3] == ["M48", "FMAT,2", "METRIC"]
            and commands.count("%") == 1 and commands.count("G90") == 1
            and commands[commands.index("%")+1:commands.index("%")+3] == ["G90", "G05"]
            and not any(line.startswith("G91") for line in commands)
            and commands[-1] == "M30"
            and any(line.startswith(("; #@! TF.FileFunction,Plated,",
                                     "; #@! TF.FileFunction,NonPlated,")) for line in lines))


def _load(file_type, path):
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            layer = file_type.open(path)
        remaining = [w for w in caught if not (
            file_type is ExcellonFile and _known_kicad_absolute_warning(path, w))]
        if remaining:
            raise PCBImportError("Parser warning: " + str(remaining[0].message) +
                                 (f" ({len(remaining)} warnings total)" if len(remaining)>1 else ""))
        if not layer.objects:
            raise PCBImportError("No graphic objects")
        return layer
    except PCBImportError:
        raise
    except Exception as exc:
        raise PCBImportError(f"Cannot parse {Path(path).name}: {exc}") from exc


def _empty_kicad_npth(path):
    """Recognize only a complete, explicit, empty KiCad metric NPTH export.

    Do not treat arbitrary parser errors, truncated files or missing tools as
    empty drill layers. Nonempty exports still go through the usual parser.
    """
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return False
    lines = [line.strip() for line in lines if line.strip()]
    commands = [line for line in lines if not line.startswith(";")]
    return (
        commands == ["M48", "FMAT,2", "METRIC", "%", "G90", "G05", "M30"]
        and any(line.startswith("; #@! TF.FileFunction,NonPlated,")
                and line.endswith(",NPTH") for line in lines)
    )


def _easyeda_metric_drills(path):
    """Normalize the explicit EasyEDA 3:3 plated, absolute, round-hole and G85 slot dialect.

    Only recognize a fully validated grammar; never suppress other parser
    warnings or infer units, relative coordinates or unknown tools.
    Return a canonical parser input and independent expected hole records.
    """
    import re
    from decimal import Decimal
    try:
        lines=[line.strip() for line in Path(path).read_text(encoding="utf-8-sig").splitlines()
               if line.strip()]
    except (OSError, UnicodeError):
        return None
    if not any(re.match(r";EasyEDA v[0-9]",line) for line in lines):
        return None
    if lines.count(";FILE_FORMAT=3:3")!=1 or lines.count(";TYPE=PLATED")!=1:
        return None
    commands=[line for line in lines if not line.startswith(";")]
    if commands[:2]!=["M48","METRIC,LZ,000.000"] or commands.count("%")!=1:
        return None
    end=commands.index("%")
    if commands[end+1:end+3]!=["G05","G90"] or commands[-1]!="M30":
        return None
    tools={}
    for line in commands[2:end]:
        m=re.fullmatch(r"T([0-9]+)C([0-9]+(?:\.[0-9]+)?)",line)
        if not m:
            return None
        index,diameter=int(m[1]),Decimal(m[2])
        if index<=0 or diameter<=0 or index in tools:
            raise PCBImportError("Invalid or duplicate EasyEDA tool definition")
        tools[index]=diameter
    if not tools:
        return None
    seen=set()
    for line in lines:
        if not line.startswith(";Holesize"):
            continue
        m=re.fullmatch(r";Holesize\s+([0-9]+)\s*=\s*([0-9]+(?:\.[0-9]+)?)\s+mm",line)
        if not m:
            return None
        index=int(m[1])
        if index in seen or tools.get(index)!=Decimal(m[2]):
            raise PCBImportError("Conflicting EasyEDA Holesize and tool definition")
        seen.add(index)
    # Do not reinterpret additional semantic metadata in this narrow dialect.
    for line in lines:
        if (line.startswith(";")
                and line not in (";FILE_FORMAT=3:3",";TYPE=PLATED",
                                 ";Layer: PTH_Through",";Layer: PTH_Through_Via")
                and not line.startswith((";EasyEDA v",";Gerber Generator version ",";Holesize"))):
            if not re.fullmatch(r";[a-fA-F0-9]{32},[a-fA-F0-9]{32},[0-9]+",line):
                return None
    output=["M48","; #@! TF.FileFunction,Plated,1,2,PTH","FMAT,2","METRIC"]
    for index,diameter in tools.items():
        output.extend(("; #@! TA.AperFunction,Plated,PTH,ComponentDrill",
                       f"T{index}C{diameter:f}"))
    output.extend(("%","G90","G05"))
    expected=[]
    expected_slots=[]
    selected=None
    for line in commands[end+3:-1]:
        m=re.fullmatch(r"T([0-9]+)",line)
        if m:
            selected=int(m[1])
            if selected not in tools:
                raise PCBImportError("Undefined EasyEDA drill tool")
            output.append(f"T{selected}")
            continue
        m=re.fullmatch(r"X([+-]?[0-9]{6})Y([+-]?[0-9]{6})(?:G85X([+-]?[0-9]{6})Y([+-]?[0-9]{6}))?",line)
        if not m:
            return None
        if selected is None:
            raise PCBImportError("EasyEDA drill coordinate without tool")
        x,y=(Decimal(m[i])/1000 for i in (1,2))
        if m[3] is not None:
            x2,y2=(Decimal(m[i])/1000 for i in (3,4))
            if (x,y)!=(x2,y2):
                # Gerbonara's existing routed straight-slot support; endpoints
                # are cutter centers, not the ends of the swept aperture.
                output.extend((f"G00X{x:.3f}Y{y:.3f}","M15",
                               f"G01X{x2:.3f}Y{y2:.3f}","M16","G05"))
                expected_slots.append((float(x),float(y),float(x2),float(y2),float(tools[selected])))
                continue
        # A zero-length G85 is a circular aperture, not a zero-length Slot.
        output.append(f"X{x:.3f}Y{y:.3f}")
        expected.append((float(x),float(y),float(tools[selected])))
    if not expected and not expected_slots and not (";Layer: PTH_Through_Via" in lines
                             and len(tools)==1 and tools.get(1)==Decimal("0.001")
                             and not commands[end+3:-1]):
        return None
    output.append("M30")
    return "\n".join(output)+"\n",tuple(expected),tuple(expected_slots)


def _load_easyeda_metric_drills(path,normalized):
    import tempfile
    text,expected,expected_slots=normalized
    if not expected and not expected_slots:
        return DrillLayer(str(path))
    with tempfile.TemporaryDirectory(prefix="pcb-easyeda-") as directory:
        canonical=Path(directory)/"normalized.drl"
        canonical.write_text(text,encoding="ascii")
        layer=GerbonaraImporter().drills(canonical)
    actual=tuple((d.center[0],d.center[1],d.diameter_mm) for d in layer.drills)
    actual_slots=tuple((*slot.start,*slot.end,slot.diameter_mm) for slot in layer.slots)
    def same(rows,wants):
        return len(rows)==len(wants) and all(
            math.isclose(a,b,rel_tol=0,abs_tol=1e-9)
            for row,want in zip(rows,wants) for a,b in zip(row,want))
    if (not same(actual,expected) or not same(actual_slots,expected_slots)
            or any(d.plated is not True for d in (*layer.drills,*layer.slots))):
        raise PCBImportError("EasyEDA normalized drill geometry or plating differs")
    return DrillLayer(str(path),layer.drills,layer.slots)


def _name(obj):
    return type(obj).__name__


def _point(obj, x, y):
    return (obj.unit.convert_to(MM, getattr(obj, x)),
            obj.unit.convert_to(MM, getattr(obj, y)))


def _solid_aperture(obj, allowed):
    aperture = obj.aperture
    if _name(aperture) not in allowed or getattr(aperture, "hole_dia", None):
        raise PCBImportError(f"Unsupported aperture or aperture hole: {_name(aperture)}")
    return aperture


def _arc_centerline(p):
    """Sample a circular primitive in mm, keeping its exact endpoints."""
    start, end, center = (p.x1, p.y1), (p.x2, p.y2), (p.cx, p.cy)
    if not all(math.isfinite(v) for pt in (start, end, center) for v in pt):
        raise PCBImportError("Non-finite arc coordinates")
    radius = math.dist(start, center)
    if radius <= 0 or abs(radius - math.dist(end, center)) > 1e-5:
        raise PCBImportError("Inconsistent arc radii")
    a = math.atan2(start[1] - center[1], start[0] - center[0])
    b = math.atan2(end[1] - center[1], end[0] - center[0])
    direction = -1 if p.clockwise else 1
    sweep = math.tau if start == end else ((b - a) * direction) % math.tau
    if sweep == 0:
        raise PCBImportError("Ambiguous arc sweep")
    # Chord sagitta <= 0.001 mm, except for the separate endpoint tolerance.
    # Stable formula for 2*acos(1-tolerance/radius).
    step = min(math.pi / 32, 4 * math.asin(math.sqrt(min(1.0, 0.001 / (2 * radius)))))
    if step <= 0:
        raise PCBImportError("Arc exceeds preview precision")
    count = max(2, math.ceil(sweep / step))
    if count > 100_000:
        raise PCBImportError("Arc exceeds preview segment limit")
    points = [start]
    for i in range(1, count):
        angle = a + direction * sweep * i / count
        points.append((center[0] + radius * math.cos(angle),
                       center[1] + radius * math.sin(angle)))
    points.append(end)
    return LineString(points)


def _primitive_geometry(p):
    kind = _name(p)
    if kind == "Circle" and p.r > 0:
        return Point(p.x, p.y).buffer(p.r, quad_segs=QUAD_SEGS)
    if kind == "Line" and p.width > 0:
        return LineString([(p.x1, p.y1), (p.x2, p.y2)]).buffer(
            p.width / 2, quad_segs=QUAD_SEGS)
    if kind == "Arc" and math.isfinite(p.width) and p.width > 0:
        return _arc_centerline(p).buffer(p.width / 2, quad_segs=QUAD_SEGS)
    if kind == "Rectangle" and p.w > 0 and p.h > 0:
        shape = box(p.x-p.w/2, p.y-p.h/2, p.x+p.w/2, p.y+p.h/2)
        return affinity.rotate(shape, p.rotation, origin=(p.x, p.y), use_radians=True)
    if kind == "ArcPoly" and not any(p.arc_centers):
        from pcb_studio.infrastructure.cam.region_geometry import region_polygon
        return region_polygon(p.outline)
    raise PCBImportError(f"Unsupported graphic primitive: {kind}")


def _flash_geometry(obj, cache=None):
    """Compose an aperture locally before applying its layer polarity."""
    aperture = obj.aperture
    kind = _name(aperture)
    if kind == "ApertureMacroInstance":
        # Support KiCad rounded and rotated pad macros; keep unreviewed
        # thermal/moire and other primitive types fail-closed.
        unsupported = sorted({_name(p) for p in aperture.macro.primitives}
                              - {"Circle", "Outline", "VectorLine", "CenterLine"})
        if unsupported:
            raise PCBImportError(f"Unsupported aperture macro {aperture.macro.name}: "
                                 + ", ".join(unsupported))
    elif kind not in {"CircleAperture", "RectangleAperture", "ObroundAperture", "PolygonAperture"}:
        raise PCBImportError(f"Unsupported flash aperture: {kind}")
    # Ask the aperture for a DARK stamp, regardless of the object's polarity.
    # Clear primitive exposure is local transparency, not a layer erase.
    x, y = _point(obj, "x", "y")
    if not math.isfinite(x) or not math.isfinite(y):
        raise PCBImportError("Non-finite flash coordinates")
    # Identity cache scoped to a single parsed layer. Retain the aperture
    # reference, so an id cannot be recycled. Never key only by pad diameter.
    key = id(aperture)
    if cache is not None and key in cache:
        return affinity.translate(cache[key][1], xoff=x, yoff=y)
    primitives = list(aperture.flash(0, 0, MM, True) if cache is not None
                      else aperture.flash(x, y, MM, True))
    if not primitives:
        raise PCBImportError("Empty aperture")
    if len(primitives) > 10000:
        raise PCBImportError("Aperture exceeds preview primitive limit")
    geometry = compose_copper((_primitive_geometry(p), bool(p.polarity_dark))
                              for p in primitives)
    if geometry.is_empty:
        raise PCBImportError("Empty composed aperture")
    if cache is not None:
        if len(cache) < 4096:
            cache[key] = (aperture, geometry)
        return affinity.translate(geometry, xoff=x, yoff=y)
    return geometry


def _ring(coords):
    return tuple((float(x), float(y)) for x, y in coords)


class GerbonaraImporter:
    """Import an explicit, limited subset without mirroring or recentering."""

    def __init__(self, *, allow_panel=False, repair_outline=False):
        self.allow_panel = allow_panel
        self.repair_outline = repair_outline

    def copper(self, path, side):
        layer = _load(GerberFile, path)
        try:
            operations = []
            aperture_cache = {}
            for obj in layer.objects:
                kind = _name(obj)
                if kind == "Flash":
                    try:
                        stamp = _flash_geometry(obj, aperture_cache)
                    except PCBImportError as exc:
                        raise PCBImportError(f"{Path(path).name}, flash at {_point(obj, 'x', 'y')} mm: {exc}") from exc
                    operations.append((stamp, bool(obj.polarity_dark)))
                    continue
                elif kind in ("Line", "Arc"):
                    _solid_aperture(obj, {"CircleAperture"})
                elif kind != "Region":
                    raise PCBImportError(f"Unsupported copper object: {kind}")
                primitives = list(obj.to_primitives(unit=MM))
                if len(primitives) != 1:
                    raise PCBImportError("Multiple primitives not supported in this preview")
                p = primitives[0]
                if p.polarity_dark != obj.polarity_dark:
                    raise PCBImportError("Unexpected primitive polarity")
                operations.append((_primitive_geometry(p), bool(obj.polarity_dark)))
            shape = compose_copper(operations)
            polygons = [] if shape.is_empty else (
                [shape] if shape.geom_type == "Polygon" else list(shape.geoms))
            return CopperLayer(str(path), side, tuple(
                CopperPolygon(_ring(p.exterior.coords), tuple(_ring(h.coords) for h in p.interiors))
                for p in polygons))
        except PCBImportError:
            raise
        except (ValueError, TypeError, GEOSException) as exc:
            raise PCBImportError(str(exc)) from exc

    def drills(self, path):
        if _empty_kicad_npth(path):
            return DrillLayer(str(path))
        normalized=_easyeda_metric_drills(path)
        if normalized is not None:
            return _load_easyeda_metric_drills(path,normalized)
        layer = _load(ExcellonFile, path)
        drills, slots = [], []
        for obj in layer.objects:
            tool = _solid_aperture(obj, {"ExcellonTool"})
            dia = tool.unit.convert_to(MM, tool.diameter)
            plated = tool.plated
            kind = _name(obj)
            try:
                if kind == "Flash":
                    drills.append(Drill(_point(obj, "x", "y"), dia, plated))
                elif kind == "Line":
                    slots.append(Slot(_point(obj, "x1", "y1"), _point(obj, "x2", "y2"), dia, plated))
                else:
                    raise PCBImportError(f"Unsupported drill object: {kind}")
            except ValueError as exc:
                raise PCBImportError(str(exc)) from exc
        return DrillLayer(str(path), tuple(drills), tuple(slots))

    def outline(self, path):
        """Parse closed profiles; multiple exteriors require explicit panel mode."""
        layer = _load(GerberFile, path)
        try:
            segments = []
            for obj in layer.objects:
                kind = _name(obj)
                if kind not in ("Line", "Arc") or not obj.polarity_dark:
                    raise PCBImportError("Only dark line and arc outlines are supported")
                _solid_aperture(obj, {"CircleAperture"})
                if kind == "Arc":
                    primitives = list(obj.to_primitives(unit=MM))
                    if len(primitives) != 1 or _name(primitives[0]) != "Arc":
                        raise PCBImportError("Unsupported outline arc")
                    segments.append(_arc_centerline(primitives[0]))
                else:
                    start, end = _point(obj, "x1", "y1"), _point(obj, "x2", "y2")
                    if start == end or not all(math.isfinite(v) for pt in (start, end) for v in pt):
                        raise PCBImportError("Invalid outline segment")
                    segments.append(LineString([start, end]))

            merged = linemerge(segments)
            if merged.geom_type == "LineString":
                loops = [merged]
            elif merged.geom_type == "MultiLineString":
                loops = list(merged.geoms)
            else:
                raise PCBImportError("Unsupported merged outline")
            if not loops or any(not loop.is_ring for loop in loops):
                # Only the explicit EasyEDA straight-line dialect is eligible
                # for this bounded, operator-authorized endpoint correction.
                raw=Path(path).read_text(encoding="utf-8-sig")
                if (not loops or not raw.startswith("G04 Layer: BoardOutlineLayer*")
                        or "G04 EasyEDA v" not in raw
                        or "%MOMM*%" not in raw or "%FSLAX45Y45*%" not in raw
                        or any(_name(obj)!="Line" for obj in layer.objects)):
                    raise PCBImportError("All outline loops must be closed and simple")
                repaired,gaps=_repair_outline_endpoints(loops)
                polygons=[Polygon(loop.coords) for loop in repaired]
                profile=_classify_outlines(polygons,str(path),allow_panel=self.allow_panel)
                if not isinstance(profile,BoardOutline):
                    raise PCBImportError("Endpoint correction for panels is not supported")
                if not self.repair_outline:
                    raise OpenOutlinePreview(tuple(_ring(loop.coords) for loop in loops),gaps)
                from dataclasses import replace
                return replace(profile,repair_gaps_mm=gaps)
            polygons = [Polygon(loop.coords) for loop in loops]
            if any(not p.is_valid or p.area <= 0 for p in polygons):
                raise PCBImportError("Invalid outline loop")
            return _classify_outlines(polygons, str(path), allow_panel=self.allow_panel)
        except PCBImportError:
            raise
        except (ValueError, TypeError, GEOSException) as exc:
            raise PCBImportError(str(exc)) from exc


def _repair_outline_endpoints(loops, tolerance_mm=0.025):
    """Pair only unique nearby open ends, move both to their midpoint.

    Reject crossings, branches, ambiguous matches and invalid topology.
    Do not bridge overlapping overshoots (a bridge can double back).
    Original lines are not modified; this returns a derived profile.
    """
    chains=[list(_ring(loop.coords)) for loop in loops]
    ends=[(i,k,chain[k]) for i,chain in enumerate(chains)
          if chain[0]!=chain[-1] for k in (0,-1)]
    if not ends or len(ends)>512 or any(not loop.is_simple for loop in loops):
        raise PCBImportError("Outline closure not safely repairable")
    matches=[]
    for i,(_,_,p) in enumerate(ends):
        candidates=[j for j,(_,_,q) in enumerate(ends)
                    if i!=j and 0<math.dist(p,q)<=tolerance_mm]
        if len(candidates)!=1:
            raise PCBImportError("Outline endpoints have missing or ambiguous matches within 0.025 mm")
        matches.append(candidates[0])
    gaps=[]
    for i,j in enumerate(matches):
        if matches[j]!=i:
            raise PCBImportError("Non-reciprocal outline endpoint match")
        if j<i:
            continue
        a,k,p=ends[i]
        b,l,q=ends[j]
        midpoint=tuple((x+y)/2 for x,y in zip(p,q))
        chains[a][k]=chains[b][l]=midpoint
        gaps.append(math.dist(p,q))
    if any(any(p==q for p,q in zip(chain,chain[1:])) for chain in chains):
        raise PCBImportError("Outline correction would collapse a segment")
    merged=linemerge([LineString(chain) for chain in chains])
    repaired=[merged] if merged.geom_type=="LineString" else list(merged.geoms)
    if not repaired or any(not loop.is_ring or not Polygon(loop).is_valid
                           or Polygon(loop).area<=0 for loop in repaired):
        raise PCBImportError("Outline correction would produce invalid geometry")
    return repaired,tuple(sorted(gaps))


def _classify_outlines(polygons, source, *, allow_panel=False):
    """Classify containment, never turn a disconnected exterior into a hole.

    Strictly disjoint or strictly contained loops only; reject crossing,
    touching, duplicate and nested-hole/island cases. Preserve coordinates.
    """
    parents = []
    for i, polygon in enumerate(polygons):
        containers = []
        for j, other in enumerate(polygons):
            if i == j or polygon.disjoint(other):
                continue
            if not polygon.boundary.disjoint(other.boundary):
                raise PCBImportError("Outline loops must not touch or intersect")
            if other.contains(polygon):
                containers.append(j)
            elif not polygon.contains(other):
                raise PCBImportError("Outline loops overlap")
        if len(containers) > 1:
            raise PCBImportError("Nested cutouts or islands are unsupported")
        parents.append(containers[0] if containers else None)
    roots = [i for i, parent in enumerate(parents) if parent is None]
    if len(roots) > 1 and not allow_panel:
        raise PCBImportError("Multiple board exteriors require panel preview mode")
    boards = []
    for i in sorted(roots, key=lambda i: polygons[i].bounds):
        outer = polygons[i]
        holes = [p.exterior.coords for p, parent in zip(polygons, parents) if parent == i]
        board = Polygon(outer.exterior.coords, holes)
        if not board.is_valid or board.area <= 0:
            raise PCBImportError("Invalid board material polygon")
        boards.append(BoardOutline(source, _ring(board.exterior.coords),
                                   tuple(_ring(h.coords) for h in board.interiors)))
    if not boards:
        raise PCBImportError("No board exterior")
    return boards[0] if len(boards) == 1 else PanelOutline(source, tuple(boards))
