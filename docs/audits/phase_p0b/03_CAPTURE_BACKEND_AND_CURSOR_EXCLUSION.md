# Phase P0-B — Capture Backend and Virtual Cursor Exclusion

**Phase:** P0-B (`Continuous Local Visual Perception Foundation`)  

## 1. CaptureBackend Abstraction & Scoped Windows Acquisition

Implemented in [perception/capture.py](file:///c:/Users/kvred/projects/ai-assistant/perception/capture.py):

- **Abstraction (`CaptureBackend`):** `is_available()`, `open_scope(scope)`, `query_geometry(scope)`, `grab(scope)`, `close()`. Configurable via `SAM_PERCEPTION_CAPTURE_BACKEND=mss` (`create_capture_backend()`), with `ScreenCaptureServiceCompatibilityBackend` wrapping the legacy explicit capture path for compatibility.
- **Dependency Selection:** `mss==10.2.0` (`~67 KB`) installed cleanly into Python `3.14.3` and added to `requirements.txt` (`mss>=10.0.0`) with thread-local `mss.mss()` handles (`threading.local()`) closed on `close()`.
- **Strict Window vs. Monitor Isolation:**
  - `CaptureScope` forces `allow_monitor_fallback = False` for `CaptureScopeKind.WINDOW`.
  - `_grab_win32_printwindow(hwnd)` uses Win32 `PrintWindow(hwnd, hdc, PW_RENDERFULLCONTENT=2)` (with `PrintWindow(..., 0)` fallback still strictly bound to `hwnd`).
  - **Explicit failure classifications (no monitor crop fallback on failure):**
    - Missing/closed HWND -> `SCOPE_UNAVAILABLE`
    - Minimized (`IsIconic(hwnd)`) -> `MINIMIZED_WINDOW`
    - `PrintWindow` returning `0` -> `PROTECTED_CONTENT`
    - Secure desktop / locked workstation (`OpenInputDesktop`) -> `SECURE_DESKTOP`
    - Zero/uniform DRM frame (`_is_black_or_uniform_frame`) -> `BLACK_FRAME`
- **Geometry & DPI Accounting:** `CaptureGeometry` records original physical dimensions, retained downscaled dimensions (`scale_factor_x`, `scale_factor_y`), screen origin (`origin_x`, `origin_y`), `monitor_index`, and per-window DPI scaling (`GetDpiForWindow(hwnd) / 96.0`).

## 2. Virtual Cursor Overlay Exclusion (`WDA_EXCLUDEFROMCAPTURE`)

Updated [capabilities/browser/drivers/windows_cursor_overlay.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/windows_cursor_overlay.py):

1. **`SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)` (`0x00000011`):**
   - Invoked inside `WindowsCursorOverlayBackend._create_win32_window()` immediately after `CreateWindowExW` creates the transparent layered cursor HWND.
   - Records `capture_affinity_attempted` and `capture_excluded` in `WindowsCursorOverlayBackend.get_metrics()`.
2. **Fallback Overlay Suppression Hook:**
   - Added `set_capture_suppression(suppressed: bool)` on `WindowsCursorOverlayBackend` and `PerceptionService.register_overlay_suppression_hook(hook)` so any host environment where `SetWindowDisplayAffinity` returns `False` can temporarily suppress overlay rendering around screen grabs without losing click-through/non-activating flags (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE`).
3. **64-bit Win32 `ctypes` Handle Fix Discovered & Corrected During Integration Testing:**
   - Testing `WindowsCursorOverlayBackend(allow_win32_window=True)` on Python `3.14.3` x64 caught a Win32 access violation in `RegisterClassExW` caused by un-typed `kernel32.GetModuleHandleW(None)` defaulting to 32-bit signed `c_int` truncation of the 64-bit `HMODULE`.
   - Added explicit `.argtypes` and `.restype = ctypes.c_void_p` / `wt.ATOM` on `kernel32.GetModuleHandleW`, `user32.RegisterClassExW`, and `user32.CreateWindowExW` ([windows_cursor_overlay.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/windows_cursor_overlay.py#L357-L391)).

## 3. Empirical Exclusion Verification on Windows 11

Verified in [tests/perception/test_perception_windows_integration.py](file:///c:/Users/kvred/projects/ai-assistant/tests/perception/test_perception_windows_integration.py) (`test_real_win32_window_capture_minimize_move_resize_and_overlay_exclusion`):
- `WindowsCursorOverlayBackend` reported `hwnd > 0`, `capture_affinity_attempted=True`, `capture_excluded=True`.
- **Both** isolated `PrintWindow(WINDOW)` AND `mss` desktop `REGION` grabs over the active blue SAM cursor + pill badge excluded the overlay pixels (`< 25` signature blue pixels across the full window region and `< 2.0` mean pixel diff against clean pre-overlay baseline).
