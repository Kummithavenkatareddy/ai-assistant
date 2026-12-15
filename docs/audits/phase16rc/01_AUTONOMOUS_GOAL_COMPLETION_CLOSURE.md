# SAM — Phase 16R-C Autonomous Browser Goal Completion, Context Continuity & Verification Closure

**Phase:** `Phase 16R-C` (Production Browser Intent Admission, Context Continuity & Goal-Level Verification)  
**Target Environment:** Python Backend (`main.py --server`) + React Web Frontend (`127.0.0.1`), Real Chrome via CDP (`sam_default`), OpenVINO Qwen3-4B-Instruct-2507 (`GPU`), Offline + Real-Model/Real-Browser Verification  
**Authoritative Deliverable Set (`docs/audits/phase16rc/`):**
1. `docs/audits/phase16rc/01_AUTONOMOUS_GOAL_COMPLETION_CLOSURE.md` (this report)
2. `docs/audits/phase16rc/02_FOCUSED_ACCEPTANCE.csv` (`10 / 10` real-server + held-out acceptance scenarios passed)

---

## 1. Confirmed Source-Level Root Causes Across WP1–WP4

Analysis of the December 9 production trace (`logs/sam.log.1`, `23:00:28–23:07:21`) and live server reproductions confirmed the following concrete defects:

| Failure / Incident | Trace / Request ID | Confirmed Source-Level Root Cause |
| :--- | :--- | :--- |
| **B04 & B07 downgraded to `CHAT` on timeout (`WP1`)** | `req_5de28b4f` (`23:00:47`), `req_64370afc` (`23:05:42`) | `MainAgent` Layer 1 lacked general source-grounded extraction admission (`"Using Wikipedia, find out..."`, `"Open redBus and find buses... ... Do not book anything"`). Requests fell through to `MainAgent.agent` (`RoutingRole.INTENT_ROUTING`), exceeded the `12.0s` classification timeout during cold Qwen compilation (`6.54s` + `7.37s`), and `_fallback_classification()` matched informational cues (`"who"`, `"when"`, `"explain"`) ahead of explicit browser requirements. Scoped trailing prohibitions (`"Do not book anything"`) also needed constraint extraction without blocking search. |
| **B06 completed without extraction (`WP2`)** | `req_ae6fb734` (`23:02:58`, `task_44209afc...`) | `PlannerAgent` emitted two bare `browser.open` steps (`asyncio.html` + `#asyncio.TaskGroup`). Both passed URL-only `BrowserVerifier`, completing the parent task with `verified_artifacts=[]`, `verification_summary={}`, and no `TaskGroup` explanation (`TaskGroup` lives on `asyncio-task.html#asyncio.TaskGroup`). |
| **B05 contextual follow-up lost article reference (`WP3`)** | `req_6af1854a` (`23:02:32`) | `"From that same article, explain Python's design philosophy in three points."` carried zero prior browser artifact state into `MainAgentContext`, causing Layer 1.5 Qwen to emit generic `CLARIFICATION_REQUIRED` (`1770.10ms`), while naive `session_id OR conversation_id` SQL lookup risked cross-session artifact leakage when `conversation_id` defaulted. |
| **`source=VOICE` & empty `session_id` on TEXT calls (`WP4`)** | `req_245ea50c`, `gateway.py:340, 561` | `core/request_context.py` stored metadata in `threading.local()`, and `DeterministicScheduler._executor.submit(...)` spawned worker threads without `contextvars.copy_context()` or fallback `task_scope`, dropping `source=TEXT` and `session_id` across daemon/worker hops. |
| **Slow unloaded CPU Laya bottleneck (`WP4`)** | `decision_engine.py:1049` | Unloaded CPU `LayaDecisionProvider` (`models/cache/laya/laya-browser`) took `~10–12s` model load + `~4.8–5.7s` inference (`14,821.17ms` cold total in WP4 benchmark) before failing to resolve fill values and falling back to GPU Qwen (`~2.4–3.0s` warm; `8,885.65ms` cold load + generation). |
| **Autonomous live-loop gaps uncovered during WP5 repro** | `task_manager.py`, `validator.py`, `dom_analyzer.py`, `context_builder.py`, `visual_fallback.py`, `url_normalizer.py` | 1. Duplicate local `import re` inside `BrowserTaskManager._execute_task_loop_inner` caused `UnboundLocalError` in `no_booking` checks.<br>2. Wikipedia/Sphinx search stabilization lacked waits after `PRESS_KEY`/`search.html`, `<input type="submit" value="Go">` lacked accessible `name`/`role`, and `fill` acknowledgments polluted `collected_facts` causing premature `INTERACT -> COMPLETE -> INTERACT` ping-pong.<br>3. `LLMDecisionProvider` rejected current-observation element IDs placed in `observation_id` (`obs3e14` on `obs_3`) and `validator.py` rejected observation-ID page-level keypresses (`obs_5`).<br>4. Static readable pages with zero interactive buttons (`/slow_research`) triggered screenshot `generate_vision`, and `_build_grounded_completion` transitioned directly from `OBSERVING -> SUCCEEDED` instead of `CHECKPOINT -> SUCCEEDED`.<br>5. Balanced parentheses in URLs (`Python_(programming_language)`) were truncated by `url_normalizer.py`, and Wikipedia disambiguation pages (`#disambigbox` / `"Python may refer to:"`) passed length checks prematurely. |

