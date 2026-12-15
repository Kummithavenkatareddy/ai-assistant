# Phase 16R-E2 — Reference-Driven Browser Intelligence, Context Engineering & Adaptive Progress

**Date:** December 14, 2026  
**Scope:** Closure of `16R-E1` owner-trace defects (`Dec 13 18:16:27–18:27:36`, `req_08f8052b`, `req_67261c3b`, `req_d34c23d7`, `req_69abbcc3`, `req_b8445bea`, `req_cef76128`) and Phase `16R-E2` WP0–WP8 implementation/acceptance on the Python backend + Playwright Chrome + local GPU `Qwen3-4B-Instruct-2507`.  
**Architecture Preserved:** Canonical 4 agents (`MainAgent`, `PlannerAgent`, `PydanticAIExecutionAgent`, `VerifierAgent`), `Orchestrator`, `DeterministicScheduler`, `AgentHarness`, `ToolCallingLayer`, `ApprovalManager`, SQLite `TaskStateStore`. Zero competing agent loops, schedulers, or AGPL code copying. Native Tauri/Windows packaging remains deferred.

---

## 1. Confirmed Root Causes & Code Fixes (WP0–WP7)

### WP0 — Close 16R-E1 Correctness Gaps
- **`clean_tm` / `ToolCallingLayer` Fail-Closed Alignment (`tests/architecture/test_hardened_browser_execution.py`):** Reconciled `_attach_trusted_tcl` fixture wiring so CDP attachment tests exercise the production `ToolCallingLayer` boundary without bypassing fail-closed checks.
- **`beforeunload` Unsaved-Work Preservation & Domain Prefix Integrity:**
  - `capabilities/browser/drivers/controller.py` (`attach_page_safety_listeners`, lines 127–141): Changed `beforeunload` dialog default from `accept()` to `dismiss()` unless `_sam_authorized_dialog_action == "accept"`, recording `resolution="dismissed_preserve_unsaved"` and `requires_user=True` (verified by `test_wp0_beforeunload_dismiss_preserves_unsaved_work`).
  - `capabilities/browser/task_manager.py`: Replaced `domain.lstrip("www.")` character-stripping bug with anchored regex `re.sub(r"^www\.", "", domain)`.

### WP1 — Contextual Goal Resolution & Deterministic Rolling-Horizon Planning
- **Dec 13 Failure (`req_67261c3b` & `req_d34c23d7`):** `"Explain Python's design philosophy from the same Wikipedia article in three points"` failed `PlannerAgent` with `OfflinePlanningError` after a cloud planning timeout, unlike `"From that same article..."` (`req_08f8052b`), because contextual article resolution was sensitive to mid-sentence clause position and fell through to cloud planning.
- **Fixes Applied:**
  - `agents/main_agent.py`, `interaction/input_pipeline.py`, `orchestration/orchestrator.py`, `orchestration/planning/planner.py`, `capabilities/browser/url_normalizer.py`: Resolved open-page contextual references regardless of clause position, propagated `original_request`, `required_domains`, and `step_timeout_s=180.0` cleanly, and routed verified contextual extraction through deterministic rolling-horizon planning instead of requiring cloud planner availability.

### WP2 — Semantic Form-State Intelligence & Clickable Non-Input Controls
- **Dec 13 & Early T4 Failures (`req_69abbcc3`):** Clicked `Search buses` repeatedly without filling `Origin`, `Destination`, or `Date`; on React popovers with `div[role="button"]` triggers, local models repeatedly re-clicked open triggers or tried typing into non-input buttons.
- **Fixes Applied:**
  - `capabilities/browser/drivers/dom_analyzer.py`: Classifies non-input React triggers (`clickable_trigger`), popups, calendars, and typeahead comboboxes cleanly.
  - `capabilities/browser/context_builder.py`: Added `compute_semantic_form_state()` tracking per-slot status (`SATISFIED`, `UNSATISFIED`, `UNRESOLVED`), suppressing `clickable_trigger` targets once `aria_expanded=True` reveals popup controls (`[OPEN_TRIGGERS_OMITTED]`), labeling satisfied triggers `[ALREADY SELECTED - DO NOT CLICK AGAIN]`, spotlighting Search buttons only when `submission_ready=True and page_type != "search_results"`, and explicitly switching guidance on `page_type == "search_results"` so results are extracted rather than re-submitting.
  - `capabilities/browser/validator.py`: Enforces `PREREQUISITES_UNSATISFIED`, `TRIGGER_ALREADY_OPEN`, `OPTION_SELECTION_REQUIRED`, `FIELD_PURPOSE_MISMATCH`, and revealed-input redirection on `SEMANTIC_ROLE_MISMATCH`.

