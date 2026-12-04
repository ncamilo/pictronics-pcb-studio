"""Experimental XY isolation contours, not executable toolpaths.

Inspired by FlatCAM Evo IsolationGen.py at c948622f6b906f9910990d7bafbfb3012be21350.
Independent implementation using Shapely; no upstream source copied.
"""
from collections import Counter, OrderedDict
from dataclasses import dataclass
from math import cos, isfinite, pi, radians, tan
from time import perf_counter

import numpy as np

from shapely import get_coordinates, get_num_coordinates, prepare
from shapely.geometry import LineString, Point, Polygon, MultiPolygon
from shapely.geometry.polygon import orient


@dataclass(frozen=True)
class IsolationPass:
    index: int
    offset_mm: float
    paths: tuple[tuple[tuple[float, float], ...], ...]
    merged_components: bool
    clipped_contours: int = 0
    omitted_contours: int = 0


def v_bit_diameter(tip_mm, angle_deg, depth_mm):
    """Ideal conical tool geometry; depth is a nonnegative magnitude."""
    if (not all(isfinite(v) for v in (tip_mm, angle_deg, depth_mm))
            or tip_mm < 0 or depth_mm < 0 or not 0 < angle_deg < 180):
        raise ValueError("Invalid V-bit geometry")
    diameter = tip_mm + 2 * depth_mm * tan(radians(angle_deg / 2))
    if not isfinite(diameter) or diameter <= 0:
        raise ValueError("Invalid effective diameter")
    return diameter


def _polygonal(shape):
    if (not isinstance(shape, (Polygon, MultiPolygon)) or shape.is_empty
            or not shape.is_valid or shape.has_z
            or not np.isfinite(get_coordinates(shape)).all()
            or not isfinite(shape.area)):
        raise ValueError("Expected valid finite XY copper or board polygon")
    return [shape] if isinstance(shape, Polygon) else list(shape.geoms)


# Offline boundary-clipping policy, not a fabrication tolerance.
MAX_EDGE_OVERLAP_MM = 0.25


def validate_copper_boundary(copper, board, *, allow_edge_overlap=False):
    """Keep source copper intact; accept only small, connected edge crossings.

    Return the actual outside area for diagnostics. Reject detached copper,
    interior cutout crossings and larger mismatches even in clipping mode.
    """
    parts = _polygonal(copper)
    boards = _polygonal(board)
    if type(allow_edge_overlap) is not bool:
        raise ValueError("Invalid edge-overlap setting")
    if board.covers(copper):
        return 0.0
    if not allow_edge_overlap:
        raise ValueError("Copper outside board material")
    exterior_material = MultiPolygon([Polygon(p.exterior) for p in boards]) if len(boards)>1 else Polygon(boards[0].exterior)
    if not exterior_material.is_valid:
        raise ValueError("Copper outside board material: unsupported exterior topology")
    # Do not treat copper in internal cutouts as exterior overhang.
    if copper.intersection(exterior_material.difference(board)).area > 0:
        raise ValueError("Copper outside board material: internal cutout")
    if any(part.intersection(board).area <= 0 for part in parts):
        raise ValueError("Copper outside board material: detached component")
    if not board.buffer(MAX_EDGE_OVERLAP_MM, quad_segs=64).covers(copper):
        raise ValueError("Copper outside board material: exceeds 0.25 mm offline edge limit")
    return copper.difference(board).area


def _line_parts(shape):
    if shape.is_empty:
        return
    if isinstance(shape, LineString):
        if shape.length > 0:
            yield shape
    elif hasattr(shape, "geoms"):
        for part in shape.geoms:
            yield from _line_parts(part)


def _directed_fragment(fragment, source):
    """Preserve original ring direction, including across its seam."""
    xy=tuple((float(x),float(y)) for x,y in fragment.coords)
    a=source.project(Point(xy[0]))
    for point in xy[1:]:
        if point != xy[0]:
            z=source.project(Point(point))
            delta=(z-a+source.length/2)%source.length-source.length/2
            return xy[::-1] if delta<0 else xy
    return xy


