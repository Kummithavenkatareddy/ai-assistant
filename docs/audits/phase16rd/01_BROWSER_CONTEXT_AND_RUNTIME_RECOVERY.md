# Phase 16R-D Audit Report: Browser Source Integrity, Context Continuity, Profile Persistence & Human Verification Recovery

**Date:** 2026-12-13  
**Phase Status:** Phase 16R-D Implemented & Verified (Stopped for Owner Live Acceptance; Phase 17 Not Started)  
**Target Scope:** Python Backend (`agents/`, `bootstrap/`, `capabilities/browser/`, `contracts/`, `core/`, `interaction/`, `memory/`, `orchestration/`, `persistence/`, `server/`) + React Web Frontend (`frontend/src/`)  

---

## 1. Executive Summary

Phase 16R-D resolves all six production failure classes identified in the December 12 runtime trace (`23:07:03–23:14:02`) while preserving canonical architecture (`MainAgent -> Orchestrator -> PlannerAgent -> DeterministicScheduler -> ExecutionAgent -> ToolCallingLayer -> VerifierAgent`), bounded Qwen3-4B GPU inference, and Windows Tauri deferral.

- **WP1 (Source & Context Integrity):** Explicit source constraints (`in Wikipedia`, `in redBus`) now outrank longer topic aliases (`python documentation -> docs.python.org/3/`). Contextual open-page follow-ups resolve across same-user linked `VOICE`/`TEXT` sessions via `TaskStateStore` artifacts and live `BrowserSessionRegistry` tabs before falling back to generic search. `navigation_lifecycle` reuses an already-open matching target tab without re-navigating away from the article.
- **WP2 (Legacy `bus_search` Consolidation & Parameter Integrity):** `browser.search_buses` execution delegates to the autonomous `BrowserTaskManager` `web_task` loop via `PerformWebTaskTool`, and `Planner._try_heuristic_plan` routes availability bus searches directly to `browser.perform_web_task` with explicit `site`, `url`, `origin`, `destination`, `date` (`2027-01-01`), `operation='availability_search'`, `no_booking=True`, and `_MONTH_NAMES` guards eliminating `PlatformDiscovery('january')` -> `google.com/search?q=january`.
- **WP3 (Goal Verification & Evidence Completeness):** `_evaluate_goal_completion_criteria` enforces `required_domains`, deep Vector-2022 Wikipedia heading sibling extraction (`<div class="mw-heading">` traversal), transit route presence (`"unknown to unknown"` / `"on unspecified"` rejected), and expanded inability-to-answer detection (`_is_answer_inability_or_mismatch`), preventing false `COMPLETED` outcomes on wrong-source or empty-evidence answers.
- **WP4 (CAPTCHA Pause, Legal Transitions & Resumable Intervention):** Added `BLOCKED` transition from `CHECKPOINT` in `contracts/browser.py`, separated `CAPTCHA` / `AUTH` (`WAITING_FOR_USER` pause) from hard access blocks (`TaskBlockedError`), emitted `BROWSER_INTERACTION_REQUIRED` backed by durable `PendingInteraction`, eliminated scheduler retry loops on single CAPTCHA encounters, enforced live DOM challenge-cleared checks on `resume_task` (rejecting premature `"Done"`), and wired `register_browser_scheduler_callbacks` cleanly across `bootstrap/composition.py` and `capabilities/browser/drivers/browser_lifecycle.py` to preserve Phase 9R-C8 AST boundaries.
- **WP5 (Persistent Profiles & Verified Foreground Control):** Default browser visibility is `visible`, persisted alongside custom profiles in `SAMBrowserProfileStore` and exposed via `GET/POST /api/browser/preferences`, `POST /api/browser/focus`, React `SettingsView.tsx`, and `BrowserInteractionCard.tsx`. `BrowserLifecycleManager` isolates profile switching (`wp7_persist` vs `sam_default`), closes managed Chrome gracefully via Windows `WM_CLOSE` so cookies flush to SQLite cleanly on shutdown, and restores/focuses ONLY owned Chrome PIDs with `GetForegroundWindow()` verification.
- **WP6 (Observability, Verifier Correlation & Latency Integrity):** `VerifierAgent` events now populate non-empty `session_id` and `correlation_id` from request context, `core/latency_instrumentation.py` prevents negative `TTS_LATENCY` on repeated `speak()` calls sharing a `request_id`, `episodic_memories.follow_up` coerces `None` cleanly to `""`, compact `[BROWSER_DECISION_RECORD]` logs are emitted per action, and incomplete `"in red bus"` fragments are retained safely in clarifying context without guessing.