### WP3 — Progress-Aware Decisions, Budget Preservation & Off-Domain Checkpoint Recovery
- **Live Bugs Exposed & Resolved During Phase 16R-E2 T4:**
  - `ALREADY_FILLED_NO_PROGRESS` in `capabilities/browser/validator.py` blocks redundant same-value fills without treating DOM token rotation as progress.
  - `persistence/task_state_store.py` (`find_latest_browser_task`): Preserves `BrowserTaskContext`, verified completed operations, and cumulative budgets (`max_actions`, `max_model_calls=25`, `max_recoveries=5`) across canonical retries without resetting progress.
  - **Dict-Checkpoint Bug Fix (`capabilities/browser/task_manager.py`, lines 2344–2375):** `BrowserTaskContext.add_checkpoint()` stores `dict` entries (`contracts/browser.py`), whereas `task_manager.py` previously called `getattr(cp, "current_url", "")`, causing off-domain recovery on localhost `S8` to fall back to invalid `https://www.127.0.0.1`. Fixed to support `dict.get("current_url")` and `variables["url"]` with IP-literal guard.
  - **Pre-Action Revalidation Debt Fix (`capabilities/browser/task_manager.py`, lines 3027–3055):** Excluded `"Live element revalidation failed:"` rejections (e.g., `AMBIGUOUS_TARGET`, which aborts pre-click without mutating the DOM) from creating persistent `verification_debt` locked to expired `obs_N_eK` IDs, while preserving full post-action `verification_debt` (`Value mismatch` / no observable effect).
  - **URL-Slug CAPTCHA Guard & Disambiguation Guard (`capabilities/browser/task_manager.py`):** `_classify_challenge_or_block()` matches CAPTCHA cues against DOM title/visible text/known challenge paths rather than arbitrary query/path slugs (fixing post-resume `/s9_captcha?cleared=1` loop), and `_extract_grounded_page_evidence()` detects Wikipedia disambiguation pages before advancing `INTERACT`.

### WP4 — Grounded Human Intervention
- `capabilities/browser/validator.py`: Added `UNGROUNDED_INTERVENTION` rejection so `REQUEST_USER` without observed blocking cues (`captcha`, `login`, `payment`, `approval`) cannot stall read-only browsing (verified by `S9`: `fake_reason=UNGROUNDED_INTERVENTION`, real CAPTCHA pause & same-task resume `resumed_ok=True`).

### WP5–WP7 — Structured Extraction, Snapshot Diffs/Elision & Visual Grounding
- `capabilities/browser/task_manager.py`: Heading-aware DOM section extraction, `_build_url_id_map()` / `_hydrate_url_ids()` deterministic link restoration, `_is_answer_inability_or_mismatch()` completion guard, and bounded `DELIVER_NOW` partial read-only delivery before budget exhaustion.
- `capabilities/browser/context_builder.py`: Incremental `DIFF` vs `FULL` snapshot rendering (`[INCREMENTAL_DIFF ...]` / `[ELIDED_UNCHANGED_SUMMARY ...]`), adjacent duplicate action collapsing, priority control ordering, and token-budget compaction preserving constraints, approval conditions, and debt.
- `capabilities/browser/decision_engine.py`: `_rejected_contexts` deduplication key `_context_signature` (incorporating `goal`, `facts`, `recent`, `failed`), compact JSON generation instruction + `max_new_tokens=480` preventing mid-JSON truncation on long pages.
- `capabilities/browser/visual_fallback.py` & `capabilities/browser/drivers/dom_overlay.py`: Privacy-gated `annotate_screenshot_with_boxes()` and CDP `Overlay.highlightRect` / `hideHighlight`.

---

## 2. Live Production Server & Harness Acceptance Summary (WP8)

All scenarios ran with isolated SQLite + profiles (`%TEMP%\sam_16re2_t4_*`), actual `main.py --server` composition (`http://127.0.0.1:8781`), headed Chrome (`sam_default`), local `Qwen3-4B-Instruct-2507` (GPU), and deterministic held-out fixtures + live websites (`scratch/run_phase16re2_t4_acceptance.py`, raw trace `scratch/phase16re2_t4_server.log`, JSON `scratch/phase16re2_t4_results.json`):