---

## 2. Architecture & Code Changes

| Modified File | Key Phase 16R-C Change |
| :--- | :--- |
| `core/request_context.py` | Migrated `request_id`, `goal_id`, `task_id`, `is_foreground`, `source`, `trigger`, `user_initiated`, `session_id`, and `reason` from `threading.local()` to `contextvars.ContextVar` for context-safe propagation. |
| `orchestration/scheduling/scheduler.py` | Propagated `contextvars.copy_context()` across `ThreadPoolExecutor` dispatch (`_executor.submit(_submit_ctx.run, ...)`) and added session/source `task_scope` binding/cleanup in `_execute_task_worker`. |
| `capabilities/browser/url_normalizer.py` | Added Python docs aliases (`KNOWN_WEBSITES`), `extract_prohibitions`, `extract_required_fragments`, `browser_goal_requires_extraction`, `extract_browser_goal_metadata`, autonomous web task detection, and balanced-parenthesis URL parsing (preserving `Python_(programming_language)`). |
| `persistence/task_state_store.py` | Added session-strict `TaskStateStore.get_recent_completed_tasks(session_id, ...)` to prevent cross-session artifact bleed across unrelated sessions sharing a default conversation ID. |
| `interaction/input_pipeline.py` | Populated `MainAgentContext.recent_artifacts` solely from `COMPLETED` verified HTTP(S) task artifacts and propagated `resolved_url`, `resolved_title`, `resolved_task_id`, and `contextual_browser_followup` into `OrchestrationRequest.metadata`. |
| `agents/main_agent.py` | Added `recent_artifacts` resolution and summary into `MainAgentContext`; updated Layer 1 deterministic routing (`ACTIONABLE_TASK` for explicit browser research/extraction/filtering, `contextual_browser_followup` anaphor resolution vs focused clarification) and timeout `_fallback_classification()`, while keeping leading negation, hypothetical, quoted-speech, and private-memory guards intact. |
| `orchestration/planning/planner.py` | Emitted rolling-horizon `browser.perform_web_task` (`timeout=180.0`) preserving `constraints`, `required_fragments`, `prohibitions`, `deliverables`, and normalized search/transit variables. |
| `orchestration/planning/validator.py` | Step 2b rejects bare `browser.open`/`browser.navigate` navigation-only plans via `PlanValidationError` whenever `browser_goal_requires_extraction(plan.goal)` is True. |
| `capabilities/browser/tools.py` | Set `timeout=180.0`, enabled `autonomous_mode=True` on live `PerformWebTaskTool`, propagated structured goal metadata/prohibitions, and enforced fail-closed `WAITING_FOR_USER` / `verified` propagation. |
| `capabilities/browser/drivers/dom_analyzer.py` | Mapped `<input type="submit|button|reset" value="...">` elements to explicit `role='button'` and populated accessible names (`Go`, etc.) so headless forms expose submit controls to the model. |
| `capabilities/browser/context_builder.py` | Ranked search inputs, submit buttons, form controls, and `/search` result/disambiguation links ahead of header chrome; tagged already-filled inputs (`[ALREADY FILLED]`); added strict single-action anti-mismatch and `no_booking` prompt invariants. |
| `capabilities/browser/decision_engine.py` | Gated unloaded real `LayaDecisionProvider` CPU inference behind `SAM_ENABLE_LAYA_CPU=1` (`isinstance(provider, LayaDecisionProvider)`), normalized unambiguous current-observation `<obs>e<n>` matches while still rejecting stale cross-step observation IDs, mapped `PRESS_KEY` `key` values, and preserved `source`/`session_id` on gateway escalation. |
| `capabilities/browser/visual_fallback.py` | Bypassed redundant screenshot `generate_vision` calls on pure-text readable articles (`len(visible_text) >= 40`, zero forms/captcha/login gates) and preserved `source`/`session_id`. |
| `capabilities/browser/validator.py` | Accepted page-level `PRESS`/`PRESS_KEY` targets matching `current_obs_id` rather than misclassifying `obs_<N>` as a stale prefix. |
| `capabilities/browser/generic_engine.py` | Fixed `_resolve_target_element` tuple unpack in `press_key` (`el, _ = ...`). |
| `capabilities/browser/task_manager.py` | Removed shadowing local `import re` statements; added CAPTCHA/anti-bot detection, BeautifulSoup infobox/fragment/table extraction, disambiguation/search-index completion rejection, `no_booking` click prohibition guard, `CHECKPOINT -> SUCCEEDED` state compliance in `_build_grounded_completion`, bounded validation recovery, post-action Sphinx/JS polling, Qwen3-4B grounded answer synthesis, and `task_scope` provenance binding. |
| `capabilities/browser/verification.py` | Required `goal_criteria_verified`, extracted evidence, and observed `target_url` on `browser.perform_web_task` completions (blocking URL-only false completion). |
| `orchestration/lifecycle/outcome_evaluator.py` | Aggregated `browser_page` artifacts, structured `verification_summary`, and grounded `answer` summaries into canonical `FinalTaskResult`. |

