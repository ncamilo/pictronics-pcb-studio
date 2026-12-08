# AGENTS.md — Pictronics PCB Studio

Instructions for coding agents (Codex and others). Read this file completely before any task.
Follow ADR-0002: write code, comments, commits and technical docs in English.
The maintainer may talk to you in Portuguese; answer in the language of the request.

## 1. What this project is (current state, keep updated)

Desktop PCB milling workstation in Python 3.11+ / PySide6: Gerber/Excellon import -> CAM
(isolation, drilling, cutout, tabs, double-sided, panels) -> NC export -> GRBL machine control.

Current reality (December 2026). It differs from older docs:
- Import, CAM, project files, local cache and NC preview export are implemented.
- **Real GRBL control over USB exists and moves the machine**: homing, jog, Z probe,
  G54 zero, autolevel scan and XY dry run (`infrastructure/cnc/`, `presentation/grbl_monitor_dialog.py`).
- Not implemented: streaming of a full cutting program, tool change, persistent machine log,
  global Stop/Feed Hold button, central machine state machine, i18n (no `tr()` calls yet).
- Target machine: FoxAlien Masuter Pro; firmware and limits are still unverified
  (`machine_profiles/masuter_pro.json` has null values).
- v0.1 acceptance: mill the PWM 555 V2 board end to end on the Masuter Pro, with no FlatCAM or bCNC.

If README, ROADMAP, ARCHITECTURE or SAFETY contradict the code, the code is the truth.
Report the contradiction in your summary and do not repeat the wrong claim.

## 2. Safety rules (non-negotiable)

This software commands a real CNC. A wrong byte can break a tool, a fixture or a hand.

1. Never add automatic motion: no auto-unlock (`$X`), auto-home, auto-resume, auto-retry or
   replay after an error, alarm, reset, disconnect or app restart.
2. Every physical action needs an explicit operator action in the UI. Label its button
   with the word "physical".
3. Unknown, Alarm, Door or Disconnected state, or a stale/unconfirmed position, must block
   all new motion until the operator recovers explicitly.
4. On any exception during motion, send the abort sequence (feed hold `!` or Jog Cancel
   `0x85`, then Ctrl+X `0x18`) best effort. Invalidate the work reference, close the session
   and tell the operator the stop is NOT confirmed.
5. A GRBL `ok` does not mean the motion is finished. Completion = planner and RX buffers
   empty + `Idle` state + expected position.
6. Serial ports: open only locally enumerated ports. No URL transports. Keep DTR/RTS low on open.
7. Never write GRBL settings (`$<n>=`), EEPROM or `$RST` from ordinary program flows.
8. Never extrapolate a height map. Reject stale maps, maps that do not cover the job, and
   missing or duplicate samples.
9. Exported NC files stay marked "offline / preview" until physical execution is approved
   in `docs/SAFETY.md`.
10. Every new hardware command must first work against `infrastructure/grbl_emulator.py`,
    with tests for error, alarm, timeout and disconnect paths.
11. Software stop never replaces the physical emergency stop. Do not write text that suggests it does.

If a task would break one of these rules, stop and explain why instead of implementing it.

## 3. Architecture rules

Layout under `src/pcb_studio/` (hexagonal, ports and adapters):

| Layer | May import | Must not import |
| --- | --- | --- |
| `domain/` | stdlib only | anything else (no Qt, serial, shapely, gerbonara) |
| `ports/` | `domain` | infrastructure, presentation |
| `application/` | `domain`, `ports` | infrastructure (inject it), presentation |
| `infrastructure/` | `domain`, `ports`, third-party libs | presentation |
| `presentation/` | `application`, `domain` | **new** direct imports of `infrastructure` |
| `vendor/` | unmodified third-party code only | edits (keep upstream byte-identical) |

Rules for new code:
- Machine orchestration (sequences of serial commands, state checks, abort handling)
  goes in `application/`, behind ports. Dialogs only call it and show results.
- Do not add logic to `presentation/window.py` (1,558 lines) or
  `presentation/grbl_monitor_dialog.py` (1,370 lines). Put it in a new module and keep the
  change in those files small. Split them when a task asks for it.
- Internal units are millimetres. Coordinates and frames (source, board, work, machine)
  must be explicit in names and types.
- Prefer frozen dataclasses for models. Keep Qt widgets on the GUI thread. Long work runs
  through the existing worker (`presentation/task_worker.py`, `offline_tasks.py`).
- Existing violations are legacy. Do not copy that pattern; move code out when you touch it.

## 4. Code conventions

- New and changed functions get type hints. Use normal PEP 8 spacing
  (`a = b`, `f(x, y)`), even if the surrounding legacy code is compact.
- Max line length 100 (`[tool.ruff]` in `pyproject.toml`). Run `ruff check` on changed files.
- Functions longer than ~60 lines need a reason; split them otherwise.
- Do not use bare `except:`. Use `except Exception` only on abort/cleanup paths, and
  always log or re-raise.
- Use the `logging` module for diagnostics, not `print`.
- User-facing strings: English source text. Wrap new strings with `self.tr(...)` or
  `QCoreApplication.translate(...)` (ADR-0002).
- Never localize G-code, protocol fields, JSON numbers or units.
- Do not add a dependency without asking. If approved, pin it in `pyproject.toml`
  extras and record its licence in `THIRD_PARTY_NOTICES.md`.
- Third-party code: follow section 4a.

## 4a. Reusing upstream code (FlatCAM Evo, bCNC and others)

This project is GPL-3.0-or-later. Reuse depends on each upstream file's licence, not the
project's reputation. Check the licence of the exact file and commit before you copy it.

