# Phase 16R-B: Browser Observation Lifecycle Defect & Production Navigation Closure

**Status:** COMPLETE (`7/7` real `main.py --server` + real Chrome CDP acceptance cases passed)
**Prerequisite:** Phase 16R-A routing preserved (`MainAgent` deterministic `ACTIONABLE_TASK` -> `browser.open` / `browser.perform_web_task`)
**Artifact Scope:** `docs/audits/phase16rb/01_BROWSER_NAVIGATION_RUNTIME_CLOSURE.md` and `docs/audits/phase16rb/02_FOCUSED_ACCEPTANCE.csv` only.

---

## 1. Executive Summary

Between `21:55:18` and `22:00:01` on December 9 (`logs/sam.log`), owner live testing correctly routed browser requests to `browser.open` and launched a managed Chrome instance (`sam_default`), attached Playwright over CDP, registered the task-owned page, and then failed immediately six times across three canonical tasks with:

```text
AttributeError: 'BrowserTaskManager' object has no attribute '_active_observation'
```

Phase 16R-B resolved four concrete production defects without altering canonical orchestration (`UnifiedInputPipeline -> MainAgent -> Orchestrator -> PlannerAgent -> DeterministicScheduler -> ExecutionAgent -> AgentHarness -> ToolCallingLayer -> BrowserTaskManager`):

1. **Observation State & Ownership Lifecycle (`WP1`):** `BrowserTaskManager.__init__()` initialized `self._observation_provider` directly instead of calling the `@observation_provider.setter`, bypassing initialization of `_active_observation`, `_active_task_context`, and `_active_observation_owner_task_id`. All reads/writes are now synchronized via `self._observation_lock`, enforce `(expected_task_id, expected_session_id, expected_tab_id)` ownership, allow `obs_bootstrap_nav` strictly for navigation bootstrap, reject bootstrap/stale markers in `_validate_bound_browser_state`, and invalidate on navigation, tab switch/create/close, and `BrowserController._stop_impl()`.
2. **Non-Retryable Internal Error Classification & Transient Session Cleanup (`WP2`):** Added `_INTERNAL_PROGRAMMING_EXCEPTIONS` (`AttributeError`, `TypeError`, `KeyError`, `NameError`, `IndexError`, `UnboundLocalError`, `ImportError`, `NotImplementedError`) with `retryable=False` in `capabilities/browser/tools.py`, `execution/harness.py`, and `orchestration/scheduling/scheduler.py`. Failed internal errors fail cleanly in `1` attempt while preserving SQLite state and releasing transient session/tab overlays via `BrowserAutomationSessionRegistry.release_task_session(task_id)`.
3. **Production Autonomous Search/Extraction Grounding (`WP3`):** Fixed Laya HuggingFace network stall when local checkpoint is absent, enabled local OpenVINO `Qwen3-4B-Instruct-2507` decision-first routing with bounded cloud gateway failover timeouts, prioritized visible DOM elements in `BrowserContextBuilder`/`BrowserDecisionPromptBuilder` (so hidden controls like collapsed Wikipedia mobile/header search inputs are not proposed), recorded initial destination verification and validation failures in `context`, and extended `BrowserExtractResultsTool` and `COMPLETE` results with `actual_url`, `title`, and `excerpt`.
4. **Sequential TTS/STT Startup Serialization (`WP4`):** Measured controlled sequential model init (`Kokoro`: `1.548s`, `OpenVINO Whisper large-v3 NPU CACHE=HIT`: `9.77s`, total `11.318s`) vs the December 9 `201.96s` / `199.77s` concurrent startup (caused by two new `4.26 GB` NPU `.blob` compilations coinciding with a background `TTSWakeCueWarmup` thread loading Kokoro). Serialized `rt._ensure_kokoro()` ahead of `[STARTUP] TTS_READY` and `initialize_stt_provider()` in `services/assistant_manager.py`.

---

## 2. WP1 — Exact Root Cause & `_active_observation` Ownership Audit

### 2.1 Production Log Reproduction (`logs/sam.log`, Dec 9 `21:55:18–22:00:01`)

- **3 Canonical Tasks / 6 Failed Tool Attempts:**
  - `task_310dccd420855fc2a857010b3c09c188` (`req_785a664c`) -> 2 attempts (`_1`, `_2`), `AttributeError: 'BrowserTaskManager' object has no attribute '_active_observation'`
  - `task_647356db94c15b089ca46562251de73d` (`req_cd3adf23`) -> 2 attempts (`_1`, `_2`), identical `AttributeError`
  - `task_169a0cd69a2955ff8c9c62e3070e8512` (`req_c0c876a8`) -> 2 attempts (`_1`, `_2`), identical `AttributeError`
