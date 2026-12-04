# Import workspace — scoped interruption of CAM performance work

## Resume checkpoint
- Performance branch: feature/cam-performance, PR #4, f01be91b8d5f687ae90247f2a41b22c57a1a9d8c.
- Verified on 2026-12-04: all five PR workflows passed at that revision.
- Next performance task: research path ordering / non-cutting travel, with geometry and safety checks unchanged. Real-board benchmarks, GUI parallel-mode integration, GPU integration and physical validation remain open.
- Import branch: feature/import-workspace, based on feature/arc-preview at 14d58825e59a076a46621ccff9411880971f5493. Do not merge performance work merely to develop the UI.

## Acceptance gates (implementation is not approval)
| ID | Gate | State |
|---|---|---|
| IW-01 | ZIP-first UI, expandable individual file mode, browse/drop | Implemented; CI/manual validation pending |
| IW-02 | Bounded inventory, list all files, default assignments, editable combos, reset | Implemented; CI/manual validation pending |
| IW-03 | Unknown/conflicting layers visible, duplicate role and invalid selection blocked, original reviewed bytes imported | Implemented; CI/manual validation pending |
| IW-04 | PTH/NPTH source roles persist, conflicting parser plating rejected, cache identity distinct | Implemented; CI/manual validation pending |
| IW-05 | CAD metadata recognition and unknown/mixed fallback | Official KiCad homepage-link logo, optional local vendor assets, text fallback; visual approval and CI pending |
| IW-06 | Responsive archive inspection on worker, usable compact/expanded layouts on 1120x650 and 1366x720, cancellation and error recovery | Worker, cancellation and scrollable layout implemented; CI and real display validation pending |
| IW-07 | Automated regressions for direct ZIP, manual inputs, project reopen, CAM, all CI workflows | All five PR workflows passed at 6b9ee1b, including Windows and Linux desktop. Logo revision needs regression checks. |
| IW-08 | User validation on SuperESP32, Esteira simplificada, PWM555 and PWM555 panel; no manufacturing execution | User confirmed new interface works well on Windows; individual board/CAM checks and visual approval pending |

Auxiliary roles are displayed and excluded from current CAM, not rendered or stored as machining layers. CAD badge artwork replaced by an official KiCad homepage-link logo and optional user-provided local images; other marks not redistributed. No runtime network dependency. Existing automatic ZIP API remains available. Explicit drill roles in new archives are intentionally rejected by old readers that do not know those roles; original archives remain readable. Review classification cannot override contradictory parsed drill plating. ZIP inventory now runs in a dedicated worker with cooperative interruption between members and read chunks. Closing the dialog defers rejection until worker termination; the main window releases the dialog after each modal session. Linux teardown passed at 6b9ee1b. Trademark attribution and local asset instructions are in resources/cad_logos/NOTICE.md.

Resume performance only after the entry gates are accepted, PR reviewed/merged into feature/arc-preview and the performance branch reconciled without losing its tested changes. Never change the preserved baseline or main merely to complete this work.

## 2026-12-04 — second implementation round
- Initial CI head 0a70d37: desktop Linux aborted after 194 passed; four other workflows succeeded and desktop Windows succeeded.
- Observed actual reference headers: EasyEDA 6.5.61 in SuperESP32 Gerbers, KiCad/Pcbnew 10.0.5 in Esteira simplificada Gerbers. These are header observations, not a full import test in the new dialog.
- Added tests for version recognition, mixed metadata, cooperative cancellation, responsiveness, asynchronous snapshot import, and footer reachability. Await new CI; no merge or CNC execution.

## 2026-12-04 — third implementation round
- Inspected the original SuperESP32 ZIP (11 files) and the four available Esteira simplificada source files, confirming EasyEDA 6.5.61 / KiCad 10.0.5 and Excellon TYPE / FileFunction plating conventions. No full import of these boards in the new interface yet.
- Added original high-DPI generator-specific pictograms and fallback, with no third-party artwork. Official marks remain optional future refinement subject to user acceptance and verified redistribution terms; see https://easyeda.com/page/legal and https://www.kicad.org/about/licenses/.
- Centralized explicit plating declaration checks, rejecting contradictory overrides even on empty files and cached imports. New regression tests cover TYPE, conflicts and image generation.
- Async revision 42af6d4 still pending full CI in the last query. Linux Qt teardown is not yet confirmed fixed. No merge; performance checkpoint unchanged.

## Stabilization checkpoint — fourth round
- Original SuperESP32 ZIP: 11 files, five selected machining sources (two copper, one outline, two PTH drill files), five recognized auxiliary layers, one ignored documentation file. Esteira simplificada: four available original files, all machining sources. Independent local header/extension classification following the review rules: 15 files, zero unresolved. This was not a Gerbonara/CAM or native UI test.
- Async revision 42af6d4 Linux desktop job 145259721954: 206 tests passed, followed by segmentation fault (exit 139). Earlier native teardown failure remains unresolved. Added join of main task worker before publishing results, repeat-open/close disposal test, explicit Qt fixture disposal and session QApplication lifetime. No test failure is suppressed.
- Added research/check_import_workspace.py for local comparison of old automatic ZIP import with reviewed import: compare source checksums, exact PCB geometry (apart from permitted enrichment of unknown drill plating), preservation of known plating, and report outline status. Synthetic regression added. Full real-board parser/CAM comparison still pending.
- No new UI features planned during stabilization. IW-07 and IW-08 remain open, no merge, performance PR #4 stays at its validated checkpoint.

## Visual finish checkpoint
- User confirmed that the interface works very well on Windows, but rejected the synthetic CAD badges. Removed them; official KiCad source SVG (unmodified) shown as a homepage link, local images supported for other vendors, plain text fallback. No logo downloads by the application. EasyEDA actual artwork located but not bundled because asset retrieval and broad redistribution rights could not be verified.
- All five workflows succeeded at 6b9ee1b. New visual-only regression pending. Preserve performance checkpoint and wait for visual and named-board acceptance before merging.
