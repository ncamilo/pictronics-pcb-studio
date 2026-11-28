# RES-041 — Arc compaction research

Pinned references: FlatCAM Evo c948622f6b906f9910990d7bafbfb3012be21350
(`camlib.py:linear2gcode`, GRBL_11 linear_code, appPlugins/Common/gcode_arcs.py);
bCNC 24540c5cc4c666962327a4966f7f3c8825def7e6 (`plugins/arcfit.py`,
`lib/bpath.py:arcFit`). FlatCAM's inspected linear export emits G1; its
shared splitting routine linearizes arcs. bCNC ArcFit offers line merging
and arc fitting with adjustable tolerance. Its 0.5 mm default arc tolerance
is unsuitable as a PCB default.

Independent geometry-only experiment: bounded greedy spans of 4–256 edges,
maximum 90 degree sweep, default 0.001 mm tolerance. Verify continuous
radial error over entire source chords plus monotone angular coverage.
Preserve source order, path boundaries, open endpoints and all unfit lines.
No NC emission or source geometry changes. No claim about optimal reduction.

Run private project benchmark with --mode fixed --arc-study. Report counts
by isolation pass, elapsed time, largest certified deviation; commands
count only XY source edges and candidate arcs, not Z/rapids or file bytes.
Before export: validate rounded endpoints and I/J, mirrored direction,
controller compatibility and full swept-tool geometry against copper and
board, compare independent G2/G3 readback. Do not infer physical safety
from centerline tolerance. Current G1 export remains unchanged.

## Experimental desktop integration

The circular exporter is opt-in per export. The dialog defaults to linear
G1 every time, including after project reload; experimental interpolation
and tolerance are intentionally not persisted. The existing depth/process
settings still persist normally. Arc mode is available only with a source
PCB project. It passes the captured project and work frame to the same
streaming worker and verifier as the CLI. Only isolation is compacted.
G17 and G91.1 are written explicitly in the experimental isolation file;
controller support and physical machining remain unverified.

## Exact linear compaction

Experimental circular isolation export also merges forward collinear G1
edges on the six-decimal serialized grid (integer arithmetic). The
replacement chord has exactly the same continuous rounded locus as
the original sequence. No near-collinear approximation is used. Reversals,
duplicate/collapsed edges and path boundaries are not crossed. Runs are
limited to 256 edges. Strict disk readback recovers the covered source
span from its endpoint and checks every skipped edge. The manifest and
benchmark separately account for edges covered by arcs and merged lines.
The ordinary linear G1 export is still the unchanged reference.

## Profiling and indexed boundary distance

Benchmark NC reports now include preflight, context construction, writing,
independent readback and publication durations, plus clearance-call counts
and elapsed time per operation. These nested times are not additive to
the full writing/readback durations. Large polygon exterior/interior rings
are split into contiguous 64-edge chunks and spatially indexed. Candidate
chunks are still checked using exact GEOS line distance and the original
clearance margin. Prepared polygon intersection/coverage tests are retained
to handle interior points and holes. Small boundaries use the reference
distance operation. No change to arc tolerance, path geometry, or the
default linear exporter. Readback filters distant candidate endpoints before
rounding but retains exact serialized matching and re-certification.

## Persistent compact XY cache

Content-addressed stage templates reuse only compact XY command words and
their source-edge counts. Exact canonical coordinates, nominal copper and
board WKB, work frame, tool radius, tolerance and engine fingerprint bind
the key. Feed and depth are regenerated. Cache entries share the existing
local inventory and eviction policy; a stage is capped at 200,000 templates
and 24 MiB on disk. Every export, including cache hits, must independently
parse the actual disk file and repeat the rounded geometry and clearance
checks. Invalid hits are evicted and the export fails closed. No cached
certificate can bypass verification. --nc-arc-repeat measures cold/warm
exports and compares SHA-256 for every NC file.

## Bounded NumPy readback workspace

The independent verifier prepares float64 work coordinates per path (up to
262,144 vertices). Endpoint search, conservative bounding boxes and the
near-coincident edge filter use array operations. Exact serialized matching,
rare collapsed-edge checks, circular certificates and GEOS clearance are
unchanged. Larger paths fall back to scalar readback; preflight is chunked.
The scalar reference is available using vectorized=False on export_stream.
No float32 or approximate coordinate rounding enters NC verification.

## Vectorized long-arc proposals and single readback certificate

Long candidate spans (64–256 edges) may use NumPy radial/angle screening
with scalar fallback near decision boundaries. The chosen candidate is
scalar-certified before publication, and quantized_bound still verifies
each serialized arc. The independent reader reconstructs the candidate
center without a redundant preliminary arc_bound; its existing full
quantized_bound is mandatory. The original scalar search remains available
via vectorized=False. Scalar and vectorized proposals have separate cache
keys, so a comparison cannot accidentally reuse vector-generated templates.
The proposal accelerator is not a substitute for the scalar certificate.

## Hybrid default after the real 555 benchmark

Scalar arc proposals are the export default; vectorized preflight and
readback remain enabled. The real panel's vector proposal writer was
slower than the scalar writer (28.62 vs 24.34 s), despite the faster full
vector export. Proposal and readback switches are now independent.
The cache key depends on the proposal algorithm only, so the scalar
readback comparison reuses the same XY templates. The experimental
vector proposal comparison has a separate cache key and is available
with --nc-vector-proposal-compare.