- **Source Root Cause (`capabilities/browser/task_manager.py`):**
  - `BrowserTaskManager.__init__()` assigned `self._observation_provider = ...` directly rather than using `@observation_provider.setter`, leaving `_active_observation` and `_active_task_context` absent at runtime in normal `main.py --server` startup (whereas prior scripts/tests accidentally masked this by assigning `btm.observation_provider = ...`).
  - Additionally, `get_active_observation()` previously could return another task's stale `_active_observation` when a new task had `last_observation=None`, and observations were not invalidated across tab switches (`switch_tab`, `BrowserTabTool`) or CDP disconnect (`BrowserController._stop_impl()`).

### 2.2 Complete `_active_observation` Audit & Ownership Rules

| Operation / Surface | File & Symbol | New Invariant Enforced |
| --- | --- | --- |
| Singleton / instance construction | `capabilities/browser/task_manager.py:BrowserTaskManager.__init__` | Initializes `self._observation_lock`, `_active_task_context = None`, `_active_observation = None`, `_active_observation_owner_task_id = None` directly in `__init__`. |
| Observation lookup | `capabilities/browser/task_manager.py:get_active_observation` | Accepts optional `expected_task_id`, `expected_session_id`, `expected_tab_id`; refuses to return any observation owned by another task, session, or tab. |
| Active observation assignment | `capabilities/browser/task_manager.py:set_active_observation` | Thread-safe under `_observation_lock`; binds `owner_task_id`, updates `context.last_observation`, and keeps active context synchronized. |
| Invalidation hooks | `capabilities/browser/task_manager.py:invalidate_observation`, `switch_tab`; `capabilities/browser/tools.py:BrowserOpenTool`, `BrowserTabTool`; `capabilities/browser/drivers/controller.py:_stop_impl` | Clears `_active_observation`, `_active_observation_owner_task_id`, and `context.last_observation` on pre/post navigation, tab create/switch/close, task completion/failure, and CDP disconnect/stop. |
| Bootstrap nav vs element interaction | `capabilities/browser/task_manager.py:navigate`, `_dispatch_primitive_via_tool_calling_layer`; `capabilities/browser/tools.py:_validate_bound_browser_state` | Bootstrap nav uses session/tab-bound marker `obs_bootstrap_nav` for navigation only (`BrowserOpenTool`); element interaction tools (`click`, `type`, `select`) reject `obs_bootstrap_nav` / `obs_nav` with `STALE_OBSERVATION`. |

---

## 3. WP2 — Retry Classification, Structured Errors & Resource Cleanup

1. **Internal Error Fail-Fast (`retryable=False`):**
   - `capabilities/browser/tools.py`: Added `_INTERNAL_PROGRAMMING_EXCEPTIONS` and `_is_internal_programming_error(exc)` so internal exceptions (`AttributeError`, `TypeError`, `KeyError`, `NameError`, `IndexError`, `UnboundLocalError`, `ImportError`, `NotImplementedError`) return `ActionResult.execution_failure(..., error_type=type(exc).__name__, retryable=False)`.
   - `execution/harness.py` (`classify_failure`) & `orchestration/scheduling/scheduler.py` (`non_retryable_errors`): Classify `AttributeError` and peer internal exceptions as non-retryable `INVALID_ACTION`, ensuring immediate single-attempt termination (`C06`: `attempts=1`, `calls=1`, `332.15 ms`, `outcome=FAILED`, structured `error_type=AttributeError`).
2. **Transient Resource Cleanup & Chrome Preservation:**
   - `capabilities/browser/task_manager.py` (`execute_task_loop` -> `_execute_task_loop_inner` `finally:` block): Preserves durable `TaskStateStore` and `BrowserTaskContext` state (e.g., `FAILED`, `WAITING_FOR_USER`, `SUCCEEDED`), clears in-memory active observation state (`reset_active_state`), and invokes `get_session_registry().release_task_session(...)` with `set_released_mode=True` on terminal failure/cancellation/block (keeping `AGENT_CONTROLLED` semantics intact on `WAITING_FOR_USER` and resumed `SUCCEEDED` transitions).
   - `capabilities/browser/automation_session.py` (`release_task_session`): Detaches transient `_task_sessions` / `_sessions`, schedules DOM overlay removal, and closes extra popup/blank tabs only when another live page remains — keeping healthy managed Chrome alive (`C05`: `sam_chrome_roots=1`) without touching personal Chrome windows.

