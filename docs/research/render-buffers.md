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

## Experimental VisPy/OpenGL isolation snapshot
The optional gpu extra pins VisPy 0.15.2. The desktop button launches a
separate child process, using a temporary local NPZ containing only the
visible isolation paths in the current work frame. The snapshot does not
follow later edits and is not a replacement for the board view. Float64
coordinates are centered before conversion to float32; path connectivity
uses uint32 pairs with no cross-path connections. Conversion errors above
0.0001 mm are refused. The GPU preview is full-resolution centerlines
only, with independent zoom and pan; no copper fills, measurements, drill
markers, toolpath execution or manufacturing authorization. Missing package,
unsupported Qt platform and child failure leave the raster view available.
The separate Ubuntu workflow exercises a real GL context via Xvfb/Mesa
software rendering. It does not establish hardware GPU performance.
The raster 64x benchmark now centers on an actual trajectory.

## Qt/OpenGL initialization diagnostics
The first Mesa job passed the four numeric buffer tests but aborted before
rendering because Qt could not initialize its xcb platform plugin (exit 134).
The workflow now pins Ubuntu 24.04, installs additional XCB dependencies,
checks the installed PySide6 plugin with ldd, and separately verifies the
native Qt OpenGL context before running VisPy. The smoke test records the
first capture, repeated capture median/max, and green isolation pixel count.
These timings include software GL and framebuffer readback; they do not
measure a hardware GPU's presentation frame rate. CPU fallback is unchanged.

## Layered VisPy snapshot
The validated isolation-only viewer remains a research reference. The
desktop launcher now sends visible board/copper polygons (including holes)
as constrained triangle meshes, drill/capsule geometry, CAM centerlines,
drill markers and retention tab lines to a separate VisPy process.
The original layer order, visibility and work frame are captured once.
A shared origin keeps all batches aligned. The total vertex and snapshot
budgets include mesh vertices. Copper is opaque and circles/capsules are
tessellated for display (64 segments per quadrant); tabs lack text labels.
No live synchronization, grid, measurement, tool execution or GPU LOD
is implemented in this viewer. QPainter remains the full working view.

## OpenGL isolation LOD and culling
The child process reconstructs independent isolation polylines from the
validated indexed snapshot. It builds bounded display-only simplification
levels from the float32 snapshot, with a shared 262144-extra-vertex budget.
The camera's aspect-correct visible area and physical pixel scale select
the LOD; the 0.25-pixel simplification budget includes the original snapshot's
coordinate quantization bound. Full resolution is used when no LOD fits.
Eight logical pixels of padding retain border lines. Index subsets cull
whole paths without altering the vertex buffer; unchanged selections
do not update the visual. Other layers are not simplified or culled.
The --full-resolution switch and fit/8x/64x captures compare both modes.
Extreme zoom still has the float32 snapshot's original precision limit.

## Embedded OpenGL research view
An explicitly opt-in button switches the main QStackedWidget between the
canonical QPainter board and a VisPy native child widget. The embedded view
uses the same layered snapshot and isolation LOD as the separate experiment.
Layer visibility and work-frame changes rebuild the GPU scene; the fit
button resets the GPU camera. New projects, CAM operations, tasks and
precision inspection return to CPU. Grid is disabled in embedded mode,
and measurement/origin selection switch back to QPainter. The default
remains CPU and the separate process experiment is retained. Import and
Python/Qt context failures restore the CPU view, but a native driver crash
inside the embedded process cannot be caught. The native Xvfb/Mesa
integration test exercises switching, fit, visibility, work frame, and
inspection fallback. No hardware GPU or manufacturing validation is implied.

## Native OpenGL inspection
The embedded view now shares BoardWidget's canonical origin snap and
measurement state. A float64 inverse camera mapping returns work/source
coordinates without reading rounded GPU vertex buffers. The same ten
logical pixel snap radius, Shift free selection and right-click cancel
are supported. Grid and work axes are view-dependent GL line visuals;
measurement and snap markers are overlays. The existing status labels
report coordinates and distance. Origin changes refit/rebuild the scene
outside the native input event. Grid text labels and exact visual parity
with QPainter remain pending. Native driver crash isolation is unchanged.

## Session graphics policy
CPU/QPainter remains the safe startup default. The selector offers CPU,
experimental Auto, and experimental OpenGL. Auto prefers CPU below 100000
isolation vertices; otherwise a QProcess runs a 100000-vertex native GL
probe with a 15-second timeout. OpenGL 3.3+, successful pixel capture and
valid timing are required. Auto also rejects known software renderers
and probe captures above 50 ms. Manual GPU allows software GL after the
same compatibility check. These are conservative heuristics, not a
measured comparison of the current project on both engines. Probe
results are cached only for the session. The requested mode and active
engine are separate; context/scene exceptions keep QPainter available.
The probe isolates initial native crashes, not crashes after embedding.
No GPU activation is persisted across application restarts.

## Reproducible CPU/OpenGL comparison
Install optional memory instrumentation with pip install -e ".[gpu,benchmark]".
Use python research/benchmark_graphics.py "panel.zip" --mode fixed --frames 5
--output benchmark-555-graphics.json (one command line), or omit the project
for the synthetic fixture. Both engines run in separate subprocesses,
with a disposable shared geometry cache and identical geometry fingerprints.
The embedded OpenGL run retains CPU fallback buffers, as Studio does.
Both navigate the same source center and logical pixels/mm at 1x, 8x and
64x, using small pan increments; raster margins and overlays differ.
The report includes preparation phases, median camera-update-plus-capture
and capture-only times, sampled process RSS, physical RAM, Qt platform,
GL vendor/version/renderer, and vertex/segment metrics. RSS sampling is
20 ms, not exact peak or GPU VRAM. These are captures, not presented FPS.
A failed or timed-out GPU subprocess leaves the CPU measurements intact.
No source files, coordinates, or paths are exported in the report; only
counts, hashes and diagnostics codes. The report remains local.

