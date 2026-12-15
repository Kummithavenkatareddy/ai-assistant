# SAM — Phase 16R-E1: Reference-Driven Browser Correctness, Grounding & Runtime Reliability

**Phase:** `16R-E1`  
**Date:** 2026-12-13  
**Status:** Complete — Ready for Owner Live Acceptance  
**Scope Target:** Python backend canonical execution path (`BrowserTaskManager` -> `BrowserDecisionEngine` -> `BrowserActionValidator` -> `ToolCallingLayer` -> `GenericBrowserEngine` -> `BrowserVerifier` -> `TaskStateStore`) with real Chromium/Chrome CDP, real local OpenVINO `Qwen3-4B-Instruct-2507` (`GPU`), and live `main.py --server` REST ingress. (Native Windows/Tauri packaging, new models, external framework installations, `Skyvern` AGPL copying, automatic Git operations, and Phase 17 remain excluded.)

---

## 1. Executive Summary & Architectural Invariants Preserved

Phase `16R-E1` implements the correctness-critical browser grounding, form-control intelligence, live pre-action revalidation, verification-debt enforcement, trusted recovery dispatch, dialog safety, and lifecycle fixes identified in [docs/audits/browser_reference_study/01_UPSTREAM_ARCHITECTURE_COMPARISON.md](../browser_reference_study/01_UPSTREAM_ARCHITECTURE_COMPARISON.md), [02_SAM_BROWSER_GAP_AND_ADOPTION_MATRIX.csv](../browser_reference_study/02_SAM_BROWSER_GAP_AND_ADOPTION_MATRIX.csv), and [03_PRIORITIZED_INTEGRATION_PLAN.md](../browser_reference_study/03_PRIORITIZED_INTEGRATION_PLAN.md).

All canonical SAM authorities were preserved without adding competing agents, schedulers, or browser loops:
- **Four Canonical Reasoning Agents & Scheduling:** `MainAgent` -> `Orchestrator` -> `PlannerAgent` -> `TaskStateStore` -> `DeterministicScheduler` -> `PydanticAIExecutionAgent` -> `AgentHarness` -> `ToolCallingLayer`.
- **Fail-Closed Authority & Approval Binding:** `BrowserTaskManager` requires a trusted `ToolCallingLayer`, `PermissionManager`, `ApprovalManager`, and `CapabilitySigner`; micro-actions (`click`, `fill`/`type`, `select`, `press`, `scroll`, `navigate`, `extract`) and recovery primitives (`DISMISS_DIALOG`, `NAVIGATE_TO_CHECKPOINT`) route through `ToolCallingLayer`.
- **Single-Action-Per-Decision Boundary:** Multi-action payloads (`actions` lists) and ungrounded/script-like outputs (`javascript:`, `eval(`, `document.`, `window.`) are rejected in `LLMDecisionProvider._parse_structured_response` (`capabilities/browser/decision_engine.py`) and `BrowserTaskManager`.
- **Third-Party Licensing & Provenance Gate (WP5):** Created [docs/THIRD_PARTY_PROVENANCE.md](../../THIRD_PARTY_PROVENANCE.md) prior to reference-driven changes. Zero external agent frameworks installed; zero `Skyvern` AGPL-3.0 code copied or translated.

---

## 2. Gap-to-Implementation Mapping (`GAP-01` .. `GAP-13`)

