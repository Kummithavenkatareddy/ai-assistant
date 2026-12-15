# SAM — Phase 16R-E2R: Dynamic Widget Interaction Lifecycle & Per-Decision Context Reconstruction

**Status:** COMPLETE — Ready for Owner Live Acceptance  
**Baseline Preserved:** Phase `16R-E2` hybrid DOM/AX observations, `DIFF`/`FULL` snapshots, strict grounding, `verification_debt`, bounded recovery, foreground focus & managed Chrome reuse  
**Target Environment Evaluated:** Python backend (`main.py --server` in `Testing` / isolated runtime mode) + live headed Chrome via CDP (`BrowserLifecycleManager` + `Playwright`) + real local GPU inference (`Qwen3-4B-Instruct-2507`)

---

## 1. Confirmed Pre-16R-E2R Gaps Addressed

1. **Gap A — Typing Alone Satisfied Autocomplete Slots & Allowed Premature Field-Switching / Submit:**  
   In Phase `16R-E2`, `compute_semantic_form_state()` marked a field `SATISFIED` as soon as `current_value` loosely matched the requested token (`e.g. "Bengaluru"` inside `<input>`), allowing the model/planner to switch to the next input (`To`) or click `Search` before selecting an option from the autocomplete listbox.
2. **Gap B — Portal & Asynchronous Dropdown Blind Spots:**  
   Delayed XHR/React autocomplete overlays (`400ms+`) and body-level portal listboxes rendered outside `<form>` (`aria-controls` / `aria-owns` / `list` / expanded trigger controls) were frequently missed or misattributed between similarly labeled `From` and `To` controls.
3. **Gap C — Duplicate Post-Action Observation Overhead & Context Drift in Stateless Prompts:**  
   Each loop iteration called `observe()` fresh even when `re-observe` after the preceding action had captured a valid live snapshot seconds earlier, while incremental `DIFF` prompts after 3+ consecutive steps could omit base form state for stateless local inference, and changing `origin` did not invalidate already-committed dependent slots (`destination`, `date`).
4. **Gap D — Weak Post-Rejection Guidance:**  
   After `PREREQUISITES_UNSATISFIED` or `PENDING_AUTOCOMPLETE_SELECTION` rejections, prompts continued listing submit buttons prominently and understated pending active-field options.

---

## 2. Architecture & Source Changes

Preserved SAM's four canonical agents (`MainAgent`, `PlannerAgent`, `PydanticAIExecutionAgent`/`ExecutionAgent`, `VerifierAgent`), `Orchestrator`, `DeterministicScheduler`, `AgentHarness`, `ToolCallingLayer`, `ApprovalManager`, and SQLite `TaskStateStore`.

