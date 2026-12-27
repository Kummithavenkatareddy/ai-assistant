# Phase V3-B — 04. Visualization Privacy and Safety

## 1. Click-Through & Non-Activating Window Guarantees

`ui/annotation_overlay.py` enforces passive behavior at both the Qt and Win32 layers:

- **Qt flags & attributes:**
  - `FramelessWindowHint | WindowStaysOnTopHint | Tool | WindowDoesNotAcceptFocus | WindowTransparentForInput`
  - `WA_TranslucentBackground = True`
  - `WA_TransparentForMouseEvents = True`
- **Win32 extended styles (`apply_win32_click_through(hwnd)`):**
  - `WS_EX_TRANSPARENT` (`0x00000020`) — pointer events pass directly to the underlying window
  - `WS_EX_LAYERED` (`0x00080000`) — layered translucent composition
  - `WS_EX_NOACTIVATE` (`0x08000000`) — never steals keyboard focus
  - `WS_EX_TOOLWINDOW` (`0x00000080`) — excluded from taskbar and Alt-Tab switcher

Verified in `test_passive_annotation_overlay_click_through_capture_excluded_and_clear`: `ov._click_through_applied is True`.

## 2. Capture Exclusion — Real Pixel Proof (Not Just Affinity Flag)

`showEvent()` applies `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE=0x11)` via `ui.floating_dock.apply_win32_capture_exclusion(hwnd, True)`.

Rather than trusting only `GetWindowDisplayAffinity`, `scratch/run_v3b_acceptance.py` executed a live pixel-level proof using `mss` on Windows 11:

1. Grabbed a `260×120` desktop region `(200, 200, 260, 120)` **before** showing the overlay.
2. Displayed a bright magenta (`#FF00FF`) `REGION_HIGHLIGHT` (`220×90`) directly inside that region.
3. Waited `150ms` for compositor settlement and re-captured the exact same region via `mss`.
4. Computed mean absolute RGB pixel difference across the full region.

| Metric | Measured Value | Result |
|---|---|---|
| `GetWindowDisplayAffinity` | `0x11` (`WDA_EXCLUDEFROMCAPTURE`) | `ok=True` |
| `mss` mean absolute pixel diff | **`0.00`** | **`excluded=True`** |

Zero overlay pixels leaked into the real captured frame, ensuring SAM cannot mistake its own highlights, rings, or context cards for application UI elements.

## 3. Content Redaction & Privacy

- All `CONTEXT_CARD` labels pass through `contracts.dock.sanitize_dock_status_text(it.label, max_len=64)`.
- Strings matching `_SECRET_TEXT_RE` (passwords, OTPs, PINs, CVVs, secrets, API keys, bearer tokens, access tokens, session IDs, credit card numbers, private keys) are replaced with `"Protected interaction"`.
- Raw screenshots, model prompts, internal reasoning, and webpage DOM secrets are never rendered in annotations.
- Feature flags remain fail-safe:
  - `SAM_VISUAL_ESCALATION_ENABLED` defaults to `False` (`0`, verified in `config/settings.py:1100–1104`).
  - `is_perception_cloud_vision_allowed()` remains strictly `False` unless both global and perception cloud opt-ins are explicitly enabled.

## 4. Safety Lifecycle & Immediate Cleanup

`PassiveAnnotationOverlay.clear_all(reason)` immediately:
1. Records `reason` (`user_takeover`, `task_completed`, `expired`, etc.).
2. Empties `_items`.
3. Stops `_expiry_timer`.
4. Calls `self.hide()` and `self.update()`.

Verified live in both unit tests (`clear_all("user_takeover")`) and acceptance script (`clear_all("task_completed")`): `active_count() == 0` and `isVisible() is False` immediately.

## 5. Pending Physical Safety Gate

- Automated Win32 checks and `mss` pixel exclusion do **not** substitute for physical keyboard/mouse verification.
- The 12-check Windows physical safety checklist (`scratch/physical_safety_fixture.html`) remains **`PHYSICAL_SAFETY_PENDING`**.
- Physical microphone verification remains pending owner execution.
- **`V2-B` public website autonomous testing remains `BLOCKED`** pending owner sign-off.
