# Phase V3-C — 03. Live Annotation Event Integration

**Status:** Wired end-to-end (passive visualization only; zero execution authority)

## 1. Production Event Chain

```
BrowserTaskManager._emit_visualization()
  → ExecutionVisualizationController.emit()
    → EventBusVisualizationBackend (execution/visualization/event_bus_backend.py)
      → EventBus ("VISUALIZATION_UPDATE" / "VISUALIZATION_CLEAR")
        → server/ws.py:_on_event_bus_event() (redacted read-only fan-out)
          → DockBackendClient (visualization_update / visualization_clear Qt signals)
            → FloatingDockWindow._on_visualization_update() / _on_visualization_clear()
              → annotations_from_visualization_event() (contracts/dock.py)
                → PassiveAnnotationOverlay (ui/annotation_overlay.py)
```

## 2. Speculative Coordinate Rejection (Defense-in-Depth)

Speculative or planned coordinates are rejected at **three** independent layers:
1. `ExecutionVisualizationController.emit()` strips `bounds` when `status == "planned"`.
2. `EventBusVisualizationBackend.emit()` enforces `payload["bounds"] = None` and `is_coordinate_backed = False` if `status == "planned"`.
3. `contracts.dock.annotations_from_visualization_event()` returns `[]` if `status == "planned"` or `not is_coordinate_backed`.

## 3. Preference & Safety Lifecycle Coupling

- `FloatingDockWindow._sync_overlay_prefs()` pushes live `show_target_highlights` and `show_contextual_feedback` toggles straight to `PassiveAnnotationOverlay.set_preferences()`.
- `FloatingDockWindow._apply_snapshot()` immediately invokes `self._annotation_overlay.clear_all(...)` on:
  - `emergency_stopped`
  - `observation_paused`
  - `WAITING_FOR_USER`, `OBSERVATION_PAUSED`, `COMPLETED`, `FAILED`, `CANCELLED`, `EMERGENCY_STOPPED`, `DISCONNECTED`
- `FloatingDockWindow._on_connection_changed(False)` immediately clears overlays with `"backend_disconnected"`.
- Verified in `tests/ui/test_v3c_launcher_tray_and_integration.py::test_event_bus_visualization_backend_and_planned_coord_rejection`.

## 4. Coordinate-Space Ambiguity Fix (`contracts/dock.py:map_viewport_box_to_screen`)

Added explicit `CoordinateSpace` enum (`DOCUMENT_CSS`, `VIEWPORT_CSS`, `SCREEN_PHYSICAL`, `QT_LOGICAL`):
- **`VIEWPORT_CSS` (default):** Matches `Element.getBoundingClientRect()` & Playwright `bounding_box()`. **Never** subtracts `scroll_x`/`scroll_y`.
- **`DOCUMENT_CSS`:** Subtracts `scroll_x`/`scroll_y` **once** before scaling.
- **`SCREEN_PHYSICAL`:** Passes rounded physical desktop pixels straight through (zero double DPR/zoom scaling).
- **`QT_LOGICAL`:** Scales by `dpi_scale` **once** (ignores browser zoom).
- **`host_client_origin_xy`:** Accepts measured Win32 `ClientToScreen(hwnd, (0, 0))` origin rather than assuming fixed chrome height.
- Added `physical_box_to_qt_logical()` helper to convert back to Qt logical pixels (divides by DPR once).

### Verified Alignment Results (`04_COORDINATE_AND_CAPTURE_ACCEPTANCE.csv`)
| Surface | Evidence | Expected | Measured | Result |
|---|---|---|---|---|
| Scrolled `240px` Chrome viewport | `live_playwright_chromium` | `delta_y=240` (no double subtraction) | `y0=480, y1=240, delta_y=240` | **PASS** |
| Resized `800×600` & moved window | `live_playwright_chromium` | `sx=220, sy=290` | `mapped=(220, 290, 160, 40)` | **PASS** |
| Negative monitor `(-1920, 0)`, DPI `1.5` | `deterministic_contract_math` | `(-1845, 230, 180, 60)` | `(-1845, 230, 180, 60)` | **PASS** |
