# 04 — Live Target Resolution, Safety Enforcements & Closed-Loop Verification

**Primary Modules:**  
- [generic_engine.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/generic_engine.py) (`_resolve_live_locator`, `click`, `type`, `select`)  
- [validator.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/validator.py) (`validate_action`, `_detect_ambiguous_destructive_targets`)  
- [dom_analyzer.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/dom_analyzer.py) (`revalidate_element_on_live_page`)

---

## 1. Pre-Dispatch Live Target Checklist (§12)

Before dispatching any Playwright interaction (`click`, `type`, `select`):
1. **Task & Domain Constraints:** `BrowserActionValidator` verifies `observation_id`, `document_id`, `tab_id`, `browser_session_id`, `required_domains`, active autocomplete ownership, and field editability/role compatibility.
2. **Safety Generation Check:** Both `BrowserActionValidator` and `GenericBrowserEngine` / `BrowserTaskManager` / `ToolCallingLayer` / `BaseTool` verify `expected_safety_generation` against `SafetyController.authorize_dispatch()`. An observation + proposal captured before emergency stop + reset is deterministically rejected after reset (`stale_safety_generation`).
3. **Epoch & Native Ref Validation:** `resolve_native_aria_locator()` verifies the active `NativeSnapshotEpoch` generation, live URL stability, and `page.locator(f"aria-ref={native_ref}").count() == 1` directly on `page` (without `.first` guessing or blind retry on newer epochs).
4. **Actionability & Occlusion without `force=True`:** `revalidate_element_on_live_page()` checks live visibility, disabled state, readonly constraint, and `elementFromPoint` (including shadow-root traversal). Covered controls fail with `ELEMENT_OCCLUDED: covered by <blocker>` without forced clicks or coordinate downgrades.

---

## 2. Clarification vs. Confirmation & Multi-Tab / Coordinate Hygiene

- **Ambiguous Target Clarification (`S14`):** Competing ambiguous targets (e.g. duplicate `Delete` buttons across sections without goal disambiguation) produce `requires_user_confirmation=True` with explicit clarification reason (`Target clarification required: multiple matching controls found...`) rather than blindly clicking the first match.
- **Destructive / Payment Confirmation (`S15`):** Payment and uniquely targeted irreversible actions trigger explicit `CONFIRMATION_REQUIRED` user gating.
- **CSS Coordinate Separation (`S18`):** `capture_css_screenshot_with_metrics()` calls `page.screenshot(scale="css")` and attaches explicit `coordinate_space="css_viewport"`, `viewport_width`, `viewport_height`, and `device_scale_factor` so `1.5x` HiDPI screens remain 1:1 aligned with `[box=x,y,w,h]` CSS pixels and separate from Windows physical screen coordinates.
- **Tab Isolation (`S19`):** `tab_id` and `browser_session_id` mismatches fail closed (`TAB_MISMATCH`, `SESSION_OWNERSHIP_MISMATCH`), and tab lifecycle calls (`_switch_to_tab_impl`, `_create_tab_impl`) invalidate prior page snapshots.
