# Portable validation workspace

Use this directory as the entry point for repeatable, offline PCB Studio validation on
different computers. The public repository contains code, synthetic inputs and reference
procedures, not private board designs or unreviewed local output. See AGENTS.md, section 5.

## What is already versioned

- `../examples/synthetic_board/`: copper, outline and drilling fixtures. The Phase 0
  comparison generates three temporary archives (schemas 1, 2, 3) from these files.
- `../research/flatcam/fixtures/` and reference case JSON files: parser/CAM reference cases.
- `../examples/autolevel_demo/`: synthetic height map and offline NC preview.
- `../examples/tool_library/`: nominal tool data, not physical machining settings.
- `../tests/`: automated regression suite.
- `../research/`: import checks, geometry diagnostics and performance benchmarks.
- `phase0_compare.py`: the cross-revision comparison used for the successful synthetic
  validation reported on 2026-12-08. Pinned to the Phase 0 revisions below.

See [inventory.md](inventory.md) for the test matrix and missing private inputs.
The `private/` and `results/` directories are ignored by Git, except their ignore files.
Do not use git add -f on either directory. Do not commit a saved project containing
embedded private Gerber/Excellon data, private NC, controller logs, caches or credentials.

## Prepare Windows worktrees

Run from an existing repository with a working Python 3.12 virtual environment:

```powershell
git fetch origin --tags
$repo = (Get-Location).Path
$baseline = "$repo-baseline"
$candidate = "$repo-phase0"
$tools = "$repo-validation"
git worktree add --detach "$baseline" a1ea7af
git worktree add --detach "$candidate" 73a4b9e
git worktree add --detach "$tools" origin/feature/portable-validation
```

The last command is for the validation PR branch while it is under review. Once merged,
use the reviewed revision containing this directory instead. If a worktree already exists,
verify its HEAD and tracked status; do not overwrite or remove another worktree.

Use the same interpreter for both engine revisions. Install the existing project extras
from the candidate checkout (no additional dependencies are required):

```powershell
python -m pip install -e "$candidate[dev,ui,serial,benchmark]"
python -m pip check
git -C "$baseline" log -1 --oneline
git -C "$candidate" log -1 --oneline
```

Reference environment: Python 3.12.1, gerbonara 1.6.3, numpy 2.2.6, shapely 2.1.2.
The script refuses different revision SHAs or modified tracked files. It explicitly
imports from each checkout in a separate Python process and disables the production cache.

## Run the Phase 0 gate

```powershell
$script = Join-Path $tools "validation\phase0_compare.py"
$results = Join-Path $tools "validation\results"
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
python "$script" --main "$baseline" --feature "$candidate" --output "$results\phase0-synthetic-$stamp.json"
```

The synthetic archives are generated automatically; no download of PCB files is required.
All three must MATCH. An equal report requires matching dependency versions, nonempty
CAM, no export errors and identical comparison records. NC files are generated in
temporary directories solely for visualization and hashed before disposal.

## Private real-board data

Synchronize an access-controlled folder outside the public Git repository, using an
approved private storage service or a separate private repository with restricted access
and permission to store the designs. Do not publish private designs here. Suggested
names are listed in inventory.md. Copy the same exact files to every machine or point
the commands to the same synced folder. Record SHA-256 for the actual collected files;
do not infer identity from the name. Keep the private manifest and results private.

```powershell
$private = "D:\PCB-Studio-Private" # replace with your private synced folder
Get-ChildItem -LiteralPath "$private" -Recurse -File | Get-FileHash -Algorithm SHA256
$projects = @(
    "$private\projects\pwm555-individual.pcbstudio.json"
    "$private\projects\pwm555-panel.zip"
    "$private\projects\superesp32.pcbstudio.json"
)
$projects | ForEach-Object {
    if (-not (Test-Path -LiteralPath $_ -PathType Leaf)) { throw "Missing file: $_" }
}
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
python "$script" --main "$baseline" --feature "$candidate" --projects $projects --output "$results\phase0-real-$stamp.json"
```

Add the schema 3 double-sided project when collected; add separate saved Top/Bottom
recipes when both faces need independent validation. The script uses saved CAM settings,
not an invented recipe. A ZIP containing only raw Gerbers is not a saved project.

For original Gerber ZIP archives (not saved project containers), run the candidate's
reviewed-vs-legacy import checker with the same private inputs:

```powershell
Push-Location "$candidate"
$env:PCB_STUDIO_DISABLE_CACHE = "1"
try {
    python research/check_import_workspace.py "$private\gerbers\pwm555-individual-gerbers.zip" "$private\gerbers\superesp32-gerbers.zip"
} finally {
    Remove-Item Env:PCB_STUDIO_DISABLE_CACHE -ErrorAction SilentlyContinue
    Pop-Location
}
```

Review each report. Any unexpected difference or export error blocks Phase 0 acceptance.
Matching diagnostics do not prove manufacturability. Do not run any preview NC on a CNC.
Only sanitized aggregate evidence should be included in a PR or research note.
