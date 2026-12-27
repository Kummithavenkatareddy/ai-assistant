# Phase V3-B — 03. Coordinate Alignment and Freshness

## 1. Coordinate Transformation (`contracts/dock.py:map_viewport_box_to_screen`)

To prevent hardcoded screen coordinates and keep highlights aligned across displays, DPI scales, scrolling, and browser zoom, `map_viewport_box_to_screen()` transforms CSS viewport bounding boxes `(bx, by, bw, bh)` into physical screen coordinates `(sx, sy, sw, sh)`:

```python
scale = float(dpi_scale) * float(zoom_factor)
sx = int(round(wl + (float(bx) - float(scroll_x)) * scale))
sy = int(round(wt + float(chrome_top_offset_px) + (float(by) - float(scroll_y)) * scale))
sw = max(1, int(round(float(bw) * scale)))
sh = max(1, int(round(float(bh) * scale)))
```

### Defensive Guards
- Rejects non-finite coordinates (`math.isfinite`).
- Rejects non-positive width, height, `dpi_scale`, or `zoom_factor`.
- Rejects degenerate `window_rect` where `right <= left` or `bottom <= top`.
- Supports **negative virtual-screen coordinates** (e.g., secondary monitor positioned left of primary).
- Clamps rendered width/height to at least `1px`.

### Unit Verification
`tests/ui/test_v3b_annotations_and_lifecycle.py::test_coordinate_transform_and_annotation_freshness_provenance` verified:
- Input box: `(100, 200, 180, 44)`
- `window_rect`: `(-1920, 40, 0, 1080)` (left negative secondary monitor)
- `chrome_top_offset_px`: `80`, `dpi_scale`: `1.25`, `zoom_factor`: `1.0`, `scroll_x`: `0`, `scroll_y`: `120`
- Output: `(-1795, 220, 225, 55)` (`-1920 + 125`, `40 + 80 + 100`, `180 * 1.25`, `44 * 1.25`) — exact match.

## 2. Provenance Schema (`AnnotationRegionBoundary`)

Every target-specific annotation carries explicit provenance metadata:

| Field | Purpose |
|---|---|
| `region_id` | Unique annotation identifier |
| `task_id` | Owning task identifier |
| `session_id` | Owning browser/application session |
| `window_hwnd` | Native target window handle |
| `observation_id` | Authoritative observation that produced the bounds |
| `coord_space` | Coordinate space identifier (default `screen_physical`) |
| `safety_generation` | SafetyController generation at annotation creation |
| `created_monotonic` | Creation timestamp (`time.monotonic`) |
| `expires_monotonic` | Hard expiry timestamp (`0.0` means caller-managed) |
| `purpose` | Non-authoritative display purpose (default `activity_feedback`) |

## 3. Fail-Closed Freshness Rules (`is_annotation_fresh`)

`PassiveAnnotationOverlay.set_annotations()` filters every incoming annotation through `is_annotation_fresh()`. An annotation is rejected if **any** check fails:

| Failure Reason | Trigger |
|---|---|
| `invalid_dimensions` | `width <= 0` or `height <= 0` |
| `expired` | `expires_monotonic > 0` and `now >= expires_monotonic` |
| `task_mismatch` | `active_task_id` differs from `item.task_id` |
| `session_mismatch` | `active_session_id` differs from `item.session_id` |
| `window_changed` | `active_hwnd` differs from `item.window_hwnd` |
| `safety_generation_changed` | `active_safety_gen` differs from `item.safety_generation` |
| `observation_replaced` | `active_observation_id` differs from `item.observation_id` |

If zero accepted annotations remain, the overlay stops its 250ms expiry timer and immediately hides.

### Automatic Expiry Pruning
While annotations are visible, a `QtCore.QTimer` running at a bounded `250ms` interval calls `_prune_expired()`, dropping any item whose `expires_monotonic` has elapsed and calling `clear_all("expired")` once the list empties.

## 4. Known Limitation

Live browser-viewport-to-physical-screen alignment across multi-monitor DPI transitions and live browser zoom changes was verified via deterministic contract math tests rather than physical dual-monitor hot-unplug hardware testing.