## Real-panel diagnostics
The 555 results showed about 1.54–1.62 s fit captures despite isolation LOD,
and GPU children exited 1 without a reported cause. The CPU benchmark now
records median paint phase times: setup, grid, outline, per-copper-layer
mapping and fill, source drills, per-CAM-stage selection/mapping/drawing,
tabs, inspection, labels and painter end. These are instrumented wall-clock
intervals, not a GPU timing query; the median sum may differ from total.
The diagnostic child emits flushed phase records including mesh input and
output counts, cumulative vertex budget, float32 conversion and context
creation. The parent preserves up to 64 KiB of combined output on failure
or timeout, including Python traceback and last recorded phase (if any).
Review logs for local paths and geometry diagnostics before sharing. CPU
model is recorded separately. No new LOD, culling, geometry repair, or
vertex-budget change is made by this diagnostic revision.

## Indexed meshes and raster stroke research
The real 555 profiler showed the two-million-vertex limit was exceeded before
OpenGL context creation (2042334 vertices), and QPainter isolation drawing
consumed 1.404 s of 1.500 s paint time. Meshes now deduplicate exact float64
triangle vertices within each polygon, retaining triangle order and indices.
The two-million vertex limit remains, with a separate six-million mesh-index
limit and 64 MiB packed array budget. VisPy may internally expand indexed
meshes; these limits describe our scene buffers, not VRAM. No source geometry
is changed. --raster-compare tests path, path_noaa, thin_aa, thin_noaa,
polyline, polyline_thin and lines_thin at matching camera positions. Thin
modes use a one-device-pixel cosmetic pen. Reports include full capture and
isolation draw times plus first-frame pixel difference versus reference.
Alternative strokes may differ in AA, width and joins; no automatic switch
or change of default is made before real-project measurements.

## Studio CPU profiles and GPU preparation timings
Real Windows HD Graphics 5500 results: fit 22.08 ms on GPU, 1523.21 ms
reference CPU, 107.16 ms thin_noaa. Studio now defaults to CPU Performance
(thin_noaa); CPU Quality uses polyline with AA and CPU Original retains
path with AA. The stroke selector affects only CPU isolation display,
including CPU fallback, and is session-only. Low-level BoardWidget defaults
and historical benchmark baseline remain path. Use --cpu-raster thin_noaa
for the current Studio baseline; --raster-compare still requires path.
GPU preparation timing includes geometry batches, separate mesh validation,
constrained triangulation and indexing, circle tessellation, VisPy import,
scene creation, each visual, LOD build, context/widget creation, first
capture and inspection. Inter-phase timings are wall-clock intervals,
not asynchronous GPU execution times. First capture includes deferred GL
work; there is no isolated GPU transfer measurement. Persistent GPU cache
and asynchronous preparation remain future work.

## Persistent scene and isolation LOD cache
Embedded GPU uses content-addressed NPZ arrays (no pickle, no Qt/GL objects).
Scene keys cover canonical outline/copper/drill/CAM paths, work frame,
visibility and algorithm/library fingerprints. Reduced LOD keys cover
exact scene positions/connectivity and remaining LOD budget. The full LOD
is reconstructed without simplification on hit. The shared cache keeps
its checksum, atomic replace, 512 MiB LRU and disable/clear controls;
scene entries are bounded to 64 MiB and reduced LOD to 8 MiB plus envelope.
Structural validation, index limits and endpoint checks reject bad data.
--gpu-cache-compare reopens the native scene in the same process using a
disposable warmed cache; timings include warm imports/driver state and
are not a cold-start speedup measurement. Scene creation, GL upload and
CPU buffer creation still occur. No asynchronous preparation yet.

## Threaded embedded graphics preparation
The GUI captures project/CAM references, immutable work frame and frozen
visibility. A TaskWorker computes/reads scene arrays and isolation LODs
without importing VisPy or creating Qt widgets in the worker. The existing
status bar shows indeterminate progress, stage names and elapsed time.
Other offline tasks and close are blocked while the worker runs; CPU
navigation and engine selection remain usable. Frame/visibility/mode
changes invalidate the pending scene; after worker completion stale results
are discarded and the latest eligible request is prepared. No forced
thread termination. Only the GUI thread attaches the native canvas and
performs the initial GL capture, which may still cause a brief stall.
The synchronous benchmark uses the same prepare_graphics function; native
context creation time remains separately instrumented.

## Lower preparation memory
Full isolation LOD now references the already validated scene float32
positions and uint32 connectivity instead of duplicating them. Bounds
and offsets remain separate, and float64 conversion for simplification
only runs when reduced levels actually need building. For the real 555
isolation (1,126,983 positions, 1,126,131 segments), the avoided persistent
arrays total 18,024,912 bytes (~17.19 MiB). Scene centering computes extrema
first and converts one layer in 65,536-vertex chunks, releasing source
arrays progressively. It preserves the previous operation order and
float32 error limit. Benchmark gpu_array_memory reports explicit scene,
LOD, shared and unique array bytes, not whole-process RSS or VRAM.
CPU fallback QPainter paths remain intact. A new real hardware measurement
is required to establish overall peak RSS savings.