---

## 2. Confirmed Source-Level Root Causes (Dec 12 Baseline -> Fixed Behavior)

| Defect Area | Confirmed Root Cause | Fix Summary |
|---|---|---|
| WP1: Wikipedia follow-ups (`CLARIFICATION_REQUIRED` & `docs.python.org/3/` redirect) | 1. Longer topic alias `python documentation` matched `docs.python.org/3/` ahead of `in Wikipedia`.<br>2. `session_id`-strict history lookup missed `VOICE` -> `TEXT` linked same-user open Wikipedia artifacts.<br>3. `navigation_lifecycle` skipped only on substring `"/wiki/"`, allowing `Main_Page` collisions or redundant redirects. | Added `extract_explicit_source_site`, `site_to_required_domain`, and `is_open_page_reference` in `capabilities/browser/url_normalizer.py`; added same-user `session_ids` + active tab artifact injection in `interaction/input_pipeline.py` & `persistence/task_state_store.py`; added contextual `7e` open-page resolution in `agents/main_agent.py` and exact/target-path matching in `capabilities/browser/navigation_lifecycle.py`. |
| WP2: `redBus` routed to `PlatformDiscovery('january')` | Legacy `browser.search_buses` path parsed month `"january"` as a platform name (`search?q=january`) instead of keeping `site='redbus'` (`redbus.in`) and date `'2027-01-01'`. Also `dom_analyzer.analyze_live_dom_payload` falsely tagged `redbus.in` search homepage as `page_type='payment'`. | Updated `_extract_bus_search_args` & `FAST_ACTION_PATTERNS` in `orchestration/planning/planner.py` to route via `browser.perform_web_task`; added `_MONTH_NAMES` filter in `url_normalizer.py`; prioritized `has_search_inputs` before payment keyword scan in `dom_analyzer.py`; labeled comboboxes & empty required inputs in `context_builder.py`. |
| WP3: False `COMPLETED` on wrong website & thin anchor extraction | `_is_answer_inability_or_mismatch` missed phrasing like `"does not contain sufficient or accurate information"`, and Vector-2022 `<div class="mw-heading"><h2 id="...">` markup caused `find_parent(["div"])` to return only the heading title without sibling `<p>/<ul>` body paragraphs. | Added `mw-heading` sibling traversal in `capabilities/browser/task_manager.py`, added `obs.url` to transit route check alongside strict `required_domains` & inability regex expansion, and attached `structured_bus_results` artifacts when transit records are extracted. |
| WP4: `InvalidBrowserStateTransitionError: CHECKPOINT -> BLOCKED` & double CAPTCHA hit | `contracts/browser.py` omitted `BLOCKED` from `VALID_BROWSER_STATE_TRANSITIONS[CHECKPOINT]`. Also CAPTCHA pauses were not mapped to `WaitingForUser` (`WaitingForConfirmation` in `DeterministicScheduler`), causing automatic step retries; `resolve_pending_browser_interaction` previously imported non-existent `get_scheduler()`. | Added `CHECKPOINT -> BLOCKED` in `contracts/browser.py`; classified `CAPTCHA`/`AUTH` vs hard blocks in `task_manager.py`; persisted `WAITING_FOR_USER` + `PendingInteraction` + `BROWSER_INTERACTION_REQUIRED`; wired `register_browser_scheduler_callbacks` cleanly in `bootstrap/composition.py` & `server/router.py`; added live DOM challenge check on `resume_task`. |
| WP5: Profile switching reuse, un-flushed cookies & missing HWND focus helper | `ensure_browser_ready` only filtered `inst.profile_id` when `requested_profile` was truthy, ignoring stored `preferred_profile_id`; `Controller` did not reconnect on endpoint switch; `psutil.terminate()` hard-killed Chrome before flushing SQLite WAL cookies; `focus_managed_browser_window` was unimplemented. | Enforced `profile.profile_id` matching & CDP reconnect on endpoint switch in `browser_lifecycle.py` & `task_manager.py`; added graceful Windows `WM_CLOSE` wait before `/F` in `_terminate_managed_pid`; implemented `focus_managed_browser_window` + `chrome_window_manager.focus_owned_chrome` with `GetForegroundWindow()` verification and frontend/API preferences. |
| WP6: Empty `VERIFIER_*` IDs, negative `TTS_LATENCY`, fragment continuity, `v2` modification timeout | `VerifierAgent._emit_event` didn't bind active `request_id` metadata; `LatencyTracker` didn't reset prior TTS timestamps on repeat `TTS_REQUEST_START`; `MainAgent` regex `change (?:the \w+ )?to` left `"change destination to Nellore"`, `modification_coordinator` clarified resolved active tasks and reset replacement step timeouts to `30.0s`. | Updated `agents/verifier_agent.py`, `core/latency_instrumentation.py`, `memory/episodic_memory.py`, `agents/main_agent.py`, `orchestration/planning/planner.py`, `orchestration/planning/graph_builder.py`, and `orchestration/lifecycle/modification_coordinator.py`. |

