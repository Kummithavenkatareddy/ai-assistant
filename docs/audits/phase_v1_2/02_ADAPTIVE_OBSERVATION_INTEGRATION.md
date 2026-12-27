# Phase V1.2 — Adaptive Observation & Obstruction Integration

## 1. Feature Flag & Rollback Safety

- New setting in [config/settings.py](file:///c:/Users/kvred/projects/ai-assistant/config/settings.py):
  - `is_adaptive_scene_enforcement_enabled()` (`SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED`, default **`0` / `False`**).
- Existing production defaults **unchanged**:
  - `SAM_VISUAL_SCENE_OBSERVER_ENABLED=0`
  - `SAM_VISUAL_SCENE_SHADOW_MODE=1`
  - `SAM_BROWSER_EXECUTION_MODE=structured`
  - `SAM_VISUAL_ESCALATION_ENABLED=0`
- Disabling `SAM_ADAPTIVE_SCENE_ENFORCEMENT_ENABLED` restores exact pre-V1.2 `BrowserTaskManager` and `BrowserVerifier` behavior immediately.

## 2. Expanded Selective Adaptive Triage (`should_trigger_adaptive_triage`)

[perception/scene_observer.py](file:///c:/Users/kvred/projects/ai-assistant/perception/scene_observer.py) now handles:
- `is_initial_page`, `navigation_or_doc_changed`
- **`async_challenge_appeared`** (closes `H25_CAPTCHA_PUZZLE` appearing asynchronously without navigation!)
- `relevant_async_state_change`
- `obstruction` (`blocking_overlay_detected`, `target_obstructed`, `result_region_obstructed`, `UNCERTAIN`)
- `unrecognized_dialog`, `loading_timeout`, `material_visible_error`, `structured_grounding_failure` / `repeated_structural_failures >= 2`, `has_canvas_control`, `conflicting_postcondition`
- **No unnecessary VLM calls:** skips on `routine_capture_tick`, `minor_pixel_delta_only`, `privacy_or_auth_blocked`, AND **`deterministic_handoff_already_known`**.

## 3. Bounded Resolution Escalation (`should_escalate_resolution`)

- Default triage stays compact at `768px`.
- Escalates selectively to `1024px`–`1280px` PNG ONLY when:
  - `small_warning_suspected=True` (addresses `H31_SMALL_WARNING` 12px text missed at `768px`)
  - `evidence_conflict=True`
  - Low-res triage returned `unknown`, `invalid`/`truncated`, or contradictory values
  - Geometry obstruction returned `UNCERTAIN`
  - DOM reported error while `768px` triage returned `error="no"`

## 4. Target-Specific Obstruction Integration (`BrowserTaskManager`)

Behind `is_adaptive_scene_enforcement_enabled()`:
- Runs read-only `inspect_page_obstructions()` (`elementFromPoint`, Shadow DOM piercing, top-layer `<dialog>:modal`, fixed/sticky coverage — zero `aria_snapshot()` calls) immediately before `CLICK`/`FILL`/`TYPE`/`SELECT` dispatch.
- Does **not** block unrelated actions merely because another viewport corner has a benign toast, floating widget, or active task portal (`ACTIVE_TASK_PORTAL`).
- Pauses via reversible `enter_trusted_handoff(..., handoff_reason="SUSPECTED_CHALLENGE_UNCERTAIN")` only when the **intended target itself** is obstructed by a blocking overlay.
