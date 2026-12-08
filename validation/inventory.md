# Validation inventory

## Public synthetic corpus (available in Git)

| ID | Inputs | Procedure |
| --- | --- | --- |
| SYN-01 | examples/synthetic_board | phase0_compare.py, schema 1 |
| SYN-02 | same synthetic board + registration | phase0_compare.py, schema 2 |
| SYN-03 | same synthetic board + double CAM recipe | phase0_compare.py, schema 3 |
| REF-01 | research/flatcam/fixtures and reference case JSON | existing FlatCAM reference workflow |
| AL-01 | examples/autolevel_demo | existing autolevel regression tests |
| TOOL-01 | examples/tool_library | existing tool/depth tests |
| CAM-01 | synthetic benchmark generators in research | existing CAM/residual/ordering benchmarks |
| GRBL-01 | existing GRBL emulator and test scenarios | existing GRBL test suite; no physical machine |

Run the complete existing pytest suite as well as the targeted comparison. The original
synthetic Gerber and reference files stay in their current canonical directories.

## Private input collection (not included; proposed canonical names)

| ID | Suggested name under the private root | Required coverage |
| --- | --- | --- |
| REAL-01 | projects/pwm555-individual.pcbstudio.json | Single board, saved CAM, saved NC if available |
| REAL-02 | projects/pwm555-panel.zip | Saved-project container (historical nc t10 555.zip), 12-board panel |
| REAL-03 | projects/superesp32.pcbstudio.json | Saved CAM, verify selected face |
| REAL-04 | projects/double-sided.pcbstudio.json | Schema 3, registration and saved double CAM recipe |
| REAL-05 | projects/superesp32-top.pcbstudio.json | Saved Top recipe, separate from Bottom |
| IMP-01 | gerbers/pwm555-individual-gerbers.zip | Original raw Gerber/Excellon ZIP |
| IMP-02 | gerbers/pwm555-panel-gerbers.zip | Original raw panel Gerber/Excellon ZIP, if available |
| IMP-03 | gerbers/superesp32-gerbers.zip | Original raw SuperESP32 Gerber/Excellon ZIP |
| IMP-04 | gerbers/double-sided-gerbers.zip | Original raw double-sided Gerber/Excellon ZIP, if distinct |

Names are proposed aliases, not a claim that these files exist in Git or on every PC.
REAL-04 may reuse REAL-01 or REAL-03 only if a valid separate schema 3 archive is saved.
Do not substitute the panel for the individual PCB. Do not manufacture missing inputs.
Do not rename raw Gerber ZIPs into saved-project archives.

Record the source filename, exact archive SHA-256, schema, CAM side, original revision,
source roles, tab count, and whether saved NC/registration/double CAM settings exist in
a private manifest. Verify the manifest before every comparison. Keep previous revisions
instead of silently replacing input files. Report each missing input as pending.

## Evidence and artifacts

Keep per-machine reports (machine ID, code SHA, Python/dependencies, input hash and
timestamp), local diagnostics, exported NC and private logs outside tracked public paths.
Use timestamped filenames to prevent accidental overwrite. Summarize reviewed aggregate
results in the PR; commit only authorized synthetic fixtures or reproducible research.

All outputs are offline previews. The comparison does not release a job for physical CNC.