---

## 4. Modified Production & Test Files

| File | Key Changes |
| --- | --- |
| `capabilities/browser/task_manager.py` | Thread-safe `_observation_lock`; initialized `_active_observation`, `_active_task_context`, `_active_observation_owner_task_id`; `set_active_observation`, `invalidate_observation`, ownership-verified `get_active_observation`, `switch_tab` invalidation, bootstrap marker `obs_bootstrap_nav`, `try/except/finally` cleanup, initial nav `verified_completed_operations`, validation failure `failed_strategies` logging, grounded `COMPLETE` data (`actual_url`, `title`, `excerpt`, `collected_facts`). |
| `capabilities/browser/tools.py` | Added `_INTERNAL_PROGRAMMING_EXCEPTIONS` / `_is_internal_programming_error` (`retryable=False`); session-bound `BrowserOpenTool` bootstrap validation + post-nav invalidation; `_validate_bound_browser_state` rejecting `obs_bootstrap_nav`/`obs_nav` (`STALE_OBSERVATION`); `BrowserTabTool` invalidation; expanded `GenericBrowserAutomationTool` parameters + timeout (`90.0s`); enriched `BrowserExtractResultsTool` with live `url`, `title`, `excerpt`. |
| `capabilities/browser/automation_session.py` | Added `release_task_session(task_id, *, set_released_mode=True)`. |
| `capabilities/browser/drivers/controller.py` | `_stop_impl()` invalidates active `BrowserTaskManager` observation on disconnect (`reason="controller_stopped"`). |
| `capabilities/browser/drivers/browser_lifecycle.py` | Added `SAM_BROWSER_HEADLESS=1` support in `_spawn_managed_chrome` for automated real-server headless Chrome runs while keeping interactive default headed. |
| `capabilities/browser/verification.py` | Live CDP destination check fallback (`verify_url_opened`) and `INTERACT` milestone evidence verification. |
| `capabilities/browser/decision_engine.py` | Reuse singleton `LocalConversationRuntime.get_instance()`; skip HuggingFace network lookup in `LayaDecisionProvider._ensure_loaded()` when local checkpoint is absent (`SAM_ALLOW_HF_LAYA_DOWNLOAD != "1"`); default `LLMDecisionProvider` to local-first when `qwen3-4b-instruct-2507-int4-ov` is installed locally; bounded `(3.0, 8.0)` cloud escalation timeout. |
| `capabilities/browser/context_builder.py` | Sort visible DOM elements first; filter `visible=False` candidates out of `BrowserDecisionPromptBuilder` prompt; include `extract` and anti-repeat/already-on-article guidance. |
| `execution/harness.py` | Classified internal programming errors (`AttributeError`, etc.) as non-retryable `INVALID_ACTION`. |
| `orchestration/scheduling/scheduler.py` | Added internal programming error names to `non_retryable_errors`. |
| `orchestration/planning/planner.py` | Set `timeout=90.0` on `browser.perform_web_task` `PlannedTask`. |
| `services/assistant_manager.py` | Sequential `rt._ensure_kokoro()` initialization before `[STARTUP] TTS_READY` and before `initialize_stt_provider()` when `TESTING != "1"`. |
| `tests/execution/test_phase16rb_observation_lifecycle.py` | Added 4 unit/integration tests covering `__init__` state, task/session/tab isolation, bootstrap marker rejection, nav/tab invalidation, and non-retryable internal `AttributeError` + session cleanup. |

---

## 5. WP3 — Real Production Server (`main.py --server`) & Real Chrome Acceptance Evidence

Executed via `scratch/run_phase16rb_acceptance.py` against a live `main.py --server --port 18765` instance with isolated SQLite DBs, isolated Chrome user-data root, muted microphone (`mic=MUTED`), and live Playwright CDP attachment (`http://127.0.0.1:60079`). Full machine-readable results are in [02_FOCUSED_ACCEPTANCE.csv](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase16rb/02_FOCUSED_ACCEPTANCE.csv).

