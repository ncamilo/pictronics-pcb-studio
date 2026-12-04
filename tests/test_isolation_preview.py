"""Analytic tests for experimental planar isolation geometry."""
import math
import pytest

pytest.importorskip("shapely")
from shapely.geometry import box, Polygon, LineString, LinearRing
from pcb_studio.infrastructure.cam.isolation_preview import (
    generate_isolation_preview, v_bit_diameter,
)


@pytest.mark.parametrize("tip,angle,depth,expected", [
    (0.1, 30, 0.1, 0.1 + 0.2 * math.tan(math.pi / 12)),
    (0.1, 90, 0.2, 0.5),
    (0.2, 60, 0, 0.2),
])
def test_v_bit_geometry(tip, angle, depth, expected):
    assert v_bit_diameter(tip, angle, depth) == pytest.approx(expected)


@pytest.mark.parametrize("tip,angle,depth", [
    (-0.1, 30, 0.1), (0.1, 180, 0.1), (0.1, 0, 0.1),
    (0.1, 30, -0.1), (float("nan"), 30, 0.1), (0, 30, 0),
])
def test_invalid_v_bit(tip, angle, depth):
    with pytest.raises(ValueError):
        v_bit_diameter(tip, angle, depth)


def test_three_passes_and_copper_clearance():
    copper = box(5, 5, 15, 10)
    board = box(0, 0, 20, 20)
    result = generate_isolation_preview(copper, board, 0.4, passes=3, overlap=0.25)
    assert [p.offset_mm for p in result] == pytest.approx([0.202, 0.502, 0.802])
    for p in result:
        assert len(p.paths) == 1
        path = LineString(p.paths[0])
        assert path.is_ring
        assert path.distance(copper) >= 0.2
        assert path.bounds == pytest.approx((5-p.offset_mm, 5-p.offset_mm,
                                             15+p.offset_mm, 10+p.offset_mm))
        assert not p.merged_components


def test_direction_and_internal_ring():
    copper = Polygon(box(3, 3, 17, 17).exterior.coords,
                     [box(7, 7, 13, 13).exterior.coords])
    board = box(0, 0, 20, 20)
    for clockwise in (True, False):
        [p] = generate_isolation_preview(copper, board, 0.4, clockwise=clockwise)
        assert len(p.paths) == 2
        assert LinearRing(p.paths[0]).is_ccw == (not clockwise)
        assert LinearRing(p.paths[1]).is_ccw == clockwise


def test_narrow_gap_flagged():
    copper = box(3, 3, 7, 7).union(box(7.2, 3, 11, 7))
    [p] = generate_isolation_preview(copper, box(0, 0, 20, 20), 0.4)
    assert p.merged_components
    assert len(p.paths) == 1


def test_board_edge_rejected():
    with pytest.raises(ValueError, match="leaves board"):
        generate_isolation_preview(box(0.1, 3, 4, 7), box(0, 0, 20, 20), 0.4)


def test_cutout_rejected():
    board = box(0, 0, 20, 20).difference(box(5, 5, 10, 10))
    with pytest.raises(ValueError, match="leaves board"):
        generate_isolation_preview(box(2, 5, 4.9, 10), board, 0.4)


@pytest.mark.parametrize("settings", [
    {"diameter_mm": 0}, {"diameter_mm": float("inf")},
    {"diameter_mm": 0.4, "overlap": 1},
    {"diameter_mm": 0.4, "passes": 0},
])
def test_invalid_settings(settings):
    with pytest.raises(ValueError):
        generate_isolation_preview(box(5, 5, 10, 10), box(0, 0, 20, 20), **settings)


def test_synthetic_board_integration():
    from pathlib import Path
    pytest.importorskip("gerbonara")
    from pcb_studio.infrastructure.cam.gerbonara_adapter import GerbonaraImporter
    from pcb_studio.infrastructure.cam.geometry_comparison import (
        geometry_from_copper, geometry_from_outline,
    )
    folder = Path(__file__).resolve().parents[1] / "examples" / "synthetic_board"
    importer = GerbonaraImporter()
    copper = geometry_from_copper(importer.copper(folder / "bottom.gbr", "bottom"))
    board = geometry_from_outline(importer.outline(folder / "outline.gbr"))
    [p] = generate_isolation_preview(copper, board, 0.4)
    assert len(p.paths) == 1
    assert LineString(p.paths[0]).is_ring
    print(f"synthetic isolation: {len(p.paths[0])} vertices, "
          f"{LineString(p.paths[0]).length:.6f} mm centerline")