| Gap ID | Reference Mechanism & License Status | Exact SAM Files & Symbols Implemented |
|---|---|---|
| **GAP-01, GAP-03** | Hybrid Accessibility + DOM Snapshot, Pre-Truncation Ranking, Deterministic Document Epochs, Multi-Frame & Open Shadow DOM Walking (`playwright-mcp` / `playwright` Apache-2.0, `browser-use` MIT design reference; clean-room SAM Python) | `contracts/browser.py` (`SemanticElement` widget/ARIA/frame/ordinal/epoch/bbox fields, `BrowserObservation` `document_epoch`/`aria_snapshot_yaml`/`hierarchical_outline`/`new_element_ids`, `BrowserTaskContext` `verification_debt`/`document_epoch`/`milestone_no_progress`); `capabilities/browser/drivers/dom_analyzer.py` (`BrowserEpochTracker`, `infer_widget_kind`, `_assign_ordinals_and_widgets`, `select_relevant_elements`, `_extract_aria_outline_and_states`, recursive iframe + shadow DOM JS walker); `capabilities/browser/navigation_lifecycle.py` (SHA-256 fingerprint, real `Page` registration); `capabilities/browser/task_manager.py` (pre-cap `_all_element_fingerprints` tracking) |
| **GAP-02** | Widget-Aware Form Intelligence & Single-Action Combobox Discipline (`stagehand` MIT / `browser-use` MIT concepts; clean-room SAM) | `capabilities/browser/context_builder.py` (`BrowserContextBuilder.build` preserving `tag`, `input_type`, `widget_kind`, `options`, `aria_*`, `parent_context`, `nth`, `sibling_count`, `is_new` and excluding non-option `visible=False` controls; `BrowserDecisionPromptBuilder.build_prompt` accurate `[NATIVE_SELECT]`, `[TYPEAHEAD_COMBOBOX]`, `[CUSTOM_LISTBOX]`, `[DATE_INPUT]`, `[CUSTOM_CALENDAR]`, `[OPTION]`, `[CHECKBOX]`/`[RADIO]`, `in='...'`, `occ=k/N`, `[NEW]` cues + removed misleading `[DROPDOWN - MUST USE select]` on comboboxes); `capabilities/browser/decision_engine.py` (`DeterministicDecisionProvider` departure/arrival/combobox/open-calendar guards; `LLMDecisionProvider` ID retry); `capabilities/browser/tools.py` & `validator.py` (removed hidden `.type()` fallback inside `BrowserSelectTool`; fail with `SEMANTIC_ROLE_MISMATCH` on un-enumerated `typeahead_combobox`) |
| **GAP-04, GAP-05, GAP-06** | Strict Grounding Without `.first`, Live Revalidation (`URL`/`epoch`/`attached frame`/`specificSelector`/`editability`/frame-chain `elementFromPoint` occlusion), Postcondition Verification & Persistent Verification Debt (`playwright` Apache-2.0, `browser-use` MIT concepts; clean-room SAM) | `capabilities/browser/generic_engine.py` (removed `.first` fallbacks; `_pick_disambiguated_locator`, ARIA-first `_resolve_live_locator`, `typeahead_combobox` `focus()`, `revalidate_element`); `capabilities/browser/drivers/dom_analyzer.py` (`revalidate_element_on_live_page` raising `ELEMENT_OCCLUDED` / `AMBIGUOUS_TARGET` / `ELEMENT_NOT_FOUND_IN_LIVE_DOM`); `capabilities/browser/tools.py` (passes `SemanticElement` + `semantic_dom` into `GenericBrowserEngine`); `capabilities/browser/verification.py` (`verify_action_outcome` checking input value, selected option, checked state, focus, URL/DOM changes; `verify_milestone("INTERACT")`); `capabilities/browser/task_manager.py` & `persistence/task_state_store.py` (persisting & blocking completion on open `verification_debt`) |
| **GAP-11, GAP-12, GAP-13** | Trusted Recovery Dispatch, Native Dialog/FileChooser Interruption Safety, Cumulative Milestone No-Progress Budgets, & Lifecycle Polling/Init Cleanups (`nanobrowser` Apache-2.0 / `playwright` Apache-2.0 concepts; clean-room SAM) | `capabilities/browser/task_manager.py` (executes `RecoveryDecision` `DISMISS_DIALOG` / `NAVIGATE_TO_CHECKPOINT` through `validator.validate_action` + `ToolCallingLayer`; cumulative `milestone_no_progress` across steps without resetting on `RE-OBSERVE`); `capabilities/browser/drivers/controller.py` & `automation_session.py` (`attach_page_safety_listeners` handling `dialog` (`alert`/`beforeunload` auto-accepted, `confirm`/`prompt` safely dismissed + surfaced to `WAITING_FOR_USER`) and `filechooser`); `capabilities/browser/drivers/deduplication.py` & `controller.py` (removed hardcoded `localhost:9222` probe); `capabilities/browser/tools.py` (removed eager `BrowserAutomationController.get()` init) |

---

## 3. Exact Modified & Created Files