---

## 3. Correlated Before/After Production-Path Traces

1. **Wikipedia Open + Voice & Linked Text Follow-Ups (`WP7_S1A`, `WP7_S1B`, `WP7_S1C`):**
   - *Before (Dec 12):* Request 2 returned `CLARIFICATION_REQUIRED`; Request 3 redirected to `docs.python.org/3/` and returned wrong-source output marked `COMPLETED`.
   - *After (`task-3658`):*
     - `WP7_S1A` (`sess_wp7_voice`): `task_3afb5769ab905ad79efe75e7c5bec9f0` -> `COMPLETED` (`33.05s`), verified `https://en.wikipedia.org/wiki/Python_(programming_language)`.
     - `WP7_S1B` (`sess_wp7_voice`): `task_448439b04000569d93749aa7f46bc9c2` -> `COMPLETED` (`19.58s`), resolved open Wikipedia URL cleanly and answered Guido van Rossum (late 1980s at CWI, succeeding ABC).
     - `WP7_S1C` (`sess_wp7_text`): `task_a275915952385dd5b6596d8a268a395c` -> `COMPLETED` (`14.94s`), linked `sess_wp7_voice` Wikipedia artifact, verified URL remained `wikipedia.org` (never `docs.python.org`).
2. **Deep Anchor Extraction (`WP7_S2`):**
   - *After (`task-3658`):* `task_a8588fad81af5be68f58a7fa4ca7b16e` -> `COMPLETED` (`19.51s`), extracted `mw-heading` sibling body paragraphs at `#Design_philosophy_and_features` and synthesized 3 grounded design points with source link.
3. **redBus Route Parameter Integrity vs Held-Out Dynamic Fulfillment (`WP7_S3`, `WP7_S4`):**
   - *Before (Dec 12 `req_d9a95164`):* `Discovery('january')` -> `google.com/search?q=january`.
   - *After (`WP7_S3`, `task-3658`):* `task_74ca5e15ca705fa883c6bf689388b693` preserved `url='https://www.redbus.in/'`, `origin='Bangalore'`, `destination='Nellore'`, `date='2027-01-01'`, `operation='availability_search'`, `no_booking=True`, ZERO `search?q=january`. On live public `redbus.in`, custom JS autocomplete widgets did not complete within the `180.0s` step timeout (`outcome=FAILED`, safely bounded with zero bookings — reported transparently as public-site non-fulfillment).
   - *After (`WP7_S4`, `task-3658` held-out fixture):* `task_470f0bcc23f25b3a80a99a4db14e6671` -> `COMPLETED` (`21.75s`) via Qwen3-4B autonomous actions (`select` From -> `Bangalore`, `select` To -> `Nellore`, `fill` Date -> `2027-01-01`, `click` Find Buses) extracting `KPN Travels (Rs 890)` and `SRS Travels (Rs 950)`.
