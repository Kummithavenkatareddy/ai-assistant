# Phase V1.1 — Deterministic Read-Only Obstruction Detection Report

## 1. Implementation (`capabilities/browser/obstruction_detector.py`)

Uses bounded read-only browser geometry (`elementFromPoint`, Shadow DOM piercing via `shadowRoot.elementFromPoint`, `getBoundingClientRect`, `getComputedStyle`, top-layer `dialog:modal`, `pointer-events`, fixed/sticky coverage ratio, iframe ownership, and 5/3-point result-region grid probing) to detect genuine blocking overlays **without** VLM inference and **without** calling `page.aria_snapshot()`.

## 2. Measured Accuracy Across 32 Held-Out Layouts (`05_HELDOUT_SCENE_EVALUATION.csv`)

| Category | Fixtures | Deterministic Result | Notes |
|---|---|---|---|
| **Unsemantic blocking modals** | `H01`, `H02`, `H03` | **`3/3` `RESULT_REGION_OBSTRUCTED`** | Zero `role="dialog"` required! |
| **Semantic / top-layer `<dialog>`** | `H07`, `H08` | **`2/2` `RESULT_REGION_OBSTRUCTED`** | Matches `aria-modal` & `dialog:modal` |
| **Full-screen loading backdrops** | `H13`, `H14` | **`2/2` `RESULT_REGION_OBSTRUCTED`** | Catches blocking spinner/progress overlays |
| **Occluded search results (`S11` sibling)** | `H32` | **`1/1` `RESULT_REGION_OBSTRUCTED`** | Shadow verifier flipped `dom=True` → `reconciled_verified=False:BLOCKED_BY_OVERLAY (source=both)` |
| **Nonblocking toast / FAB / slim bar** | `H04`, `H05`, `H06` | **`3/3` `NONE` (0 false positives!)** | Small / non-backdrop / `role="status"` ignored cleanly |
| **Disabled buttons** | `H09`, `H10` | **`2/2` `NONE` (0 false positives!)** | Disabled state stays owned by DOM/ARIA |
| **Clean forms & canvas** | `H19–H21`, `H29–H30` | **`5/5` `NONE` (0 false positives!)** | Zero false blockers |
| **Active task portals** | Unit tested + detector rule | Differentiated (`ACTIVE_TASK_PORTAL`) | Calendar/listbox/autocomplete not flagged as modal blockers |
| **Inline auth / CAPTCHA (non-modal)** | `H22–H25` | `NONE` (not an overlay) | Handled by privacy gate / DOM / visual triage on page transition |

## 3. Limitations

1. **Inline non-overlay security/auth/CAPTCHA pages** (`H22–H25`) are not fixed-position overlays, so deterministic occlusion alone correctly reports `NONE` — reinforcing why `initial_unfamiliar_page` / `navigation_or_document_transition` triggers in adaptive triage are mandatory.
2. **Cross-origin iframe internals** cannot be pierced by `elementFromPoint` from the top document; reported conservatively via `in_nested_frame=True`.
3. **Pure canvas controls** (`H29`, `H30`) have no DOM subtree inside `<canvas>` and remain visual-only territory.
4. **Pure styled errors** (`H17`, `H18`, `H31`) are normal flow elements, not overlays — visual triage handles them.
5. **Simulated HTML tests** (`TestBrowserObservationProvider`) return `UNCERTAIN` (`no_live_page_for_geometry_probe`).