def _pass_offset(diameter_mm, clearance_mm, overlap, index):
    return diameter_mm / 2 + clearance_mm + index * diameter_mm * (1 - overlap)


def _center_distance(diameter_mm, clearance_mm):
    return -(diameter_mm / 2 / cos(pi / 256) + clearance_mm)


class _PlanBuffers:
    """Bounded, job-local memo of exact GEOS buffers; no rounded keys.

    Coordinate count limits retained complexity, not total native memory.
    The original source geometries are immutable and never cross jobs.
    """
    def __init__(self, copper, board, *, max_entries=8, max_coordinates=250_000):
        self.copper, self.board = copper, board
        self.max_entries = max_entries
        self.max_coordinates = max_coordinates
        self.entries = OrderedDict()
        self.retain_keys = None
        self.coordinates = 0
        self.hits = self.misses = 0

    def restrict_to_repeated(self, requests):
        if self.entries:
            raise ValueError("Buffer policy must be set before planning")
        self.retain_keys = {key for key, count in Counter(requests).items() if count > 1}

    def buffer(self, role, distance):
        if role not in ("copper", "board"):
            raise ValueError("Unknown buffer source")
        key = (role, distance)
        if key in self.entries:
            self.hits += 1
            self.entries.move_to_end(key)
            return self.entries[key][0]
        self.misses += 1
        source = self.copper if role == "copper" else self.board
        geometry = source.buffer(distance, quad_segs=64)
        if self.max_entries <= 0 or (self.retain_keys is not None and key not in self.retain_keys):
            return geometry
        count = int(get_num_coordinates(geometry))
        if count > self.max_coordinates:
            return geometry
        while self.entries and (len(self.entries) >= self.max_entries
                                or self.coordinates + count > self.max_coordinates):
            _, (_, removed) = self.entries.popitem(last=False)
            self.coordinates -= removed
        self.entries[key] = (geometry, count)
        self.coordinates += count
        return geometry


def _timed(profile, name, fn, *args, **kwargs):
    """Optional inclusive wall time and call count; never alter the result."""
    if profile is None:
        return fn(*args, **kwargs)
    start=perf_counter()
    try:
        return fn(*args, **kwargs)
    finally:
        elapsed=perf_counter()-start
        row=profile.setdefault(name,{"seconds":0.0,"calls":0})
        row["seconds"]+=elapsed
        row["calls"]+=1


def _contour_paths(envelope,clockwise):
    polygons=_polygonal(envelope)
    paths=[]
    for poly in polygons:
        ordered=orient(poly,sign=-1.0 if clockwise else 1.0)
        for ring in (ordered.exterior,*ordered.interiors):
            paths.append(tuple((float(x),float(y)) for x,y in ring.coords))
    return polygons,paths


def _swept_path(path,radius):
    return LineString(path).buffer(radius,quad_segs=64)


