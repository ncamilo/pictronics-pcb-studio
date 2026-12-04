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
| IW-05 | CAD metadata recognition and unknown/mixed fallback | Initial implementation; version extraction, official licensed logos and broader signatures pending |
| IW-06 | Responsive archive inspection on worker, usable compact/expanded layouts on 1120x650 and 1366x720, cancellation and error recovery | Pending |
| IW-07 | Automated regressions for direct ZIP, manual inputs, project reopen, CAM, all CI workflows | Pending |
| IW-08 | User validation on SuperESP32, Esteira simplificada, PWM555 and PWM555 panel; no manufacturing execution | Pending |

Auxiliary roles are displayed and excluded from current CAM, not rendered or stored as machining layers. Neutral CAD marks are placeholders, not official logos. Existing automatic ZIP API remains available. Explicit drill roles in new archives are intentionally rejected by old readers that do not know those roles; original archives remain readable. Review classification cannot override contradictory parsed drill plating. New ZIP inspector currently scans synchronously within bounded reads; async responsiveness is a required gate, not yet claimed.

Resume performance only after the entry gates are accepted, PR reviewed/merged into feature/arc-preview and the performance branch reconciled without losing its tested changes. Never change the preserved baseline or main merely to complete this work.