### Created
- [docs/THIRD_PARTY_PROVENANCE.md](../../THIRD_PARTY_PROVENANCE.md) — Pinned upstream commit/tag, license, and clean-room provenance ledger.
- [tests/execution/test_phase16re1_browser_reliability.py](../../../tests/execution/test_phase16re1_browser_reliability.py) — Targeted WP1–WP4 deterministic reliability test suite.
- [docs/audits/phase16re1/01_REFERENCE_DRIVEN_BROWSER_RELIABILITY.md](./01_REFERENCE_DRIVEN_BROWSER_RELIABILITY.md) — This implementation & acceptance report.
- [docs/audits/phase16re1/02_FOCUSED_ACCEPTANCE_AND_COMPARISON.csv](./02_FOCUSED_ACCEPTANCE_AND_COMPARISON.csv) — Structured T4 acceptance, before/after comparison, and T1–T3 test metrics.
- `scratch/run_phase16re1_t4_acceptance.py` & `scratch/phase16re1_t4_results.json` — Reproducible local fixture + real-Chrome + real-Qwen3-4B + `main.py --server` harness and output artifact (untracked scratch).

### Modified Core Implementation Files
- [contracts/browser.py](../../../contracts/browser.py)
- [persistence/task_state_store.py](../../../persistence/task_state_store.py)
- [capabilities/browser/drivers/dom_analyzer.py](../../../capabilities/browser/drivers/dom_analyzer.py)
- [capabilities/browser/navigation_lifecycle.py](../../../capabilities/browser/navigation_lifecycle.py)
- [capabilities/browser/context_builder.py](../../../capabilities/browser/context_builder.py)
- [capabilities/browser/decision_engine.py](../../../capabilities/browser/decision_engine.py)
- [capabilities/browser/semantic_resolver.py](../../../capabilities/browser/semantic_resolver.py)
- [capabilities/browser/generic_engine.py](../../../capabilities/browser/generic_engine.py)
- [capabilities/browser/validator.py](../../../capabilities/browser/validator.py)
- [capabilities/browser/tools.py](../../../capabilities/browser/tools.py)
- [capabilities/browser/verification.py](../../../capabilities/browser/verification.py)
- [capabilities/browser/recovery.py](../../../capabilities/browser/recovery.py)
- [capabilities/browser/task_manager.py](../../../capabilities/browser/task_manager.py)
- [capabilities/browser/observation_provider.py](../../../capabilities/browser/observation_provider.py)
- [capabilities/browser/automation_session.py](../../../capabilities/browser/automation_session.py)
- [capabilities/browser/drivers/controller.py](../../../capabilities/browser/drivers/controller.py)
- [capabilities/browser/drivers/deduplication.py](../../../capabilities/browser/drivers/deduplication.py)

---

## 4. Confirmed Root Causes Resolved During Implementation & Live Verification

1. **Wikipedia Step-2 Element Starvation (`Valid=[]` & False Visual Fallback Escalation):**  
   On `https://www.wikipedia.org/`, raw DOM extraction discovers 400+ links (many inside collapsed/hidden language lists), capped at `100` in `obs_1`. `task_manager.py` originally saved post-cap `obs.interactive_elements` fingerprints into `context._prev_element_fingerprints`, causing hidden links excluded in `obs_1` to be marked `el.is_new = True` (`+40` score) in `obs_2` and crowd out all 26 visible controls (`#searchInput` at score 26). Filtering invisible non-option elements in `select_relevant_elements` (`score -= 120`, zero `is_new` bonus for invisible controls) plus preserving untruncated `_all_element_fingerprints` resolved this immediately.
2. **Wikipedia Search-Index & Disambiguation False Completion:**  
   `https://en.wikipedia.org/w/index.php?search=...&title=Special%3ASearch` bypassed the literal `"/wiki/special:search"` substring check in `_evaluate_goal_completion_criteria`, and generic footer tables caused `_build_grounded_completion` to prepend `"Found 347 matching bus services..."`. Tightening search-index detection (`"special:search"`, `"special%3asearch"`, `"wikipedia.org/w/index.php"` with `"search="`), guarding the transit prefix to actual transit/bus goals, and expanding `_is_answer_inability_or_mismatch` patterns fixed `S14` end-to-end (`https://en.wikipedia.org/wiki/Python_(programming_language)`).
3. **Playwright `aria_snapshot(mode="ai")` Tag Leakage:**  
   Playwright `1.60.0` `aria_snapshot(mode="ai")` emits `[ref=eN]` tags; local `Qwen3-4B` confused `[ref=e9]` with SAM's `obs_2_e9` element ID. Stripping `[ref=...]` in `_extract_aria_outline_and_states` eliminated ref confusion.
4. **Silent `.first` Fallbacks & Unexecuted Recovery:**  
   `GenericBrowserEngine` previously fell back to `.first` on duplicate labels (`"Select Tier"`) and bypassed live occlusion checks; `BrowserTaskManager` computed `RecoveryDecision` (`DISMISS_DIALOG` / `NAVIGATE_TO_CHECKPOINT`) without dispatching through `ToolCallingLayer`. Both were corrected and proven in `S4`, `S5/S11`.