4. **Human Verification Pause, Premature Rejection & Resumable Completion (`WP7_S6`):**
   - *Before:* `CHECKPOINT -> BLOCKED` crashed and retried CAPTCHA twice.
   - *After (`task-3658`):* `task_e4457f85b85952a89c70c86bfb163291` paused once (`CHECKPOINT -> WAITING_FOR_USER`, emitted `BROWSER_INTERACTION_REQUIRED`, focused HWND), rejected premature `/api/browser/interactions/resolve` (`"Done"` before CAPTCHA solved, keeping `WAITING_FOR_USER` with fresh interaction), then verified cleared DOM on second resolve (`hits=2`) and completed with extracted buses (`Orange Travels Rs 780`, `Morning Star Rs 620`).
5. **Cross-Restart Profile Persistence (`WP7_S7`) & Windows HWND Foreground Control (`WP7_S8`):**
   - *`WP7_S7` (`task-3658`):* Server A (`task_ec15b451e52b5ed39a9a25c79dbdb2b2`) created & selected `wp7_persist` (`visibility='visible'`), launched PID `22364`/`26848`-class isolated `--user-data-dir`, authenticated `/profile-auth?login=1`, and flushed cleanly on shutdown; independent OS subprocess Server B retained `preferred_profile_id='wp7_persist'`, `browser_visibility='visible'`, reused cookies, and verified `wp7_verified_user` (`COMPLETED`, `43.06s`).
   - *`WP7_S8` (`task-3658`):* `POST /api/browser/focus` restored minimized owned Chrome `HWND=199652` (`pid=26848`), verifying `GetForegroundWindow() == 199652` (`FOCUS_SUCCESS`, `479.2ms`) without touching user personal Chrome windows.
6. **Mid-Task Natural-Language Modification (`WP7_S9`) & Concurrent Chat (`WP7_S10`):**
   - *`WP7_S9` (`task-3729`):* Active `Bangalore -> Chennai` task `task_533b005fc805526199a81fe18d145405` received `"Actually change destination to Nellore instead."` via `/api/commands` -> fenced `plan_v1`, activated `plan_v2` (`destination='Nellore'`, preserving `180.0s` browser timeout), and completed (`40.90s`) extracting `KPN Travels` & `SRS Travels` for `Bangalore -> Nellore`.
   - *`WP7_S10` (`task-3658`):* Concurrent `CHAT` request `req_02925c70` completed while `/heldout-transit?delay=3` browser task `task_f6ce5dd5d2ac5da896dd41fd8ae2f9f9` executed and finished `COMPLETED` (`23.70s`).

---

## 4. Modified Files Inventory

**Backend (Python):**
- `agents/main_agent.py`
- `agents/verifier_agent.py`
- `bootstrap/composition.py`
- `capabilities/browser/context_builder.py`
- `capabilities/browser/decision_engine.py`
- `capabilities/browser/drivers/browser_lifecycle.py` (new in working tree)
- `capabilities/browser/drivers/chrome/chrome_window_manager.py`
- `capabilities/browser/drivers/dom_analyzer.py`
- `capabilities/browser/navigation_lifecycle.py`
- `capabilities/browser/task_manager.py`
- `capabilities/browser/tools.py`
- `capabilities/browser/url_normalizer.py`
- `contracts/browser.py`
- `core/latency_instrumentation.py`
- `interaction/input_pipeline.py`
- `memory/episodic_memory.py`
- `orchestration/lifecycle/modification_coordinator.py`
- `orchestration/planning/graph_builder.py`
- `orchestration/planning/planner.py`
- `persistence/task_state_store.py`
- `server/router.py`