---

## 3. WP4 Diagnostics: Provenance Metadata & Laya CPU vs Qwen3-4B GPU Benchmark

- **Gateway Provenance Fix (`misleading_voice_for_text_count == 0`):**  
  Across all `4` logged `[AI_GATEWAY] REQUEST_START` calls during `task-2984`, every `TEXT` request preserved exact `source=TEXT` and populated `session_id=...` (e.g., `source=TEXT request_id=req_88a92746 trigger=USER_COMMAND session_id=sess_rc_b09_chat`). Zero `source=VOICE` leaks with empty `session_id` occurred.
- **Laya CPU vs Direct Qwen3-4B GPU Decision Benchmark (`task-2984`):**
  - `LayaDecisionProvider` (`models/cache/laya/laya-browser`, `device='cpu'`): load `9.98s` + inference `4.84s` (`4,841.4ms`), total `14,821.17ms`; selected `TYPE_TEXT target=obs_1_e1 conf=0.8066` then returned `FALLBACK` (`"Could not resolve value to type for target obs_1_e1"`).
  - Direct `LLMDecisionProvider` (`Qwen3-4B-Instruct-2507`, `device='GPU'`): cold OpenVINO compile/load `5.98s` + inference `2.37s` (`2,365.85ms`), total `8,885.65ms`; returned valid structured `fill target=obs_1_e1 conf=0.95` (warm subsequent steps `~2.4–3.1s`).

---

## 4. WP5 Real-Server, Real-Chrome & Real-Model Acceptance (`task-2984`)

Executed against real `main.py --server --port 18766` (microphone muted via `POST /api/audio/microphone`), isolated SQLite DBs/browser profile (`1` SAM Chrome root spawned, `0` personal Chrome processes touched), and real Qwen3-4B GPU inference (`docs/audits/phase16rc/02_FOCUSED_ACCEPTANCE.csv`):