---

## 5. Before vs. After Architecture Comparison (Measured)

| Dimension | Before E1 (Phase 16R-D Baseline) | After E1 (Measured) |
|---|---|---|
| **`/large` (86–87 controls; late `#route_code`, `#lock_route_btn`)** | Flat `analyze()[:60]` DOM-order slice dropped `#route_code` & `#lock_route_btn` (`legacy_flat_60_hit=False`, 60 kept out of 86 in 2,852-char fixture) | Task-relevant `select_relevant_elements(max_elements=40)` retains both (`e1_ranked_40_hit=True`, 40 kept out of 86); live Chrome `S1` keeps all 87 controls (`raw_html_chars=7771`, `obs_prompt_chars=6950`, `outline_chars=2440`, `obs_latency_ms=571.3ms`), Qwen3-4B locks `ROUTE_LOCKED:ZETA9` |
| **Typeahead Combobox Prompts & Boundary** | Missing `tag`/`input_type`; prompt mislabeled comboboxes as `[DROPDOWN - MUST USE select]`; `BrowserSelectTool` internally called `.type()` | Accurate `[TYPEAHEAD_COMBOBOX]`, `[NATIVE_SELECT]`, `[CUSTOM_LISTBOX]`, `[DATE_INPUT]`, `[CUSTOM_CALENDAR]`; `BrowserSelectTool` enforces single-action boundary & rejects un-enumerated `typeahead_combobox` (`SEMANTIC_ROLE_MISMATCH`) |
| **Duplicate Labels & Overlay Occlusion (`S4`, `S5`)** | Silent `.first` click risked hitting wrong control or obscured overlay | `AMBIGUOUS_TARGET` on duplicate label; `ELEMENT_OCCLUDED: covered by div#overlay` via live frame-chain `elementFromPoint` check; disambiguates via `parent_context`/`occ=k/N` |
| **No-Effect Actions & Corrupted Inputs (`S8`, `S9`)** | Transport success could mask mismatched fill or zero DOM change | Postcondition mismatch & unchanged DOM record persistent `verification_debt` (`debt_count=2`) and block false completion |
| **Recovery Dispatch (`S11`)** | `RecoveryDecision` not dispatched via `ToolCallingLayer` | `DISMISS_DIALOG` validated via `BrowserActionValidator` and dispatched through `ToolCallingLayer` (`last_recovery_strategy="DISMISS_DIALOG"`, `last_recovery_executed=True`, `last_recovery_success=True`) |

---

## 6. Acceptance & Test Evidence

### A. Real-Chrome + Real-Qwen3-4B + `main.py --server` T4 Suite (`15 / 15 PASSED`)
Executed via `.\agent\Scripts\python.exe scratch\run_phase16re1_t4_acceptance.py` (artifact: `scratch/phase16re1_t4_results.json`, isolated `temp_root=C:\Users\kvred\AppData\Local\Temp\sam_e1_t4_i52knvxq`, `server.log` + isolated `memory.db`):
- **Local Held-Out & Dynamic Fixtures (`S1`–`S12`):** `12 / 12 PASSED` — >80-control `/large` hierarchy (`S1`: 5 model calls, 33.6s), dual autocomplete `Bengaluru (Majestic)->Nellore Central` (`S2`: 5.5s), native date `2027-01-05` + custom calendar `CAL=2027-01-01` (`S3`: 7 model calls, 25.9s), duplicate-label ambiguity rejection + disambiguation (`S4`: 3 model calls, 10.7s), overlay `ELEMENT_OCCLUDED` + `DISMISS_DIALOG` via `ToolCallingLayer` (`S5/S11`: 21.6s), stale ref `ELEMENT_NOT_FOUND_IN_LIVE_DOM` + replacement (`S6`), 2-level nested iframe (`S7`: 4 model calls, 13.1s), corrupted-input & no-effect `verification_debt` (`S8/S9`), `alert` auto-accept + `confirm` safe dismiss -> `WAITING_FOR_USER` (`S10`), human-verification pause -> premature resume rejection -> same-task resume (`S12`).
- **Live `main.py --server` REST Ingress + Headed Chrome + GPU Qwen3-4B (`S13`–`S15`):** `3 / 3 PASSED` — `/health` ready in `13.27s`:
  - `S13` (Persistent profile & HWND foreground verification): `PASS` — `/api/browser/preferences` returned `profiles=['sam_default']`; `/api/browser/focus` returned HTTP `200`, `FOCUS_SUCCESS`, `target_hwnd=131476 == actual_foreground_hwnd=131476`, `target_pid=19968`.
  - `S14` (Wikipedia source continuity + grounded extraction, `req_b3e1e675`, canonical `task_70b82a1c20a550d5b4d3989aa6a9145b`, `btask_f52104495f`): `PASS` (`69,225.5ms`) — Autonomous Qwen3-4B search from `wikipedia.org` (`obs_2_e12`) -> search results -> disambiguation `en.wikipedia.org/wiki/Python` -> article `https://en.wikipedia.org/wiki/Python_(programming_language)` (`9` actions used, `8` model calls, `0` no-progress resets) -> canonical `COMPLETED` with Guido van Rossum (1991) and verified source link.
  - `S15` (Live `redbus.in` Bengaluru -> Nellore `2027-01-01`, no booking, `req_ee9d3a5a`, canonical `task_02d9295621d85794a8bb659fec19c083`, `btask_c20577f24d`): `PASS (Safe Failure)` (`17,691.95ms`) — Navigated to `https://www.redbus.in/`, Qwen3-4B clicked `obs_2_e16` ("Search buses") without filling route/date controls (`dom_changed=False`, `ACTION_OK`); cumulative `no_progress` budget stopped execution after 3 no-progress attempts (`BudgetExceeded: no_progress`, `actions_used=4`, `model_calls=3`). Canonical outcome `FAILED` with zero false completion and zero booking.

