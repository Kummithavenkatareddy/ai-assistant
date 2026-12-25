# 02 — Playwright Native ARIA Adapter & Snapshot Ownership Report

**Module:** [playwright_aria_adapter.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/playwright_aria_adapter.py)  
**Feature Flag / Rollback:** `SAM_USE_PLAYWRIGHT_ARIA_REF` (`is_playwright_aria_ref_enabled()` in [settings.py](file:///c:/Users/kvred/projects/ai-assistant/config/settings.py), default `0`)

---

## 1. Compatibility Isolation Architecture

Playwright `1.62.0`'s internal AI snapshot & locator capabilities (`page.aria_snapshot(mode="ai", boxes=True)` and `page.locator("aria-ref=...")`) are strictly encapsulated inside `playwright_aria_adapter.py`:
- Models, `PlannerAgent`, `BrowserDecisionEngine`, `BrowserActionValidator`, and `TaskStateStore` NEVER see raw `aria-ref=eN` / `fKeN` selectors or Playwright YAML lines.
- All model-facing identifiers retain SAM's immutable per-observation naming convention (`obs_N_eK`).
- Toggling `SAM_USE_PLAYWRIGHT_ARIA_REF=0` immediately restores legacy DOM extraction and CSS/role/text locators without structural edits (`S24_FEATURE_FLAG_ROLLBACK` verified).

---

## 2. Authoritative Single Snapshot Owner & Cache Safety

Because any subsequent `page.aria_snapshot()` call in Playwright overwrites Playwright's internal reference map:
1. **`AuthoritativeAriaSnapshotRegistry`** (`playwright_aria_adapter.py`) acts as the sole authoritative owner keyed by `(browser_session_id, page_id)`.
2. Every capture allocates a monotonically increasing `snapshot_generation` and frozen `NativeAriaElementBinding` entries containing `(sam_element_id, native_ref, observation_id, snapshot_generation, browser_session_id, page_id, tab_id, frame_context, role, accessible_name, dom_attrs, bbox, fingerprint, safety_generation, document_id, dom_enrichment_status)`.
3. Diagnostic paths (`_extract_aria_outline_and_states` in [dom_analyzer.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/dom_analyzer.py)) are blocked from calling `page.aria_snapshot()` when `SAM_USE_PLAYWRIGHT_ARIA_REF=1`, preventing silent cache clobbering.
4. `invalidate_observation()` ([task_manager.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/task_manager.py)) and tab lifecycle transitions (`_switch_to_tab_impl`, `_create_tab_impl` in [controller.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/controller.py)) immediately invalidate prior epochs.
5. `resolve_native_aria_locator()` rejects superseded `snapshot_generation`, wrong `observation_id`, URL changes (`NAVIGATION_STALE_SNAPSHOT`), or missing IDs (`ELEMENT_NOT_IN_CURRENT_SNAPSHOT`) **even if a ref string like `e1` reappears in a newer snapshot**.
6. Reused post-action observations (`can_reuse_post`) preserve the underlying Playwright cache without re-capturing by calling `alias_reused_observation()`.

---

## 3. Empirical Playwright 1.62.0 Findings Fixed During Live Integration

1. **Cross-Navigation `f{k}e{N}` Prefixes:** Live Chrome fixtures revealed Playwright `1.62.0` may emit `[ref=f8e28]` even on a single-frame main document after earlier iframe navigations in the same `Page`. Treating non-main `f*` prefixes solely as strict child-frame filters broke DOM enrichment matching; `_associate_ax_to_dom` was refined to score frame affinity alongside exact CSS `[box=x,y,w,h]` geometry while passing `[ref=...]` directly to `page.locator("aria-ref=...")`.
2. **Shadow DOM Penetrated by Native `aria_snapshot`:** While Playwright's `aria_snapshot` surfaces Shadow DOM controls natively, `document.elementFromPoint(cx, cy)` inside revalidation returns the outer shadow host (`div#shadowHost`). Descending through `topEl.shadowRoot.elementFromPoint(cx, cy)` fixed false `ELEMENT_OCCLUDED` blocks on Shadow DOM elements while still detecting true overlaying modals cleanly.