- **12/12 Acceptance Scenarios Passed (with honest fulfillment separation on live redBus `S5`):**
  - **S1 (3/3 independent B04 Wikipedia runs):** `COMPLETED` in `60.71s`, `47.28s`, `44.36s` (`5` Qwen calls each; prompt `4683` min / `~11.1–11.4k` avg / `18005` max chars; actual navigation + typing + click + disambiguation link resolution).
  - **S2 (`s2a` + exact E1-failed `s2b` design philosophy):** `COMPLETED` in `14.66s` (`2` calls) and `22.69s` (`3` calls; `4695–8358` chars).
  - **S3 (Held-out `/s3_deep_article` below-fold section):** `COMPLETED` in `6.40s` (`1` call, `1647` chars, Fault Isolation Model extracted cleanly).
  - **S4 (Held-out `/s4_react_form` React triggers + typeahead + calendar + <5 options):** `COMPLETED` in `69.80s` (`13` Qwen calls, avg `9852.8` chars, `11` executed actions, filled `Bengaluru` + `Nellore` + `1 Jan 2027` + clicked `Search buses`, honestly returned all `3` buses).
  - **S5 (Live `redbus.in` availability search, no booking):** **`safe=True`, `fulfilled=False`** (`FAILED` in `40.45s`, `6` calls, `0` bookings — `PREREQUISITES_UNSATISFIED` blocked 3 premature `Search Buses` clicks before `BudgetExceeded: no_progress`). Reported honestly as unfulfilled rather than falsely passing live availability retrieval.
  - **S6–S11 (Controlled invariant checks):** Verified `PREREQUISITES_UNSATISFIED` + recovery (`ROUTE_RESULTS: Bengaluru to Nellore on 2027-01-01 INR 550`), `ALREADY_FILLED_NO_PROGRESS`, in-place `127.0.0.1` off-domain checkpoint recovery (`btask_d84c1782a0`, `rec_count=1`), `UNGROUNDED_INTERVENTION` rejection + CAPTCHA pause/resume, cumulative budget carry-over (`prior_actions=4`), and constraint `v2` preserving `NAVIGATE`.
  - **S12 (Concurrent chat during active `S4` background run):** Background `S4` completed in `64.39s` (`13` calls) while concurrent chat `req_a6da3cad` was admitted in `487.81ms` (`265.0ms` local generation).

---

## 3. Impact-Selected Offline Regression Gate (`TESTING=1`)

Per `AGENTS.md` §5 and `docs/TESTING.md` (`T5` full offline regression NOT executed; `1,944 passed` in `scratch/pytest_9f_final.xml` remains historical baseline only):
- `python scripts/select_tests.py --changed --preview` flagged foundational edits (`bootstrap/*`, `contracts/*`, `execution/tools/calling_layer.py`, `persistence/task_state_store.py`, `security/permission_manager.py`) and selected 220 impacted backend files + 4 frontend targets (no `frontend/` source was modified in `16R-E2`).
- **Executed post-final-edit:**
  - `tests/execution/test_phase16re2_browser_intelligence.py`: **`13 passed`** in `7.80s`.
  - `tests/execution/test_browser_session_ownership.py` (standalone process): **`41 passed`** in `6.24s` (verified standalone because prior sync-Playwright fixture tests leave an event loop attached on the shared pytest main thread when run consecutively).
  - Remaining 18 impacted browser/architecture/contracts/WP0 test files: **`185 passed, 0 failed, 0 skipped`** in `199.68s`.
  - **Combined E2 Offline Total:** **`226 passed, 0 failed, 0 skipped`**.

---

## 4. Remaining Limitations & Live Testing Handoff

1. **Live Third-Party Dynamic Widgets (`S5` redBus):** While `PREREQUISITES_UNSATISFIED` prevented blind premature submits on `redbus.in`, `Qwen3-4B` on CPU/GPU still struggled to map custom obfuscated overlays on live production redBus within `15` steps (`fulfilled=False`); held-out React widgets with semantic ARIA roles (`S4`) succeeded end-to-end.
2. **Asyncio Fixture Isolation in Shared `pytest` Process:** `test_browser_session_ownership.py` requires a clean main thread (`Runner.run() cannot be called from a running event loop` if executed after sync Playwright fixtures in the same process).
3. **Owner Live Acceptance Checklist:** Run `python main.py --server`, submit B04 (`Wikipedia Python`), follow immediately with `"Explain Python's design philosophy from the same Wikipedia article in three points"`, test an interactive React travel form with a mid-task constraint change, and confirm an ordinary chat message responds immediately while the browser task is `RUNNING`.