def generate_isolation_preview(copper, board, diameter_mm, *, passes=1,
                               overlap=0.2, clearance_mm=0.002, clockwise=True,
                               on_rejected_pass=None, clip_boundary=False, allow_edge_overlap=False,
                               _buffers=None,_profile=None):
    """Generate closed contours with conservative extra copper clearance.

    Optional clipping preserves safe open fragments and evaluates later passes.
    No implicit mirroring, motion, tool ordering or G-code.
    Reject a pass whose approximate swept disk leaves the board or touches copper.
    By default rejection raises, preserving the strict public API. A caller
    supplying on_rejected_pass(index, reason) receives the validated prefix;
    the rejected pass and all subsequent passes are omitted.
    Merged contours are explicitly flagged: they may leave unisolated gaps.
    The caller must not interpret a result as complete isolation or safe machining.
    """
    original = _timed(_profile,"validation.inputs",_polygonal,copper)
    _timed(_profile,"validation.inputs",_polygonal,board)
    if (not all(isfinite(v) for v in (diameter_mm, overlap, clearance_mm))
            or diameter_mm <= 0 or not 0 <= overlap < 1 or clearance_mm <= 0
            or type(passes) is not int or not 1 <= passes <= 100
            or type(clockwise) is not bool or type(clip_boundary) is not bool):
        raise ValueError("Invalid isolation settings")
    _timed(_profile,"validation.boundary",validate_copper_boundary,copper,board,
           allow_edge_overlap=allow_edge_overlap and clip_boundary)
    if _buffers is not None and (_buffers.copper is not copper or _buffers.board is not board):
        raise ValueError("Buffer memo belongs to different source geometry")
    radius = diameter_mm / 2
    # Buffer polygons are approximations. Inflate the swept radius so its
    # 64-segment-per-quadrant circular chords contain the ideal disk.
    swept_radius = radius / cos(pi / 256)
    # A union is disjoint from copper and covered by the board iff every
    # constituent sweep is. Prepared predicates avoid constructing a huge
    # temporary union across all boards, without reducing buffer precision.
    prepare(copper)
    prepare(board)
    center_area = None
    if clip_boundary:
        distance = _center_distance(diameter_mm, clearance_mm)
        center_area = (_timed(_profile,"validation.center_area",_buffers.buffer,"board",distance) if _buffers is not None
                       else _timed(_profile,"validation.center_area",board.buffer,distance,quad_segs=64))
        prepare(center_area)
    results = []
    for i in range(passes):
        offset = _pass_offset(diameter_mm, clearance_mm, overlap, i)
        envelope = (_timed(_profile,"validation.envelope",_buffers.buffer,"copper",offset) if _buffers is not None
                    else _timed(_profile,"validation.envelope",copper.buffer,offset,quad_segs=64))
        polygons,paths=_timed(_profile,"validation.contours",_contour_paths,envelope,clockwise)
        if clip_boundary:
            accepted=[]
            clipped=omitted=0
            failure=None
            for path in paths:
                line=_timed(_profile,"validation.line_construction",LineString,path)
                swept=_timed(_profile,"validation.swept_buffer",line.buffer,swept_radius,quad_segs=64)
                if not _timed(_profile,"validation.copper_disjoint",copper.disjoint,swept):
                    failure="Preview swept tool intersects copper"
                    continue
                if _timed(_profile,"validation.board_covers",board.covers,swept):
                    accepted.append(path)
                    continue
                fragments=list(_line_parts(_timed(_profile,"validation.clip_intersection",line.intersection,center_area)))
                if not fragments:
                    omitted+=1
                    continue
                clipped+=1
                for fragment in fragments:
                    coords=_timed(_profile,"validation.fragment_direction",_directed_fragment,fragment,line)
                    check=_timed(_profile,"validation.swept_buffer",_swept_path,coords,swept_radius)
                    if not _timed(_profile,"validation.copper_disjoint",copper.disjoint,check) or not _timed(_profile,"validation.board_covers",board.covers,check):
                        failure="Clipped fragment failed swept tool validation"
                        continue
                    accepted.append(coords)
            if failure is not None:
                if on_rejected_pass is None:
                    raise ValueError(failure)
                on_rejected_pass(i,failure)
            results.append(IsolationPass(i,offset,tuple(accepted),
                                         len(polygons)<len(original),clipped,omitted))
            continue
        reason = None
        outside = False
        for path in paths:
            swept = _timed(_profile,"validation.swept_buffer",_swept_path,path,swept_radius)
            if not _timed(_profile,"validation.copper_disjoint",copper.disjoint,swept):
                reason = "Preview swept tool intersects copper"
                break
            if not outside and not _timed(_profile,"validation.board_covers",board.covers,swept):
                outside = True
        if reason is None and outside:
            reason = "Preview swept tool leaves board material"
        if reason is not None:
            if on_rejected_pass is None:
                raise ValueError(reason)
            on_rejected_pass(i, reason)
            break
        results.append(IsolationPass(i, offset, tuple(paths), len(polygons) < len(original)))
    return tuple(results)
