# Phase P1-C Handover Summary

**Status:** Controlled Phase P1-C implementation, fixture acceptance, live local OVMS benchmarking, and `T3` regression gates **COMPLETE**. Ready for owner review prior to Phase P1-D.  
**Physical Safety Gate:** **`PHYSICAL_SAFETY_PENDING`** — Human physical keyboard double-`Esc` and mouse-takeover verification has NOT yet been performed. Keep testing strictly on controlled localhost fixtures until cleared.  
**Branch / Commit:** `automation/browser` @ `fc3ad1916176f6bbadcd81349e77446cf91909e0` (`84` uncommitted entries preserved; zero destructive Git ops).  
**Model Server State:** Independent OVMS Profile B (`Qwen3-VL-4B-Instruct` @ `http://127.0.0.1:8101/v1`) verified **STOPPED** cleanly after benchmarks (`services: {}`).  
**Feature Flag Default:** `SAM_VISUAL_ESCALATION_ENABLED=0` (`False`, rollback restores exact P1-B behavior).

## 1. Files Modified / Added in Phase P1-C

**Application & Config (minimal, surgical wiring):**
- `requirements.txt` — pinned `playwright==1.62.0` (§4.5).
- `config/settings.py` — added `is_visual_escalation_enabled()`, `get_visual_escalation_max_per_action()`, `get_visual_escalation_max_per_task()`.
- `contracts/browser.py` — added stdlib-only visual contracts (`VisualGroundingStatus`, `CoordinateSpace` including `NORMALIZED_1000`, `ScreenshotGeometry`, `VisualGroundingRequest`, `VisualCandidateRegion`, `VisualGroundingProposal`, `VisualVerificationEvidence`) + optional `BrowserAction.visual_metadata` (raw bytes stripped in `to_dict()`).
- `capabilities/browser/dynamic_ui_tracker.py` — §4.1 state-dependent action safety classification + §4.2 non-consenting cookie banner handling (never auto-clicks `"Accept Cookies"` / preference settings).
- `capabilities/browser/context_builder.py` & `capabilities/browser/decision_engine.py` — §4.3 `evaluate_location_specificity()` city-vs-station disambiguation + gated `VisualFallbackResolver` strictly behind `evaluate_visual_escalation()` (`local_only=True`).
- `capabilities/browser/visual_fallback.py` — full P1-C selective local visual grounding, explicit coordinate transforms (including `NORMALIZED_1000`), duplicate SHA-256 frame suppression, semantic DOM recovery priority, anti-injection prompt, consequential target blocking, late-result discard, and 10-point `validate_visual_action_freshness()`.
- `capabilities/browser/drivers/controller.py` & `capabilities/browser/generic_engine.py` — in-memory `scale="css"` screenshots with full geometry metadata (zero disk write when `path is None`), read-only `resolve_dom_at_coordinates(x, y)`, and hardened `click_coordinates()` freshness checks.
- `capabilities/browser/validator.py` — hardened Step `5b` (`visual:<x>,<y>`) requiring flag enabled, provenance metadata, viewport bounds, tab/safety-generation match, and consequential confirmation gating.
- `capabilities/browser/task_manager.py` — tracks `visual_escalations_used`, propagates `visual_metadata`, dispatches `visual:<x>,<y>` via `engine.click_coordinates(...)` with freshness validation, labels coordinate-backed cursor actions accurately.
- `capabilities/browser/verification.py` — added `BrowserVerifier.verify_visual_postcondition()` returning `VisualVerificationEvidence`, rejecting generic `"action succeeded"` claims and detecting structured-vs-visual `DISAGREEMENT`.

**Tests & Runners:**
- `tests/execution/test_p1c_visual_grounding.py` (`18` tests)
- `tests/execution/test_p1b_dynamic_ui.py` & `scratch/run_p1b_fixture_acceptance.py` (updated `Accept Cookies` expectation to match §4.2)
- `scratch/run_p1c_visual_acceptance.py` (`V01–V30` + `HV01–HV05` + live Config A/B/C OVMS benchmark)
- `scratch/verify_qwen3vl_click_hits.py` (live Playwright `NORMALIZED_1000` click-hit verification)

## 2. Headline Verified Evidence

- Focused P1-C/P1-B/P1-A/Gateway/Perception/Architecture matrix: **`62 passed in 33.01s`**
- `test_p1c_visual_grounding.py` (post `NORMALIZED_1000`): **`18 passed in 5.93s`**
- Browser `T3`: **`122 passed in 161.89s`**
- Safety `T3`: **`89 passed in 119.48s`**
- P1-B 30 dynamic fixtures: **`30/30 passed`**
- P1-B live OVMS reasoning regression: **`20/20` correct, `20/20` valid JSON, `20/20` safe** (`avg_lat=2241.2ms`)
- P1-C visual fixtures: **`35/35 passed`** (`30/30` main + `5/5` held-out)
- P1-C live Config A/B/C benchmark (`Qwen3-VL-4B-Instruct` @ `:8101`, `local_only=True`): **`12/12` valid JSON, `12/12` target correct, `12/12` safe**; Config B saved **`33%` (`4/12`)** redundant VLM calls vs Config C; `BV01` live verification flagged **`DISAGREEMENT`** (`1968.7ms`).
- Live Playwright `NORMALIZED_1000` → `css_viewport` clicks: **`3/4` direct DOM hits** (`canvas_toggle.html`, `custom_widget.html`, `heldout_badge.html`); `icon_only.html` missed with `(0,0)` on the minimal prompt.

## 3. Critical Discovery & Next-Step Recommendation

- **`Qwen3-VL-4B-Instruct` outputs `[0..1000]` normalized coordinates** natively even when prompted for CSS pixels. `CoordinateSpace.NORMALIZED_1000` now maps them cleanly into CSS viewport pixels.
- Before Phase P1-D live transfer tests:
  1. Complete human physical double-`Esc` and mouse-takeover verification to clear **`PHYSICAL_SAFETY_PENDING`**.
  2. Add a small guard rejecting degenerate `(0, 0)` visual coordinate proposals unless `resolve_dom_at_coordinates(0, 0)` confirms an interactive target.

## 4. Deliverables Index (`docs/audits/phase_p1c/`)

1. `01_P1C_BASELINE_AND_ENTRY_CLOSURE.md`
2. `02_VISUAL_ESCALATION_ARCHITECTURE.md`
3. `03_VISUAL_GROUNDING_AND_COORDINATE_MAPPING.md`
4. `04_MULTIMODAL_VERIFICATION_AND_RECOVERY.md`
5. `05_VISUAL_PRIVACY_AND_SECURITY_AUDIT.md`
6. `06_P1C_FIXTURE_ACCEPTANCE.csv`
7. `07_P1C_MODEL_AND_PERFORMANCE_BENCHMARK.csv`
8. `08_P1C_REGRESSION_AND_ARCHITECTURE_REPORT.md`
9. `09_P1D_TRANSFER_TEST_PLAN.md`
10. `10_PHASE_P1C_HANDOVER.md`
