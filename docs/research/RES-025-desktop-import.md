# RES-025 — Desktop file import and layer view

Prior desktop commit 8341f2b passed all workflows. Explicit roles for top/bottom Gerber, outline and multiple Excellon files. No automatic inference, mirroring or CAM settings. Import uses existing atomic service; failed import retains previous view. Native XY board view renders copper polygons with holes, outline and nominal drill/slot geometry; layer visibility via checkboxes. Layer overlap is a visual overlay, not electrical connectivity. Optional outline/drills; one or two copper sides for viewing only. Existing synthetic CAM demo remains separate. No arbitrary-project CAM generation, machine or main changes. Current rendering fits all input geometry, no zoom/pan yet. Tests use existing synthetic files, not the unavailable PWM 555 V2 export. Desktop CI capture and tests submitted; results pending.

## Cross-project compatibility and diagnostics
The restricted adapter rejected regular polygon flashes and the known
KiCad post-header G90 warning for nonempty NPTH files. Accept polygon
flashes through the existing polarity-aware aperture composition and
extend only the already explicit KiCad metric absolute-mode exception to
NPTH. Do not suppress unrelated warnings, repair invalid outlines or omit
unsupported objects. Project import still fails atomically, now reporting
the original source role/name even when source bytes were staged in a
temporary file. research/diagnose_gerbers.py checks all explicitly assigned
files independently and reports failures and counts without CAM or cache.
Example: python research/diagnose_gerbers.py --bottom bottom.gbr --outline outline.gbr --drill drills.drl
Actual failing user exports are not available yet; these are targeted
compatibility improvements and analytic regression fixtures, not proof of
compatibility with arbitrary CAD exports.

## Straight Gerber regions with cut-ins
KiCad copper pours can encode holes using exactly retraced zero-width
connections. A direct OGC Polygon rejects these rings. The adapter now
removes only exact opposite directed edges and reconstructs simple rings,
requiring one exterior, strictly interior opposite-winding nonoverlapping
holes and agreement with the original signed-area magnitude. Arbitrary
crossings, repeated directed edges, ambiguous topology and area mismatch
remain errors. No snapping, buffering or generic make_valid repair.
Regression uses synthetic geometry only; no user design is committed.
