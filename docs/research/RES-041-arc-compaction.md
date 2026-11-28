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
