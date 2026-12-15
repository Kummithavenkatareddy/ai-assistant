# Phase 16R-E2R3 + V — SAM Virtual Cursor Architecture & Evaluation

**Date:** 2026-12-15  
**Scope:** WP3 (Capability-Neutral Passive Visualization Layer), WP4 (Cursor Behavior & Coordinate Mapping), WP5 (Isolation & Non-Blocking Delivery), WP6 (React Settings Integration), and WP7 (Live Screenshot & Latency Evaluation).  
**Native Packaging & Dependencies:** Zero new Python or npm packages added; uses built-in Windows Win32 layered GDI (`ctypes`) + existing `PIL` (`12.3.0`) + existing React `SettingsView`. Native Tauri packaging remains deferred per owner directive.

---

## 1. Architecture Overview (Passive & Capability-Neutral)

All execution authority remains strictly inside `ToolCallingLayer`, `BrowserTaskManager`, and `BrowserActionValidator`. Visualization is strictly an observer side-channel:

1. **Neutral Contract (`contracts/visualization.py`):**
   - `VisualizationActionState` (`THINKING`, `NAVIGATING`, `READING`, `CLICKING`, `TYPING`, `SELECTING`, `SCROLLING`, `VERIFYING`, `WAITING`, `ATTENTION_REQUIRED`, `FAILED`, `IDLE`).
   - `VisualizationTargetBounds` computes physical screen coordinates via `.to_screen_rect()` using viewport position, chrome offset, scroll-free live viewport `getBoundingClientRect()`, nested iframe chain offsets (`frame_offset_x/y`), `device_scale_factor`, and `zoom_factor`.
   - `ExecutionVisualizationEvent` attaches `is_coordinate_backed`: planned or ungrounded actions (`status="planned"`, no valid live bounds) emit status-only indicators and never invent fake coordinates.
2. **Bounded Non-Blocking Controller (`execution/visualization/controller.py`):**
   - `ExecutionVisualizationController` processes events on a background daemon worker fed by a bounded `Queue(maxsize=32)`. When new execution steps arrive before animation finishes, obsolete queued motion events are coalesced so execution never stalls.
   - `sanitize_visual_target_label()` strips entered secrets, password/OTP labels, Bearer tokens, and long free-form strings so private values never surface in pill badges.
   - Supports live `set_preferences(VisualizationPreferences)` updates from `SAMBrowserProfileStore` and `/api/browser/preferences` without restarting running tasks; clean `shutdown()` wired into `bootstrap/lifecycle.py`.
3. **Win32 Click-Through Overlay Backend (`capabilities/browser/drivers/windows_cursor_overlay.py`):**
   - Renders an independent top-level Win32 window created with `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE` and `WM_NCHITTEST -> HTTRANSPARENT`.
   - Draws anti-aliased RGBA frames (blue SAM vector arrow cursor, `"SAM"` + concise action verb pill, active element highlight box, expanding click ripple, and amber/crimson states for `ATTENTION_REQUIRED`/`FAILED`) via `UpdateLayeredWindow`.
   - Clean teardown deletes GDI `HBITMAP`/`HDC` objects and hides the window on task completion, pause, failure, cancellation, disconnect, or shutdown (`finally:` hook in `BrowserTaskManager.execute_task_loop`).
   - Coordinates stay out of browser DOM (`[data-sam-agent-overlay]` count = `0`) and CDP `Overlay.hideHighlight` runs prior to `GenericBrowserEngine.screenshot()` to prevent vision-prompt contamination.
4. **Live Nested Iframe Coordinate Resolution (`capabilities/browser/drivers/dom_analyzer.py`):**
   - `get_live_element_bounds(page, element)` queries live `getBoundingClientRect()` inside the resolved target frame, walks ancestor frames via `parent_frame` (stopping safely when `parent_frame is None` so `main_frame.frame_element()` never raises), sums `frame_element().bounding_box()` offsets (`frame_offset_x/y`), and pulls top-level viewport/DPR/window metrics from `page`.

---

## 2. React Frontend Integration (`WP6`)

- Updated `frontend/src/services/api.ts` (`ExecutionVisualizationPreferences` in `BrowserPreferencesData` & `updateBrowserPreferences`).
- Updated `frontend/src/components/settings/SettingsView.tsx` with an **Execution Visualization & Virtual Cursor** card containing immediate-persisting toggles:
  - **Show SAM virtual cursor** (`show_virtual_cursor`, default `true`)
  - **Highlight active elements** (`highlight_active_elements`, default `true`)
  - **Show action descriptions** (`show_action_descriptions`, default `true`)
  - **Performance mode — visualization disabled** (`performance_mode`, default `false`)
- Verified live mid-task preference toggling (`B14`: `POST /api/browser/preferences` returned `200` with `performance_mode=True` then `False` while `B2` remained running) and Vitest component rendering + persistence (`SettingsView.test.tsx`, `5` Vitest files / `42` tests passing, `npm run build` exit `0`).

---

## 3. Live Visual Proof, Isolation & Latency Benchmarks (`WP7`)

Visual inspection of captured desktop screenshots from `T4` run (`btask_22483e9f16`):
- **Click Target & Ripple (`scratch/phase16re2r3_cursor_proof_click.png`):** Blue SAM cursor centered on `Primary Click Target` inside headed Chrome, crisp blue element outline, circular ripple ring, and pill label `SAM Clicking · Primary Click Target`.
- **Typing Target & Under-Overlay Action (`scratch/phase16re2r3_cursor_proof_type.png`):** Shows `Primary Click Target` changed to `Clicked Top 1` (confirming real Playwright click dispatched directly underneath the Win32 overlay), cursor glided smoothly to `Enter City` textbox with `SAM Typing · Enter City`.
- **Nested Iframe Target Alignment (`scratch/phase16re2r3_cursor_proof_iframe.png`):** With live offset `frame_off=(37.0, 165.8125)` inside `Nested Iframe Frame`, SAM cursor, ripple ring, active box, and `SAM Clicking · Confirm Iframe Button` align accurately over `Confirm Iframe Button`.
- **Scroll Viewport Re-projection (`B9`):** Scrolling `750px` updated `below_fold_y=436.8125` inside `[0, viewport_height]` cleanly.
- **Physical Cursor Independence (`B10`):** Static grep across `windows_cursor_overlay.py` and `execution/visualization/controller.py` verified **zero** calls to `SetCursorPos`, `mouse_event`, or `SendInput`. During headed `T4` runtime, `GetCursorPos()` read `before=(934,299)` and `after=(892,311)` (physical pointer movement on the host desktop, nowhere near the target coordinates `(140,116)`, marked honestly as `FAIL_ENV_DRIFT` in `02_FOCUSED_ACCEPTANCE.csv`).
- **DOM Purity & Click Passthrough (`B11`):** `click_under_overlay=True`, `dom_overlay_cnt=0`.
- **Failure/Planned Semantics & Teardown (`B12`, `B13`):** Planned actions carry `is_coordinate_backed=False`; `FAILED` emits accurate error state; `B13` confirmed `window_visible=False` and `cleared_bmp=True`.
- **Latency Overhead (`B15` — 5x `navigate + observe + click` iterations on headed Chrome):**
  - Visualization ON: `652.54 ms`
  - Visualization OFF: `667.56 ms`
  - Measured difference: `-2.25%` (within normal local browser timing variance; zero sleep delays and zero blocking overhead on execution).