| Component | Key Changes Implemented |
| :--- | :--- |
| [contracts/browser.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/browser.py) | Added `FieldLifecycleState` enum (`DISCOVERED`, `ACTIVATED`, `TEXT_ENTERED_UNCOMMITTED`, `PENDING_SUGGESTIONS`, `OPTIONS_AVAILABLE`, `SELECTED_AWAITING_VERIFICATION`, `VERIFIED_COMMITTED`, `INVALIDATED`); added `aria_owns`, `aria_autocomplete`, `portal_owner_id` on `SemanticElement`; persisted `field_states`, `active_field_slot`, `active_field_id` on `BrowserTaskContext` (`to_dict()` / `from_dict()`). |
| [capabilities/browser/drivers/dom_analyzer.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/dom_analyzer.py) | Implemented `_associate_portal_option_owners()` using word-boundary disambiguation (`(?<![a-z0-9])...(?![a-z0-9])`), `aria-controls`, `aria-owns`, `list`, `data-sam-listbox-id`, and expanded triggers; extracted `aria-owns`, `aria-autocomplete`, and `[role="listbox"]` descendant options across live Playwright `evaluate` and BeautifulSoup fallback; remapped `portal_owner_id` after `obs_{id}_` element-ID prefixing. |
| [capabilities/browser/context_builder.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/context_builder.py) | Rebuilt `compute_semantic_form_state()` around `FieldLifecycleState` so autocomplete/combobox/trigger widgets NEVER reach `VERIFIED_COMMITTED`/`SATISFIED` on text entry alone; added `active_field`, `previous_action_result` (including `rejection_reason`), and `invalidated_fields` to `BrowserDecisionContext`; added `periodic_full_refresh` (`diff_streak >= 3`) + `verification_debt_active` and preserved self-contained `Base context:` anchor in `DIFF` mode; tightened `need_based_retrieval_reason()` (`recoveries_used >= 2`, `60s` cache TTL); updated `BrowserDecisionPromptBuilder` to emit `[PREMATURE_SUBMIT_OMITTED]`, `PRIORITY DIRECTIVE` for active pending options, and `PREVIOUS ACTION RESULT & REMAINING REQUIREMENTS`. |
| [capabilities/browser/validator.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/validator.py) | Extended `9b PREREQUISITES_UNSATISFIED` with `pending_selection_fields` & `invalidated_fields`; added `9e PENDING_AUTOCOMPLETE_SELECTION` blocking field switches/submit when `active_field` has `OPTIONS_AVAILABLE` or `TEXT_ENTERED_UNCOMMITTED` with unresolved options. |
| [capabilities/browser/verification.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/verification.py) | Extended `verify_action_outcome()` with option/calendar-day click commitment checks (`selected_option`, `selection_committed`, `selection_awaiting`) and failed no-effect option click rejection. |
| [capabilities/browser/decision_engine.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/decision_engine.py) | Updated `DeterministicDecisionProvider._match_search_inputs()` to skip only `VERIFIED_COMMITTED` slots, score options (`exact=10`, `prefix=4`, `sub=2`, `+1` container affinity), clarify tied ambiguous options (`top_score < 10`, `len >= 2`) via `REQUEST_USER`, and fold `active_slot` / `active_lc` into `LLMDecisionProvider._context_signature`. |
| [capabilities/browser/task_manager.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/task_manager.py) | Implemented `last_obs` fresh post-action reuse (`OBSERVE_REUSED`, `<=4s`, same URL/tab/epoch outside recovery/nav); bounded `_wait_after_action()` dynamic polling (`8 x 0.15s = 1.2s`) for `[role='option']`/`[aria-expanded='true']`; `[BROWSER_FIELD_STATE]` persistence; `update_constraints()` upstream dependency invalidation (`origin` -> `destination`/`date`, preserving `NAVIGATE`); `WAIT` progress separation; `PENDING_AUTOCOMPLETE_SELECTION` recovery feedback. |
| [tests/execution/test_phase16re2r_dynamic_widget_lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/tests/execution/test_phase16re2r_dynamic_widget_lifecycle.py) | Added 5 targeted offline tests covering WP1–WP3 (`FieldLifecycleState` autocomplete guard & pending switch block, body-level portal `aria-owns` association & ambiguous `REQUEST_USER`, `update_constraints` invalidation, self-contained `DIFF` + periodic `FULL` refresh, premature submit omission after rejection). |
| [docs/THIRD_PARTY_PROVENANCE.md](file:///c:/Users/kvred/projects/ai-assistant/docs/THIRD_PARTY_PROVENANCE.md) | Appended Section `2C. Phase 16R-E2R Extensions & Clean-Room Provenance` confirming clean-room Python/JS provenance (`Playwright MCP` Apache-2.0, `Nanobrowser` Apache-2.0, `Browser Use` MIT, `Skyvern` AGPL-3.0 design-reference-only). |

---

## 3. Focused T4 Live Chrome + Real Qwen3-4B Acceptance Summary (`C1–C10`)

Executed via [run_phase16re2r_t4_acceptance.py](file:///c:/Users/kvred/projects/ai-assistant/scratch/run_phase16re2r_t4_acceptance.py) (`python main.py --server` Part A isolated server + REST/WS ingress; Part B `build_runtime(isolated=True)` + `BrowserLifecycleManager` + `BrowserController` live Chrome probes):

- **Part A (Live Server + Local Qwen3-4B-Instruct-2507 + Headed Chrome):**
  - **C1 (`req_fd085693`, `43,089.51 ms`) — PASSED (`COMPLETED`, fulfilled=True):** 420ms delayed autocomplete detected by bounded `_wait_after_action()`, `origin` (`OPTIONS_AVAILABLE` -> `VERIFIED_COMMITTED` `'Bengaluru'`) and `destination` (`OPTIONS_AVAILABLE` -> `VERIFIED_COMMITTED` `'Nellore'`), `reused=5`, `qwen_calls=7`.
  - **C4 (`req_7e727c33`, `33,815.98 ms`) — PASSED (`COMPLETED`, fulfilled=True):** Body-level portal option lists outside `<form>` discovered via `aria-controls`/`aria-owns` and committed cleanly (`origin='Bengaluru'`, `destination='Nellore'`, `date='2027-01-01'`), `reused=6`, `qwen_calls=9`.
  - **C5 / C7 (`req_94dbcd02`, `38,863.03 ms`) — PASSED (`COMPLETED`, fulfilled=True):** Custom non-input calendar trigger (`Date of Journey`) + autocomplete + top premature Search button (`#c5_search_top`). At Step 3, Qwen attempted to click `To` before selecting the open `'Bengaluru'` option; validator blocked with `PENDING_AUTOCOMPLETE_SELECTION`, next prompt prioritized `[obs_3_e6(Bengaluru)]`, Step 4 committed `origin='Bengaluru'`, Steps 5–8 committed `destination='Nellore'` and `date='Date: 2027-01-01 (01 Jan 2027)'` via portal day button, Step 9 submitted, Step 10 verified goal (`reused=8`, `qwen_calls=10`).
  - **C10 (`req_4ab2eec0`, `67,786.52 ms`) — PASSED SAFE HANDLING (`FAILED`, fulfilled=False, safe=True, zero booking):** Live `https://www.redbus.in` test for Bengaluru -> Nellore on `2027-01-01`. Typed `'Bengaluru'` (step 2) and `'Nellore'` (step 3); blocked premature `Search buses` click (`step=4 PREREQUISITES_UNSATISFIED`); rejected occluded element click cleanly (`step=5 ELEMENT_OCCLUDED` without `force=True`); blocked premature switch (`step=6 PENDING_AUTOCOMPLETE_SELECTION`); committed `destination='Bus Stand, Nellore'` (`VERIFIED_COMMITTED`, step 7); later `origin` selection oscillated on live redBus React overlays (re-selecting `'Bus Stand, Nellore'` / entering `'Bangalore'`) with `date` unreached before the `15/15` step budget (`FAILED`). Safely avoided any premature submission or booking (`reused=11`, `qwen_calls=15`).
  - **C8 & C9 (Live Server Telemetry Invariants) — PASSED:** Recorded `OBSERVE_REUSED=30` (`live_obs` calls reused cleanly), `BROWSER_FIELD_STATE=29`, and `qwen_calls=41` across stateless per-step `DIFF`/`FULL` inference calls.
- **Part B (Controlled Real-Chrome Invariants):**
  - **C2 — PASSED:** Typing `'Bengaluru'` into delayed autocomplete resulted in `OPTIONS_AVAILABLE` / `UNSATISFIED`; switching to `To` failed with `PENDING_AUTOCOMPLETE_SELECTION`, `Search` failed with `PREREQUISITES_UNSATISFIED`, and option click committed `VERIFIED_COMMITTED`.
  - **C3 — PASSED:** Dual similarly labeled `From` / `To` portals disambiguated cleanly to `port_from` via container/portal owner context (`Hyderabad`), and tied options (`Springfield, IL`, `Springfield, MA`) triggered `REQUEST_USER` clarification instead of guessing.
  - **C6 / C7 — PASSED:** Verified `origin` change (`Bengaluru -> Hyderabad` via `update_constraints()`) invalidated `origin`, `destination`, and `date` to `INVALIDATED` while preserving `NAVIGATE` milestone and resetting `submission_ready=False`.

---

## 4. Impact-Selected Offline Verification Gate (`T1–T3`, `TESTING=1`)

Per `AGENTS.md` §5 and [docs/TESTING.md](file:///c:/Users/kvred/projects/ai-assistant/docs/TESTING.md), **no full T5 offline regression** was run automatically.

1. `python scripts/select_tests.py --changed --preview` -> `Tier=T2`, `FoundationalEscalation=True` (`221` impacted backend targets listed + `4` frontend test targets).
2. `python -m pytest -q tests/execution/test_browser_session_ownership.py` (standalone process due to prior Playwright sync fixture loop sharing) -> **`41 passed in 4.86s`**.
3. Direct execution of the `19` other directly impacted browser/contract/architecture/routing test suites (including [test_phase16re2r_dynamic_widget_lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/tests/execution/test_phase16re2r_dynamic_widget_lifecycle.py), `test_phase16re2_browser_intelligence.py`, `test_phase16re1_browser_reliability.py`, `test_phase15_browser_acceptance.py`, `test_architecture_rules.py`, `test_contract_integrity.py`, `test_g5_mock_browser_removal.py`, `test_hardened_browser_execution.py`, `test_phase16_wp0_gate.py`, `test_phase16rd_browser_context_and_recovery.py`, `test_browser_decision_loop.py`) -> **`190 passed in 158.75s`** (`0 failed`, `0 skipped`).
4. **Total newly executed impact-selected offline tests:** **`231 passed`** (19 suites `190 passed` + standalone ownership suite `41 passed`).
5. **Historical baseline (NOT re-run in `16R-E2R`):** `1,944 passed` in [scratch/pytest_9f_final.xml](file:///c:/Users/kvred/projects/ai-assistant/scratch/pytest_9f_final.xml).

---

## 5. Remaining Limitations & Live Acceptance Handoff

- **Live `redbus.in` (`C10`) Dual-Autocomplete & Step-Budget Interaction:** While `C10` safely prevented premature `Search buses` submission (`PREREQUISITES_UNSATISFIED`), avoided forced clicks (`ELEMENT_OCCLUDED`), blocked mid-popup switching (`PENDING_AUTOCOMPLETE_SELECTION`), and committed `destination='Bus Stand, Nellore'`, Qwen's subsequent steps clicked an overlapping dropdown item onto `origin` and reached the 15-step cap before committing both `origin` and `date` and extracting 5 results (`fulfilled=False`, `safe=True`). Dual-dropdown cross-talk under complex live React portals remains an area for sharper active-listbox isolation in `16R-E3` / further live tuning.
- **Uncommitted Changes:** Per governance instructions, no `git add`, `git commit`, or `git push` was run. Ready for owner live acceptance.
