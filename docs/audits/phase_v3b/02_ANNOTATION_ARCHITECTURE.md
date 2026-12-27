# Phase V3-B — 02. Passive Annotation Architecture

**Status:** Implemented (`contracts/dock.py`, `ui/annotation_overlay.py`, `ui/floating_dock.py`, `server/router.py`)  
**Authority Boundary:** Strictly passive visualization — **zero execution authority**, zero mouse/keyboard injection, zero capture loops.

## 1. Design Principles

- **Reuse existing stack:** Built directly on the existing native Windows `PySide6 6.11.2` overlay foundation used by `ui/floating_dock.py` (no Electron, no new agent, no new model, no background screenshot loop).
- **Contract purity:** All types, validation, provenance checks, and coordinate transforms live in `contracts/dock.py` using stdlib + `typing` only (zero imports from `execution/`, `security/`, `core/`, `agents/`, `orchestration/`, `providers/`, `server/`, `capabilities/`, or UI toolkits).
- **Bounded geometry:** `PassiveAnnotationOverlay` resizes dynamically to the union bounding box of currently active annotations plus a `24px` margin for shadows/arrows rather than holding a persistent full-screen surface.
- **No action authority:** Annotations are strictly display-only hints. Clicking anywhere on an annotation passes straight through to the underlying application window.

## 2. Supported Annotation Primitives (`AnnotationKind`)

| Kind | Rendering Behavior | Default Accent / Style |
|---|---|---|
| `TARGET_OUTLINE` | Rounded rectangle outline (`10px` radius, `2.4px` stroke, subtle alpha-24 fill) | `#38BDF8` (sky) / `#22C55E` (completed) |
| `REGION_HIGHLIGHT` | Soft translucent region fill (`alpha=42`, `1.5px` stroke, `10px` radius) | `#F59E0B` (amber handoff/wait) |
| `CLICK_INDICATOR` | Outer translucent ring (`alpha=85`, `2.5px` stroke) + solid `4.5px` center dot | `#34D399` (emerald) |
| `CONTEXT_CARD` | Dark pill card (`rgba(17, 19, 23, 242)`, `12px` radius, leading state dot, `Segoe UI 10pt DemiBold`) | Text sanitized via `sanitize_dock_status_text(..., max_len=64)` |
| `CONNECTOR_ARROW` | Anti-aliased line with triangular arrowhead between `arrow_from_xy` and `arrow_to_xy` | Matches target accent color |

## 3. Floating Dock Preferences Integration

Three checkable preferences were added consistently across the contract, backend API, and native dock context menu:

1. **`contracts/dock.py` — `DockPreferences`:**
   - `show_virtual_cursor: bool = True`
   - `show_target_highlights: bool = True`
   - `show_contextual_feedback: bool = True`
   - Round-tripped in `to_dict()` / `from_dict()`.
2. **`server/router.py`:**
   - Extended `DockPreferencesRequest` (`lines 1458–1460`) and `update_dock_preferences()` (`lines 1488–1490`) so updates persist safely via the existing dock preferences endpoint.
3. **`ui/floating_dock.py` (`lines 991–996`):**
   - Right-click context menu exposes checkable toggles: **Show virtual cursor**, **Show target highlights**, and **Show contextual feedback**.
4. **`ui/annotation_overlay.py`:**
   - `set_preferences(show_target_highlights=..., show_contextual_feedback=...)` filters `CONTEXT_CARD` and highlight/outline/click primitives independently without touching interactive dock controls or microphone/Permission Centre state.

## 4. Rendered Visual Verification

All four demonstration frames were rendered via `scratch/run_v3b_acceptance.py` and visually inspected:

| File | Scenario | Visual Result |
|---|---|---|
| `screenshots/01_target_outline_and_context_card.png` | `TARGET_OUTLINE` + `CONNECTOR_ARROW` + `CONTEXT_CARD` ("Selecting destination") | Crisp rounded corners, arrow aligned cleanly to top edge of outline, legible text, zero clipping |
| `screenshots/02_click_indicator_and_verifying.png` | `CLICK_INDICATOR` + `CONTEXT_CARD` ("Verifying the result") | Centered ring + dot below dark pill card, clean contrast |
| `screenshots/03_waiting_for_signin_annotation.png` | `REGION_HIGHLIGHT` + `CONTEXT_CARD` ("Waiting for manual sign-in") | Subtle amber tint and border with clear dark handoff card |
| `screenshots/04_task_completed_annotation.png` | `TARGET_OUTLINE` + `CONTEXT_CARD` ("Task completed") | Clean green completion accent, zero overlap |

> Note: Static PNG captures were generated for visual verification; a live multi-window screen recording was not recorded during this offline run.