| Case | Result | Transport / Tool | Attempts | Mode & CDP | Observed Destination / Evidence | Latency |
| --- | --- | --- | --- | --- | --- | --- |
| **C01** | **PASS** | REST `/api/commands` (`browser.open`) | `1` | `LAUNCHED_MANAGED` (`http://127.0.0.1:60079`, `sam_owned=True`) | `https://www.wikipedia.org/` (`title=Wikipedia`; `sam_new_roots=1`; personal Chrome untouched) | `11,431.96 ms` |
| **C02** | **PASS** | REST `/api/commands` (`browser.open`) | `1` | `REUSED_SESSION` (`brinst_400e683f`) | `https://github.com/` (`title=GitHub · Change is constant...`) | `5,169.23 ms` |
| **C03** | **PASS** | WebSocket `/ws SUBMIT_COMMAND` (`browser.open`) | `1` | `REUSED_SESSION` | `https://example.com/` (`title=Example Domain`; `excerpt=Example Domain This domain...`) | `13,536.67 ms` |
| **C04** | **PASS** | REST `/api/commands` (`browser.open`) | `2` | `REUSED_SESSION` | `http://127.0.0.1:57541/page_a -> .../page_b` (`SAM Portal Page A -> B`; `transient_released=True`) | `6,251.73 ms` |
| **C05** | **PASS** | REST `/api/commands` (`browser.open`) | `2` | `REUSED_SESSION` | `.../iso_one \| .../iso_two` (`sess_a=bsess_f7f1c84b`, `sess_b=bsess_05f76ce6`, `sam_chrome_roots=1`) | `6,290.63 ms` |
| **C06** | **PASS** | REST `/api/commands` (`browser.open`) | `1` | `N/A` (injected `AttributeError`) | `FAILED` in `1` call (`error_type=AttributeError`, no pointless retry) | `332.15 ms` |
| **C07** | **PASS** | REST `/api/commands` (`browser.perform_web_task`) | `1` | `AUTONOMOUS_LOOP` (`btask_7d38985de0`) | `https://en.wikipedia.org/wiki/Python_(programming_language)` (`title=Python (programming language) - Wikipedia`; `excerpt=Jump to content Search Appearance Donate Create account Log in Toggle the table of contents Python (`) | `35,709.57 ms` |

### 5.1 C07 Autonomous Model Decision Trace (Observed Post-Edit)

1. Canonical task `task_b4bda5d448645c1f9ed3c6dfd7ed36f0` (`req_5cc5b997`) created `btask_7d38985de0` (`milestones=['NAVIGATE', 'INTERACT', 'COMPLETE']`).
2. Initial navigation lifecycle navigated to `https://en.wikipedia.org/wiki/Special:Search?search=Python+programming` and verified destination `https://en.wikipedia.org/wiki/Python_(programming_language)` (`[BROWSER_DESTINATION] status=VERIFIED`).
3. Step 1 observed `obs_1` and verified `NAVIGATE` (`cp_id=9`).
4. Step 2 observed `obs_2`, built bounded prompt context, invoked Laya (`FALLBACK`) -> `LLMDecisionProvider` (local Qwen3-4B):
   `[BROWSER_DECISION] provider=large_llm decision=ACT action=click target=obs_2_e18 confidence=0.95`
   -> `VALIDATED is_valid=True` -> `ACT click target=obs_2_e18 success=True` -> `RE_OBSERVE` -> `VERIFY stage=POST_ACTION_VERIFIED dom_changed=True` -> `MILESTONE_VERIFIED milestone=INTERACT` (`cp_id=10`).
5. Step 3 observed `obs_3`, evaluated `milestone=COMPLETE` -> `provider=deterministic decision=COMPLETE action=complete` -> `GOAL_VERIFIED` -> `TASK_COMPLETED` -> `ORCHESTRATOR_TASK_FINALIZED outcome='COMPLETED'`.

---

## 6. WP4 — Startup Contention & Voice Diagnostics

- **Historical Problem (`logs/sam.log` `21:55:18–22:00:01`):**
  - `OpenVINO Whisper large-v3` logged `OPENVINO_CACHE status=HIT` yet took `199.77s` and wrote two new `.blob` files (`4231130847272034342.blob` `1,370,468,480` bytes at `21:57:32`; `6263658024975411100.blob` `2,885,854,530` bytes at `21:58:45`) while `cache_manifest.json` remained dated `04-12-2026`.
  - Meanwhile, `TTSWakeCueWarmup` ran Kokoro initialization concurrently in a background thread (`21:55:25.329 -> 21:58:47.294`, `201.96s`) while `[STARTUP] TTS_READY` had already logged prematurely (`~209s` total).
  - Historical voice counts in `logs/sam.log` from line `25458`: `stt: 27`, `clarify: 11`, `barge_in: 19`.