**FlatCAM Evo (MIT) — reuse allowed and encouraged.**
Repository: https://github.com/MariusAdrian88/FlatCAM_Evo (root `LICENSE` is MIT).
- You may copy, adapt and modify FlatCAM Evo code into this project.
- Unmodified modules go in `src/pcb_studio/vendor/flatcam/`, byte-identical to upstream.
- Adapted code goes in the normal layer (usually `infrastructure/cam/`). Put this header
  at the top of the file:
  ```python
  # Portions derived from FlatCAM Evo <path/in/upstream.py> at commit <full SHA>
  # Copyright (c) 2018-2026 Marius Stanciu (FlatCAM Evo)
  # Copyright (c) 2014-2018 Juan Pablo Caram (FlatCAM)
  # Original portions licensed under the MIT License (see vendor/flatcam/LICENSE).
  # Modifications: <short list>. Modifications are GPL-3.0-or-later.
  ```
- Add each reused file (path, commit, blob or SHA-256, modifications) to
  `vendor/flatcam/PROVENANCE.md` and `THIRD_PARTY_NOTICES.md` in the same PR.
- Check the file's own header first. A few FlatCAM Evo files bundle third-party code with
  other licences or copyright holders (for example theme files under `libs/`).
  Treat those as separate components.
- Adapt the code to our architecture: no Qt in `domain/`, no FlatCAM app object or global
  state, explicit units and frames, and tests that compare against the original behavior
  (see `research/flatcam/` reference tests).

**bCNC (GPL-2.0-only) — reference only, do not copy.**
Repository: https://github.com/vlachoudis/bCNC (`LICENSE.md` is GPL v2, `setup.py`
declares `GPL-2.0-only`). GPL-2.0-only code cannot be combined into a GPL-3.0-or-later program.
- Allowed: read bCNC to understand behavior. Cite file and function names in RES notes.
  Run bCNC as a separate program (for example to open our exported NC files).
- Allowed: implement the same ideas independently. Ideas, algorithms, protocols and
  behavior are not protected; the specific code is. Work from the GRBL docs
  (https://github.com/gnea/grbl/tree/master/doc/markdown) and your own written description of
  the behavior.
- Not allowed: copying, translating line by line, or keeping bCNC's structure, names and
  comments. Do not paste bCNC code into prompts, files, tests or docs of this repository.
- Workflow for a bCNC-inspired feature: (1) write a short behavior spec in a RES note
  without code, (2) write tests from the spec and the GRBL documentation, (3) implement
  without the bCNC source open.
- Exceptions need written permission from the copyright holders or a confirmed
  "GPL-2.0-or-later" licence on the specific file (record it in PROVENANCE).

**Any other project:** MIT, BSD, Apache-2.0, LGPL, GPL-2.0-or-later and GPL-3.0 code can
usually be reused with attribution. GPL-2.0-only, proprietary, unknown or "no licence" code
cannot. When unsure, stop and ask the maintainer.

## 5. Tests

Setup:

```bash
python -m pip install -e ".[dev,ui]"        # ui extra includes gerbonara, numpy, shapely
python -m pip install -e ".[dev,ui,serial]" # if you touch infrastructure/cnc
```

Run:

```bash
python -m pytest                    # everything installed; optional-dep tests skip if missing
QT_QPA_PLATFORM=offscreen python -m pytest tests/test_desktop_*.py   # desktop tests headless
python -X faulthandler -m pytest tests/test_grbl_control_center.py
```

Rules:
- Every behavior change needs a test. Hardware behavior is tested with the GRBL emulator,
  including the failure paths in section 2.
- CI workflows in `.github/workflows/` list test files by hand. When you add a test file
  that needs PySide6, shapely or gerbonara, add it to the correct workflow list
  (`desktop-preview.yml` or `parser-research.yml`), or it will never run in CI.
- Never skip, xfail or weaken an existing test to make CI pass. Explain the failure instead.
- Do not commit real customer/user board files. Use synthetic fixtures (`examples/`,
  `research/flatcam/fixtures/`).
- Qt tests must dispose windows and join workers before teardown (see existing fixtures).

## 6. Git and pull requests

- One task per branch and per PR. Branch from `main`: `feature/<topic>`, `fix/<topic>`, `docs/<topic>`.
- Keep PRs small (aim for < 400 changed lines excluding tests and fixtures).
- Do not create long-lived branches. Mark validated baselines with tags, not branches.
- Commit messages: imperative English, describe the behavior change. Do not make
  commits that only record status; put status in the PR description.
- PR description must contain: what changed, how it was tested, safety impact
  (none / offline only / physical motion), and docs updated.

## 7. Documentation rules

- Current project state lives in `docs/STATUS.md` and `CHANGELOG.md` (create them if
  missing). Update them in the same PR when behavior changes.
- `docs/research/RES-*.md` are research notes. Do not use them as a status diary.
  Add a new RES note only for real research (upstream study, experiment, benchmark).
- If your change makes README, ROADMAP, ARCHITECTURE, SAFETY or REQUIREMENTS wrong, fix
  them in the same PR.
- Requirements format (`docs/REQUIREMENTS.md`): ID, priority, acceptance criteria and the
  verifying tests or bench procedure.

## 8. When you finish a task

Report briefly:
1. What changed (files and behavior).
2. Tests run and results; tests that could not run and why.
3. Safety impact.
4. Docs updated, and any doc/code contradiction you noticed.
5. Open questions for the maintainer. Ask rather than guess when a decision affects
   machine motion, file formats or dependencies.
