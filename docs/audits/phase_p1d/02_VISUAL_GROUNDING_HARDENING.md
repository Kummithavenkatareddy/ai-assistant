# Phase P1-D0 — Visual Grounding Hardening

## 1. Degenerate & Contradictory Coordinate Guards (§5 & §6)

Implemented across `capabilities/browser/visual_fallback.py`, `capabilities/browser/generic_engine.py`, and `capabilities/browser/validator.py`:

- **Degenerate `(0,0)` rejection:** Raw coordinate proposals resolving to `(0, 0)` fail closed with `DEGENERATE_ORIGIN_COORDINATES` in `VisualFallbackResolver.resolve()`, `GenericBrowserEngine.click_coordinates()`, and `BrowserActionValidator` Step `5b`. Exception: when `resolve_dom_at_coordinates(0, 0)` uniquely matches an enabled semantic DOM element, SAM executes that **structured locator** (`obs_N_eK`), never a raw `visual:0,0` click.
- **Zero-size / negative bounding boxes:** Explicit `width <= 0` or `height <= 0` fails closed with `DEGENERATE_ZERO_SIZE_BOX`. Negative or non-finite (`NaN`/`Inf`) coordinates fail closed with `INVALID_VISUAL_COORDINATES`.
- **Contradictory `coord_space` declarations:** When the model supplies a `coord_space` contradicting `geometry.coordinate_space` (and not `normalized_1000`), SAM fails closed with `CONTRADICTORY_COORD_SPACE` rather than guessing.
- **Multi-viewport / DPR validation:** `CoordinateSpace.NORMALIZED_1000` verified across `6` viewports (`1024×640`, `1280×720`, `1366×768`, `1920×1080`, `900×900`, `390×844`) × `4` DPRs (`1.0`, `1.25`, `1.5`, `2.0`) = **`24/24` passed**.

## 2. Trusted Screenshot Permission Provenance (§7)

**Defect found during audit:** `VisualFallbackResolver.resolve()` previously defaulted `consent_verified: bool = True`, allowing a caller-supplied Boolean to represent authorization. In addition, `capabilities/browser/tools.py:2062` captured a screenshot *before* calling `assess_browser_privacy()`.

**Fixes applied:**
1. Added `validate_browser_screenshot_permission()` in `capabilities/browser/visual_fallback.py`:
   - Caller-supplied `consent_verified=False` can **only DENY**, never grant authorization.
   - Always validates `SafetyController.authorize_dispatch(expected_safety_generation=...)`, `assess_browser_privacy()`, restricted browser schemes (`chrome://`, `about:config`, `file://`, `credentials`), local-vs-cloud disclosure policy, cancellation token, and (when attached) live `PerceptionService` consent state.
2. Enforced `validate_browser_screenshot_permission()` at **all 4 checkpoints**:
   - Checkpoint 1: before screenshot acquisition (`resolve()`).
   - Checkpoint 2: immediately before VLM disclosure (`resolve()`).
   - Checkpoint 3: immediately after VLM response (`resolve()` — discards late results).
   - Checkpoint 4: immediately before coordinate dispatch (`validate_visual_action_freshness()`).
3. Fixed `capabilities/browser/tools.py:2060-2075` to evaluate `assess_browser_privacy()` **before** invoking `engine.screenshot()`, refusing disk `screenshot_path` writes and restricted-scheme captures on sensitive pages and stripping raw `bytes_b64`/`png_bytes` from serialized metadata.

## 3. Semantic Recovery vs Canvas Region Distinction (§8)

`VisualFallbackResolver.resolve()` now distinguishes:
- **`target_surface = "semantic_dom"`** (`resolved_via_semantic_dom=True`): `elementFromPoint()` hit a non-canvas element uniquely matching one enabled semantic candidate → executes structured `obs_N_eK` locator.
- **`target_surface = "canvas_region"`** (`resolved_via_semantic_dom=False`): `elementFromPoint()` returned `<canvas>` → never masquerades as a unique semantic DOM button match; remains a bounded, low-risk visual coordinate click inside the canvas surface.
- **`target_surface = "visual_region"`**: non-canvas custom element lacking unique semantic candidate match.

## 4. Prompt Consistency Investigation (§9)

In P1-C, `icon_only.html` succeeded (`(54, 163)` → `(55, 104)`) with the full structured prompt contract (`status`, `label`, `ui_state`, `coord_space`) but emitted `(0, 0)` under a shortened minimal prompt lacking `status` and `ui_state`. Freezing the full production JSON contract (`PROD_GROUND_PROMPT` in `scratch/run_p1d_heldout_eval.py`) eliminated `(0, 0)` emissions across **`48/48` live Mode B VLM calls** (`0` degenerate emissions).
