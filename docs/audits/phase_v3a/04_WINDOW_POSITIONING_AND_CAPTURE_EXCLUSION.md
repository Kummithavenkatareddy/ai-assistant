# Phase V3-A — Window Positioning, Multi-Monitor Support & Capture Exclusion

## 1. Multi-Monitor, Negative-Coordinate & DPI-Aware Positioning
Implemented purely in [contracts/dock.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/dock.py) and wired to live `QApplication.screens()` in [ui/floating_dock.py](file:///c:/Users/kvred/projects/ai-assistant/ui/floating_dock.py):

- **Default placement:** top-center of primary monitor work area (`compute_default_top_center`), respecting taskbar exclusion and monitor `dpi_scale` (`top_margin * dpi_scale`).
- **Dedicated drag handle (`⋮⋮`):** `_GripWidget` intercepts pointer press/move/release exclusively — dragging smoothly moves the dock with **zero accidental task submission**.
- **Clamping:** `clamp_dock_to_work_area()` selects the best intersecting monitor (nearest center fallback if off-screen) and clamps within `[left, right - width] × [top, bottom - height]`, fully supporting **negative monitor coordinates** (e.g., secondary monitor `[-1920, 0)`).
- **Monitor disconnect recovery:** `normalize_after_monitor_change()` recovers cleanly to primary top-center whenever a saved `monitor_name` disappears or moves out of range (verified in `test_multimonitor_negative_coords_dpi_and_disconnect_recovery`).
- **Persistence:** debounced (`350 ms`) `POST /api/dock/preferences` saves **only** UI preferences (`x`, `y`, `monitor_name`, `show_status_card`, `dashboard_url`) via existing `ConfigManager` (`settings.json`). Never stores task state inside the dock.
- **Reset Position:** `Right-click → Reset Position (Top Center)` returns dock to primary top-center and persists.

## 2. Live Win32 Capture Exclusion Verification
- Applied via `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE=0x11)` in `FloatingDockWindow.showEvent()` (matching existing `capabilities/browser/drivers/windows_cursor_overlay.py`).
- Verified live on Windows 11 (`task-671` & `test_floating_dock_widget_ui_draft_waveform_and_capture_exclusion`):
  - **`hwnd=460282`, `ok=True`, `affinity=0x11` (`WDA_EXCLUDEFROMCAPTURE`)**!
- Passive highlights/annotations (`AnnotationRegionBoundary` stub for V3-B) remain strictly click-through (`WS_EX_TRANSPARENT`) and capture-excluded.
- Interactive dock controls deliberately accept user clicks without adding any independent capture loop or weakening `PerceptionService` consent/scope checks.
