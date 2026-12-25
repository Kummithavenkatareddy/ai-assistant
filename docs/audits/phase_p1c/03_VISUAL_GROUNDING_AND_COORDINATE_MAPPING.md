# Phase P1-C — Visual Grounding and Coordinate Mapping

## 1. Explicit Coordinate-Space Transformations

All coordinate conversions pass through `transform_visual_coordinates(x, y, geometry, target_space=...)` in `capabilities/browser/visual_fallback.py`. Every invalid, non-finite (`NaN`/`Inf`), zero-zoom, missing-viewport, or out-of-bounds mapping fails closed (`None, reason`).

Supported source spaces (`contracts.browser.CoordinateSpace`):
- `css_viewport` (Playwright `page.screenshot(scale="css")` default — 1:1 with `page.mouse.click(x, y)` CSS pixels)
- `device_pixel` (divides by `device_scale_factor`)
- `document` (subtracts `scroll_x`, `scroll_y`)
- `cropped_image` (adds `crop_offset_x`, `crop_offset_y`)
- `perception_frame` (scales by `viewport / image` dimensions)
- `window_relative` (divides by `zoom_factor`)
- `physical_screen` (subtracts window origin, divides by `dpr * zoom_factor`)
- `normalized_1000` (maps `[0..1000]` normalized model output to `viewport_width × viewport_height` CSS pixels)

Nested iframe offsets (`frame_offset_x`, `frame_offset_y`) apply when mapping into top-level `css_viewport`.

## 2. Key Empirical Discovery: `Qwen3-VL-4B-Instruct` Native `[0..1000]` Coordinates

During live OVMS Profile B benchmarking (`1024×640` viewport, `device_scale_factor=1.5`), `Qwen3-VL-4B-Instruct` returned coordinates in its pretrained **`[0..1000]` normalized coordinate space** even when prompted to emit `0–1024` / `0–640` CSS pixels:

| Fixture | Raw VLM `(x, y)` | Interpreted as CSS (Wrong) | Mapped via `NORMALIZED_1000` → CSS | Expected Target Center | Live `mouse.click()` Result |
|---|---|---|---|---|---|
| `canvas_toggle.html` (`BAR VIEW`) | `(343, 270)` | `(343, 270)` (misses vertically) | **`(351, 173)`** | `~(355, 170)` | **`#status='VIEW: BAR'` (HIT)** |
| `custom_widget.html` (`Toggle Satellite`) | `(100, 140)` | `(100, 140)` (misses vertically) | **`(102, 90)`** | `~(102, 88)` | **`#st='ON'` (HIT)** |
| `heldout_badge.html` (`RESUME`) | `(297, 187)` | `(297, 187)` (misses vertically) | **`(304, 120)`** | `~(305, 120)` | **`#hres='RUNNING'` (HIT)** |
| `icon_only.html` (`Settings`) | Benchmark: `(54, 163)`; Hit script short prompt: `(0, 0)` | Benchmark: `(54, 163)` (miss); Hit script: `(0, 0)` | Benchmark: **`(55, 104)`**; Hit script: `(0, 0)` | `~(59, 104)` | **MISS (`0,0` emitted on short prompt; `3/4` total live hits)** |

**Resolution applied:**
1. Added `CoordinateSpace.NORMALIZED_1000` to `contracts/browser.py` and `transform_visual_coordinates()`.
2. Updated `VisualFallbackResolver.resolve()` prompt to explicitly ask for `"coord_space": "normalized_1000"` (`0–1000`) and honor it during transformation.
3. **Recommended follow-up for P1-D:** Add an explicit rejection guard for degenerate `(0, 0)` coordinate proposals when `status == "GROUNDED"` unless DOM hit-testing confirms an interactive target exists at `(0, 0)`.

## 3. Semantic DOM Recovery Priority

Before emitting a raw `visual:<x>,<y>` click, `VisualFallbackResolver.resolve()` calls `engine.resolve_dom_at_coordinates(cx, cy)` (read-only `document.elementFromPoint`). When the hit lands on a non-canvas DOM element uniquely matching one enabled semantic candidate in `ctx.candidate_elements`, SAM returns a normal structured `CLICK` on that `obs_N_eK` element ID instead of a coordinate click (`V21_SEMANTIC_DOM_RECOVERY_PRIORITY`: PASSED).

## 4. Ten-Point Pre-Dispatch Freshness Validation (`validate_visual_action_freshness`)

Every coordinate click validates immediately prior to dispatch:
1. Cancellation token (`is_cancelled`)
2. `SafetyController.authorize_dispatch(expected_safety_generation=...)` (rejects old-generation actions even after E-stop + reset)
3. `browser_session_id` match
4. `tab_id` match
5. URL (excluding fragment), `document_id`, and `frame_id` invariance
6. Consent status (`consent_revoked` fails closed with `PRIVACY_BLOCKED`)
7. Monotonic screenshot age (`<= max_age_s`, default `5.0s`)
8. Geometry invariance (`viewport_width/height ±2px`, `DPR/zoom ±0.05`, `scroll_x/y ±4px`)
9. Live `elementFromPoint` check (rejects SAM overlay, modal occlusion, disabled controls, disappearing targets)
10. Consequential action prohibition (`is_consequential_visual_target` blocks pay/delete/upload/reset targets)