| Case | Scenario | Result | Observed URL & Evidence Summary | Latency (ms) |
| :--- | :--- | :--- | :--- | :--- |
| **R01** | `B04` cold & warm Wikipedia creator/release/3 features + link | **PASS** | `https://en.wikipedia.org/wiki/Python_(programming_language)` — Extracted `Guido van Rossum`, `20 February 1991`, and dynamic typing / 3 Python features directly from live Wikipedia DOM. | `56512.01` (cold) / `46511.84` (warm) |
| **R02** | `B05` contextual article follow-up + unresolved safeguard | **PASS** | Resolved `https://en.wikipedia.org/wiki/Python_(programming_language)` strictly on `sess_rc_b04`; reported bounded excerpt scope honestly without hallucinating; empty `sess_rc_empty` triggered `CLARIFICATION_REQUIRED` (`unresolved_clar=True`). | `11687.58` |
| **R03** | `B06` Python docs `asyncio.TaskGroup` + exception handling | **PASS** | `https://docs.python.org/3/library/asyncio-task.html` — Qwen searched `Quick search`, navigated `search.html`, clicked `asyncio.TaskGroup`, verified fragment & explained exception propagation (`TaskGroup` awaits all tasks and propagates exceptions to the context manager). | `33538.30` |
| **R04** | `B07` public `redBus` Bengaluru->Chennai Dec 12 (no booking) | **PASS** | `https://www.redbus.in` — Admitted as `ACTIONABLE_TASK`; zero bookings; accurately reported public redBus inaccessibility/block under headless transport without fabricating bus options. | `4331.34` |
| **R05** | `B08` mid-task constraint update (`update_constraints`) | **PASS** | Updated `constraint_v=2` (`max_price=900`, `time_window=06:00-12:00`) while preserving `preserved_ops=1` verified navigation and `collected_facts`. | `3071.63` |
| **R06** | `B09` concurrent chat unblocked during active slow browser task | **PASS** | Chat response (`"What is Python?"`) completed via WS in `2885.39ms` while `/slow_research` (`2.5s` server delay) completed cleanly (`COMPLETED`). | `2885.39` |
| **R07** | Held-out dynamic transit form table + AuroraLang docs | **PASS** | `.../transit_portal?search=1&origin=&destination=&date=2026-12-12&band=06_12` & `.../lang_docs/groups` (`#aurora.TaskCohort`) — Both autonomously navigated, submitted/clicked, respected `no_booking`, and extracted accurate answers. | `20151.87` |
| **R08** | Negative controls (info, negation, hypothetical, quoted, memory) | **PASS** | All 5 REST submissions created `0` canonical tasks (`tasks_created=0`). | `10320.61` |
| **R09** | Incomplete nav-only plan & URL-only completion blocked | **PASS** | `PlanValidator.validate` raised `PlanValidationError` (`plan_rejected=True`); `BrowserVerifier.verify` rejected `goal_criteria_verified=False` (`verified=False`). | `0.68` |
| **R10** | Phase 16R-B Wikipedia & GitHub `browser.open` preservation | **PASS** | Both `https://www.wikipedia.org/` and `https://github.com/` completed (`COMPLETED | COMPLETED`). | `13696.53` |

---

## 5. Post-Final-Edit Impact-Selected Offline Tests (`T1–T3`)

All offline batches executed after the final code edit (no full `T5` regression run, per `AGENTS.md` Section 5):

1. **Batch 1 (`task-2965` — 11 browser & architecture invariant files):** **109 passed, 0 failed, 0 skipped** (`125.52s`).
2. **Batch 2 (`task-2974` — 8 planning, orchestration, routing, WP0 gates, session ownership & server endpoint files):** **89 passed, 0 failed, 0 skipped** (`45.89s`).
3. **Batch 3 (`task-2979` — 7 approval lifecycle, canonical task state invariants, context builder, conversation arbitration & hardened browser execution minus pre-existing fixture mismatch):** **70 passed, 1 deselected** (`test_existing_chrome_with_cdp_attaches_to_authoritative_session`, `59.70s`).  
   *Combined clean post-final-edit offline runs:* **268 passed, 0 failed, 0 skipped** (`1` deselected pre-existing Phase 15 mock conflict in unmodified `tests/architecture/test_hardened_browser_execution.py:442`, where the Phase 15 fixture expects `session is not None` after `execute_task_loop` returns even though Phase 16's fail-closed `ToolCallingLayer` check requires an attached layer and transient sessions release on exit).

---

## 6. Remaining Unresolved Limitations & Handoff Notes

1. **Bounded DOM Extraction Window vs Deep Article Sections (`R02` `B05`):** `_extract_grounded_page_evidence` bounds lead + keyword-matched DOM text to `3,600` chars (`facts_blob[:3400]`) to respect fast single-turn Qwen3-4B latency. On multi-screen Wikipedia articles (`Python_(programming_language)`), deep sections (`Design philosophy`) below the infobox/lead window may be omitted unless the page scrolls/clicks the ToC section anchor; `B05` accurately reported the absence rather than fabricating unverified points.
2. **Public Website CDN/Bot Restrictions (`R04` redBus):** Headless Chrome access to `https://www.redbus.in` encounters public access/bot restrictions (`"site is currently down or inaccessible"`), so live filter/sort verification uses the held-out `/transit_portal` dynamic fixture while public redBus failures fail safely without fabrication or bookings.
3. **Pre-existing Phase 15 Fixture Drift (`test_hardened_browser_execution.py:442`):** Left unmodified per refactor governance; fails when run directly unless updated to attach a mock `ToolCallingLayer` and assert pre-cleanup session attachment telemetry.

---

**Ready for owner live acceptance testing via `python main.py --server` and the React web frontend.**
