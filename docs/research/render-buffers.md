# Render research: NumPy path buffers and CPU LOD

The original QPainter benchmark on the 12-board synthetic fixture measured
3.564 s (Windows) and 2.752 s (Ubuntu) median full-panel offscreen capture
for 1,000,080 CAM vertices. The new renderer-only PathBuffer stores
float64 XY with int64 path offsets and immutable arrays. Dense isolation
stages (8192 to 2 million vertices) receive four visual simplification
levels using GEOS Douglas-Peucker. Singleton markers, path boundaries,
open endpoints and closed rings are preserved; degenerate simplifications
fall back to the original. Select the largest tolerance whose projected
error is at most 0.25 device pixels. Full-resolution QPainter remains
available and is used at close zoom or outside the buffer size limit.
No canonical geometry, work-frame measurement or NC export uses LOD.
Copper fills, drills, cutout and retention markers retain the old renderer.
The benchmark --compare runs both modes on the same synthetic fixture
and reports array bytes (not total process RSS). This is an initial CPU
optimization and buffer foundation, not a GPU implementation.

## Viewport culling
Dense isolation buffers now cache a bounding box and QPainterPath for each
independent path at each retained LOD and at full resolution. Inclusive
bounding-box overlap with an inverse-transformed viewport plus eight
logical pixels of padding selects candidates. Crossing paths and markers
are retained; the selected paths are drawn in original order, without
splitting or joining geometry. A fully visible stage uses the original
cached compound path. The benchmark includes LOD-only and LOD+culling
and a 64x view; reported visible vertex counts refer to the selected LOD.
The additional Qt path cache consumes memory not included in array bytes.