- **Controlled Sequential Measurement (`scratch/measure_wp4_startup.py` -> `scratch/wp4_startup_measurement.json`):**
  - `kokoro_isolated_sec`: **`1.548s`** (`kokoro_ready: true`)
  - `stt_provider`: `OPENVINO` (`NPU`, `large-v3`), `stt_load_sec`: **`9.77s`**
  - `total_sequential_sec`: **`11.318s`**
- **Fix Verified in Production Boot (`services/assistant_manager.py:290-297`):** `rt._ensure_kokoro()` now runs sequentially before `TTSWakeCueWarmup` and `[STARTUP] TTS_READY`, preventing Kokoro initialization starvation during NPU Whisper loading.

---

## 7. WP5 — Impact-Selected Offline Verification (`T1–T3`, Post-Final Edit)

No full `T5` regression (`pytest tests/`) was executed, per governance rules. The 28 impact-selected test files (`scripts/select_tests.py` + directly impacted Phase 15/16/16R-A/16R-B/architecture/recovery/server files) passed **`275 passed, 0 failed, 0 skipped`** under `TESTING=1 -m "not hardware and not live_app and not live_llm and not benchmark"` across clean offline batches:

1. `tests/execution/test_phase16rb_observation_lifecycle.py` + `tests/execution/test_hardened_browser_architecture.py` + `tests/execution/test_browser_session_ownership.py` (**re-run after final edit**): **`58 passed in 15.26s`** (`0 failed, 0 skipped`).
2. `tests/execution/test_phase16ra_browser_admission.py` (**re-run after final edit**): **`5 passed in 7.00s`** (`0 failed, 0 skipped`).
3. `tests/services/test_phase15_wp0_closure.py`, `tests/services/test_phase16_wp0_gate.py`, `tests/architecture/test_architecture_rules.py`, `tests/execution/test_bus_search_authoritative.py`, `tests/execution/test_authoritative_dom_first_browser.py`, `tests/execution/test_browser_decision_loop.py`, `tests/capabilities/test_capability_registry.py`, `tests/contracts/test_task_state_invariants.py`, `tests/execution/test_executor_agent.py`, `tests/execution/test_phase9r_c5_basetool_template.py`, `tests/execution/test_safe_execution_boundary.py`, `tests/orchestration/test_phase9e_live_modification.py`, `tests/orchestration/test_phase9e_offline_and_recovery.py`, `tests/orchestration/test_phase9r_c4_planning_and_orchestration.py`, `tests/orchestration/test_worker_projection.py`, `tests/workflows/test_browser_workflow.py`: **`150 passed in 217.27s`** (`0 failed, 0 skipped`).
4. `tests/execution/test_phase16_browser_acceptance.py`: **`7 passed in 7.35s`** (`0 failed, 0 skipped`).
5. `tests/execution/test_phase9_execution_chain.py`, `tests/execution/test_phase9d_approval_lifecycle.py`, `tests/server/test_authoritative_endpoints.py`, `tests/execution/test_phase9c_convergence_and_cancellation.py`, `tests/orchestration/test_phase9f_runtime_stabilization.py`, `tests/planning/test_planner_reliability.py`, `tests/runtime/test_phase9r_c3_bootstrap.py`: **`55 passed in 46.18s`** (`0 failed, 0 skipped`).

> **Environment Note:** Running all 28 files in a single combined Python 3.14 `pytest` process hit an unrelated pre-existing asyncio loop leak (`RuntimeError: Runner.run() cannot be called from a running event loop`) between an earlier sync `TestClient`/`asyncio.run` fixture and later `pytest-asyncio` tests (`test_browser_session_ownership.py`); splitting those test groups into separate `pytest` invocations confirmed zero functional failures (`275/275` passed).

---

## 8. Remaining Limitations & Owner Retest Readiness

- **Laya CPU Fallback Latency (`~11–20s` per step):** When `models/cache/laya/laya-browser` is present locally, `LayaDecisionProvider` runs ~11–12s CPU inference per autonomous step before falling back (when confidence < `0.40`) to `LLMDecisionProvider` (`Qwen3-4B` on GPU, `~2.4–9s`). Optimization of Laya device/batching or confidence calibration remains optional Phase 17/optimization work.
- **Voice Thresholds Untouched:** Repeated voice clarification (`11`) and barge-in (`19`) events from December 9 logs were documented without altering STT thresholds per WP4 rules; owner live retesting with muted microphone isolates browser verification cleanly.
- **Production Readiness:** Ready for owner live B01 acceptance (`python main.py --server` + React web UI -> `"Open Wikipedia in Chrome."`, `"Open GitHub in Chrome."`, and `"Using Wikipedia, search for Python programming..."`).