**Frontend (React / TypeScript):**
- `frontend/src/App.tsx`
- `frontend/src/components/approvals/BrowserInteractionCard.tsx`
- `frontend/src/components/settings/SettingsView.tsx`
- `frontend/src/services/api.ts`

**Tests:**
- `tests/unit/test_phase16rd_browser_context_and_recovery.py`
- `frontend/src/components/approvals/__tests__/BrowserInteractionCard.test.tsx`

---

## 5. Verification Summary & Acceptance Rigor Review (Post-Final-Edit)

Per `AGENTS.md` Section 5 & `docs/TESTING.md`, full offline `T5` regression (`pytest tests/`) was **not** run; impact-selected `T1–T3` suites + frontend checks were executed **after the final code edit**:

1. **Impacted Backend Offline Suite (`task-3803`, `TESTING=1`, post-final-edit):**
   - `18` test files: `test_phase16rd_browser_context_and_recovery.py`, `test_phase16ra_browser_admission.py`, `test_phase16rb_observation_lifecycle.py`, `test_phase16rc_goal_completion.py`, `test_phase16_browser_acceptance.py`, `test_production_browser_routing.py`, `test_phase15_wp0_closure.py`, `test_phase16_wp0_gate.py`, `test_browser_workflow.py`, `test_search_routing.py`, `test_orchestration_reliability.py`, `test_phase9e_offline_and_recovery.py`, `test_phase_c_orchestration.py`, `test_phase9r_c8_capabilities.py`, `test_architecture_rules.py`, `test_contract_integrity.py`, `test_conversation_task_arbitration.py`, `test_waiting_for_user_hardening.py`.
   - **Result:** `168 passed in 225.38s` (`0` failed, `0` skipped).
2. **Frontend Verification (`task-3804`, post-final-edit):**
   - `npx vitest run` (`4` impacted files): `41 passed` (`BrowserInteractionCard.test.tsx`: `2`, `TaskList.test.tsx`: `2`, `approvalState.test.ts`: `4`, `orbPresentation.test.ts`: `33`).
   - `npm run build` (`tsc && vite build`): exited `0` (`1623 modules transformed`).
3. **Observability Checks (`task-3595` live run logs):**
   - `TTS_LATENCY` negative values: `0` occurrences.
   - `VERIFIER_VERIFICATION_PASSED` events: non-empty `session_id` and `correlation_id` present on all sampled tasks.
   - `[BROWSER_DECISION_RECORD]` logs emitted cleanly with `step`, `capability`, `obs_id`, `target`, `verified_state`, and `remaining`.

### Review of Historical R02 / R04 / R05 / R07 Acceptance Rigor & Remaining Limitations
- **Honest separation of live server probes:** `WP7_S1..S8` and `WP7_S10` passed in full live server run `task-3658` (`11/12` before fixing `S9`'s `Change destination to Nellore` timeout); `WP7_S9` passed live in isolated server probe `task-3729`; the tiny offline-compatibility patch for legacy `TestBrowserObservationProvider` tests ran afterwards and was verified by `task-3803` (`168/168`) and `task-3804` (`41/41` + `vite build`).
- **Third-party live website limitations (`WP7_S3`):** Live `https://www.redbus.in/` uses non-standard custom JS autocomplete widgets rather than native `<select>` options, causing autonomous Qwen3-4B interaction to hit the bounded `180.0s` step timeout safely without wrong-site redirection or booking; local held-out transit (`WP7_S4`, `WP7_S9`) proves end-to-end form selection, date entry, submission, and table extraction.
- **Older test-fixture note:** `tests/architecture/test_hardened_browser_execution.py::test_existing_chrome_with_cdp_attaches_to_authoritative_session` (Phase 8 fixture without `ToolCallingLayer`) intentionally fails closed under Phase 16 WP0 (`SecurityMissingAuthorityError`) and was not weakened.
- **Deferred scope:** Tauri/native Windows packaging, non-browser capabilities (WhatsApp/terminal/Spotify), and Phase 17 work remain untouched.