def test_panel_sweeps_match_union_reference():
    from math import cos,pi
    from shapely.ops import unary_union
    board=unary_union([box(30*x,65*y,30*x+27,65*y+60)
                       for x in range(6) for y in range(2)])
    copper=unary_union([box(30*x+2+5*i,65*y+3+8*j,30*x+4+5*i,65*y+4+8*j)
                        for x in range(6) for y in range(2)
                        for i in range(4) for j in range(4)])
    [preview]=generate_isolation_preview(copper,board,0.15)
    assert len(preview.paths)==192
    radius=0.075/cos(pi/256)
    reference=unary_union([LineString(path).buffer(radius,quad_segs=64)
                           for path in preview.paths])
    assert reference.disjoint(copper) and board.covers(reference)


def test_panel_rejected_later_pass_keeps_all_prior_contours():
    from shapely.ops import unary_union
    board=unary_union([box(30*x,65*y,30*x+27,65*y+60)
                       for x in range(6) for y in range(2)])
    copper=unary_union([box(30*x+0.2,65*y+3,30*x+4,65*y+7)
                        for x in range(6) for y in range(2)])
    rejected=[]
    previews=generate_isolation_preview(copper,board,0.15,passes=5,overlap=0.1,
                                      on_rejected_pass=lambda i,why: rejected.append((i,why)))
    assert len(previews)==1 and len(previews[0].paths)==12
    assert rejected==[(1,"Preview swept tool leaves board material")]
    assert previews==generate_isolation_preview(copper,board,0.15)


def test_clipping_keeps_partial_fourth_and_fifth_pass():
    copper=box(0.50,3,4,7)
    board=box(0,0,20,20)
    result=generate_isolation_preview(copper,board,0.15,passes=5,overlap=0.1,
                                      clip_boundary=True)
    assert len(result)==5
    assert all(len(p.paths)==1 and LineString(p.paths[0]).is_ring for p in result[:3])
    for p in result[3:]:
        assert p.clipped_contours==1 and p.paths
        assert all(not LineString(path).is_ring for path in p.paths)
    for p in result:
        for path in p.paths:
            sweep=LineString(path).buffer(0.075/math.cos(math.pi/256),quad_segs=64)
            assert board.covers(sweep) and copper.disjoint(sweep)


def test_clipping_preserves_hole_and_panel_boundaries():
    from shapely.ops import unary_union
    board=unary_union([box(0,0,10,10).difference(box(5,2,7,8)),box(12,0,22,10)])
    copper=unary_union([box(3,3,4.8,7),box(13,3,15,7)])
    result=generate_isolation_preview(copper,board,0.15,passes=5,overlap=0.1,
                                      clip_boundary=True)
    assert len(result)==5 and result[-1].clipped_contours
    assert any(LineString(path).is_ring for path in result[-1].paths)
    assert any(not LineString(path).is_ring for path in result[-1].paths)
    for p in result:
        for path in p.paths:
            assert board.covers(LineString(path).buffer(0.075/math.cos(math.pi/256),quad_segs=64))


def test_vectorized_coordinate_validation_preserves_polygon_acceptance():
    from shapely.geometry import MultiPolygon,Point
    from shapely import get_coordinates
    from pcb_studio.infrastructure.cam.isolation_preview import _polygonal
    from pcb_studio.infrastructure.cam.geometry_comparison import _check
    shapes=[box(0,0,20,20),MultiPolygon([box(0,0,1,1),box(2,2,3,3)]),
            Polygon(box(0,0,20,20).exterior.coords,[box(2,2,4,4).exterior.coords]),
            Polygon(),Point(1,2),LineString([(0,0),(1,1)]),
            Polygon([(0,0),(2,2),(0,2),(2,0),(0,0)]),
            Polygon([(0,0,1),(1,0,1),(0,1,1),(0,0,1)])]
    for shape in shapes:
        expected=(isinstance(shape,(Polygon,MultiPolygon)) and not shape.is_empty
                  and shape.is_valid and not shape.has_z
                  and all(math.isfinite(v) for xy in get_coordinates(shape) for v in xy)
                  and math.isfinite(shape.area))
        if expected:
            assert _polygonal(shape)
            _check(shape)
        else:
            with pytest.raises(ValueError):
                _polygonal(shape)
            with pytest.raises(ValueError):
                _check(shape)