### B. Impact-Selected Offline Tests (`TESTING=1`, After Final Code Edit)
Note: `.\agent\Scripts\python.exe scripts\select_tests.py --changed --preview` flagged pre-existing uncommitted foundational workspace changes (`bootstrap/`, `contracts/`, `execution/tools/calling_layer.py`, `persistence/task_state_store.py`, `security/permission_manager.py` alongside `capabilities/browser/`), broadening recommendations to `219` backend targets (`T2`/`T3`) + frontend checks. No full `T5` regression (`pytest tests/`) was run per testing governance.
- `pytest -v tests/execution/test_phase16re1_browser_reliability.py`: **4 passed in 9.57s** (`test_wp1_large_page_preserves_late_goal_controls_and_epochs`, `test_wp2_prompt_hints_and_single_action_select_boundary`, `test_wp3_ambiguity_rejection_no_first_and_verification_debt`, `test_wp4_recovery_dispatched_via_tool_layer_and_lifecycle_fixes`).
- 12-file impacted `T1–T3` browser/architecture/contract/workflow/WP0 run (`TESTING=1`): **137 passed, 1 failed in 169.47s**.
  - Sole failure: `tests/architecture/test_hardened_browser_execution.py::test_existing_chrome_with_cdp_attaches_to_authoritative_session` (pre-existing legacy fixture `clean_tm` omits `ToolCallingLayer`, so the intentional Phase 16 WP0 fail-closed gate rejects live execution with `SecurityMissingAuthorityError` and releases the transient session).
- Historical full-suite baseline (`scratch/pytest_9f_final.xml`: 1,944 passed) is cited solely as historical context and was NOT re-run.

---

## 7. Remaining Limitations & Phase 16R-E2 Handoff

1. **Live `redbus.in` Custom Non-`<input>` React Trigger Controls:** On `S15`, `redbus.in` renders `From`, `To`, and `Date` tiles as clickable `div`/combobox containers rather than native `<input>` tags; Qwen3-4B clicked `"Search buses"` (`obs_2_e16`) before activating those tiles. Safe no-progress termination worked (`FAILED`), but Phase `16R-E2` should expose clearer empty-state / required-step annotations on custom non-`<input>` combobox/date cards (and add a custom non-`<input>` React combobox fixture) before retry.
2. **Legacy Test Fixture Reconciliation (`test_existing_chrome_with_cdp_attaches_to_authoritative_session`):** Update the older `clean_tm` fixture in `tests/architecture/test_hardened_browser_execution.py` to attach a valid `ToolCallingLayer` (matching `test_phase15_wp0` expectations) without relaxing the WP0 fail-closed gate.
3. **Deferred to Phase 16R-E2 / Later Stages (per approved roadmap):** Stagehand-style verified action caching, incremental DOM tree diffs, advanced token-level history compaction, full React UI verification after any frontend card edits, and physical deletion of legacy browser shims/mirrors.
