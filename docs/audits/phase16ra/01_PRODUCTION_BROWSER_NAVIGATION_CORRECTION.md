# Phase 16R-A: Production Browser Admission, Chrome Lifecycle & Basic Navigation Correction

**Date:** 2026-12-09
**Scope:** Phase 16R-A (WP1–WP5) — Correction of Owner Live Failure B01 (`"Open Wikipedia in Chrome."`, `req_bc8ebe1e`, `task_7d2c23233237537da882a4a78a25ff15`, trace `2026-12-09 12:13:06–12:17:18`)
**Acceptance Companion:** [02_FOCUSED_ACCEPTANCE.csv](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase16ra/02_FOCUSED_ACCEPTANCE.csv)

---

## 1. Executive Summary

Owner live acceptance test **B01** (`"Open Wikipedia in Chrome."`) failed on the first production submission because of a chain of six interacting defects spanning deterministic classification, desktop vs. browser planning, fuzzy app resolution, desktop-fallback Chrome spawning, re-entrant resource lock acquisition / state transitions in `BrowserTaskManager`, CDP read-only independent verification, and silent error reporting.

After pre-fix reproduction through FastAPI `/api/commands` (`scratch/repro_b01_before.py` -> `scratch/repro_b01_before.json`), all confirmed source-level causes were resolved without adding any competing agent, router, scheduler, or browser execution authority. All **14/14** WP5 production-path cases (via REST `/api/commands` and WebSocket `SUBMIT_COMMAND`) passed against real headless managed Chrome CDP, isolated storage/profiles, real public sites (`wikipedia.org`, `github.com`, `example.com`), and the deterministic local HTTP portal.

---

## 2. Confirmed Source-Level Root Causes

### 2.1 Before-Fix Reproduction (`logs/sam.log` & `scratch/repro_b01_before.json`)
- **Production trace (`12:13:06–12:17:18`):**
  1. `"Open Wikipedia in Chrome."` (`req_bc8ebe1e`) missed `MainAgent` Layer 1 deterministic routing, entered Qwen OpenVINO cold load (`15.88s`) against a `12.0s` classification timeout, and fell back to `ACTIONABLE_TASK`.
  2. `Planner` heuristic rules (`8.91ms` in production) matched only `https?://...` and `open browser`, falling through to generic `r"^(?:open|launch|start)\s+([\w .-]+)$"` -> `desktop.open_app(app_name="Wikipedia in Chrome")`.
  3. `AppResolver` used `rapidfuzz.process.extractOne(..., scorer=WRatio)` which fuzzy-matched `"wikipedia in chrome"` against `"google chrome"` above threshold, resolving `chrome.exe`.
  4. `capabilities/desktop/app_actions.open_app` only delegated exact `"chrome"`, fell through to raw `subprocess.Popen(["C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"])` twice (popping Chrome's native profile picker), then failed `verify_active_app("Wikipedia in Chrome")`.
  5. Later `149`-char request (`req_cf32dceb`), recovered verbatim from `database/memory.db:conversation_sessions` (`sess_4f638089942e`):
     `"Using Wikipedia, search for the Python programming language and tell me who created it, when it was first released, and provide the source page link."`
     False-triggered `_is_private_preference_query()` via bare `programming\s+language` without requiring personal/preference cues, diverting it into `MEMORY_CLARIFICATION` (`pi_01c8a94a65b0`).
  6. `UnifiedInputPipeline.submit` did not bind `core.request_context.task_scope`, so `providers/llm/gateway.py` defaulted `source="VOICE"` for `TEXT` requests, and `OutcomeEvaluator.finalize_parent()` emitted `summary="Task outcome: FAILED"` with `error_details=null` and no `SAM_RESPONSE` user event for `TEXT` sessions.
- **Controlled pre-fix REST reproduction (`scratch/repro_b01_before.json`):** `req_bf22b5a3` -> `task_24c17f3fc6205d17bcca92e566c78e56` invoked `C:\Program Files\Google\Chrome\Application\chrome.exe` twice, ended `FAILED`, `summary="Task outcome: FAILED"`, `error_details=null`, and the 149-char prompt (`req_80acf685`) routed to `CLARIFICATION_REQUIRED` (`"Local privacy guard prevented cloud escalation for ambiguous preference utterance"`).

### 2.2 Secondary Execution & Verification Defects Exposed During Live Chrome Testing
1. **Re-entrant `ResourceManager` deadlock (`capabilities/browser/tools.py`, `capabilities/browser/task_manager.py`):** Outer `AgentHarness` -> `ToolCallingLayer` locked `['browser.session']` under the canonical step `task_id`; `BrowserTaskManager._build_tool_task_context` built inner primitive calls under `btask_*`, causing a 30s self-deadlock on re-entry.
2. **State machine / field mismatches in `BrowserTaskManager`:** Referenced `.milestones` (instead of `.pending_milestones`), `.state` (instead of `.status`), `PLANNING -> SUCCEEDED` (bypassing `OBSERVING -> CHECKPOINT`), and unknown kwarg `procedural_learning_allowed` on `BrowserTaskResult`.
3. **Missing `BrowserController.get_current_url()` / `get_page_title()` and stale post-disconnect `Page` handles (`capabilities/browser/drivers/controller.py`):** `verify_url_opened` called `self.get_current_url()`, and `get_session_registry()` retained dead Playwright `Page` handles across `ctrl.stop()` / reconnect (`"Event loop is closed! Is Playwright already stopped?"`).
4. **Live CDP verification mismatch (`capabilities/browser/verification.py`, `capabilities/browser/tools.py`):** `BrowserVerifier.verify()` routed `"browser.open"` into desktop Strategy 3 (`verify_active_app("chrome")`, failing headless/unfocused Chrome) instead of read-only CDP URL verification, and `BrowserSearchTool` omitted `actual_url`/`title`/`search_result` from tool output data.
5. **Missing `metadata` in `PipelineRoutingRecord.to_dict()` (`interaction/input_pipeline.py`):** Omitted Layer 1 / fallback / negation telemetry flags.

---

## 3. Exact Modified Files & Fixes

| File | Summary of Changes |
| :--- | :--- |
| [url_normalizer.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/url_normalizer.py) | Added `KNOWN_WEBSITES`, `SEARCH_TEMPLATES`, `extract_website_and_browser()`, `is_browser_target_hint()`, `resolve_navigation_target()`, `looks_like_autonomous_web_task()`, and `extract_browser_search_args()`. |
| [app_resolver.py](file:///c:/Users/kvred/projects/ai-assistant/core/app_resolver.py) | Added `is_known_app()`; rejected web targets upfront in `resolve()`; switched fuzzy matching from `WRatio` to `fuzz.ratio >= 82.0`. |
| [main_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/main_agent.py) | Tightened `_is_private_preference_query()` to require personal/preference ownership cues; expanded Layer 1 `_DETERMINISTIC_ACTION_PATTERNS` for clear website/search/research commands; added Layer 1 explicit negated-command guard; updated `_fallback_classification()` to preserve `negated_command_blocked` and `fallback_domain="browser_navigation"`. |
| [planner.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/planning/planner.py) | Stripped trailing `.!?` in `_match_pattern`; separated `browser.open` (`url` + optional `requested_browser`, `"chrome"` -> `about:blank`), `browser.search`, `browser.perform_web_task`, and `desktop.open_app`; updated missing-parameter clarification checks. |
| [app_actions.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/desktop/app_actions.py) | Rejected web targets in `open_app()`; routed `"chrome"`/`"google chrome"` strictly through `BrowserController` CDP without raw `chrome.exe` spawn fallback. |
| [native.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/desktop/native.py) | Preserved structured `res.get("error")` in `AppLaunchAutomation.execute()` (`None` key bug fixed). |
| [controller.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/controller.py) | Auto-started managed CDP on `_open_url_impl()` disconnect; added thread-safe `get_current_url()` and `get_page_title()`; prevented overwriting `_last_selection_outcome` when `ep_cand` matches already-selected instance; cleared/validated stale Playwright `Page` handles across `stop()` / reconnect; expanded `_SEARCH_ENGINES` from `SEARCH_TEMPLATES`. |
| [browser_lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/drivers/browser_lifecycle.py) | Added `require_account_profile: bool = False` to `resolve_profile()` and `ensure_browser_ready()` so public read-only tasks auto-select the default managed profile without blocking on account selection. |
| [navigation_lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/navigation_lifecycle.py) | Handled `about:` / `chrome:` / `data:` / `javascript:` / `file:` schemes cleanly in `extract_domain()` and failed closed (`NOT_MATCHED`) when `target_domain` is non-empty and `actual_domain` is blank. |
| [tools.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/tools.py) | Propagated `canonical_lock_owner` and canonical step metadata into `BrowserGoal.variables`; passed `require_account_profile=False`; expanded `BrowserSearchTool` verified output (`actual_url`, `url`, `title`, `search_result`, `browser_selection`); marked `NoUsableCDPSession` non-retryable. |
| [task_manager.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/task_manager.py) | Preserved `canonical_lock_owner` in `_build_tool_task_context()`; fixed `pending_milestones`, `status`, valid `PLANNING -> OBSERVING -> CHECKPOINT -> SUCCEEDED` transitions, and `BrowserTaskResult` fields for direct verified navigation/search. |
| [verification.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/verification.py) | Updated `BrowserVerifier.verify()` so `browser.open` / `browser.search` perform independent read-only CDP URL verification via `BrowserController` while preserving bus-search record verification invariants. |
| [harness.py](file:///c:/Users/kvred/projects/ai-assistant/execution/harness.py), [scheduler.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/scheduling/scheduler.py), [outcome_evaluator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/outcome_evaluator.py) | Classified `InvalidTargetError`, `AppLaunchError`, and `NoUsableCDPSession` as non-retryable; populated `error_details`, explicit error summaries, and `TEXT` `SAM_RESPONSE` user events in `OutcomeEvaluator`. |
| [input_pipeline.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/input_pipeline.py) | Bound `core.request_context.task_scope` across classification & dispatch so `TEXT` provenance stays `"TEXT"` at the LLM gateway; included `metadata` in `PipelineRoutingRecord.to_dict()`. |
| [test_phase16ra_browser_admission.py](file:///c:/Users/kvred/projects/ai-assistant/tests/execution/test_phase16ra_browser_admission.py) | Added Phase 16R-A regression suite (WP1–WP4). |

---

## 4. Before / After Production-Path Evidence

- **Before (`Open Wikipedia in Chrome.` via `/api/commands`):**
  - MainAgent (cold Qwen timeout `12s` in production trace; heuristic/fallback): `ACTIONABLE_TASK`
  - Plan: `desktop.open_app(app_name="Wikipedia in Chrome")`
  - Execution: 2x `C:\Program Files\Google\Chrome\Application\chrome.exe` spawns (native profile picker), `FAILED`, `summary="Task outcome: FAILED"`, `error_details=null`.
- **After (`Open Wikipedia in Chrome.` via `/api/commands` with unloaded `MainAgent._local_routing_runtime = None`):**
  - MainAgent (`C01`): `NEW_TASK` (`L1_DETERMINISTIC`)
  - Plan: `browser.open({"url": "https://www.wikipedia.org"})` (with `"requested_browser": "chrome"` preserved in pre-validation normalized target args)
  - Browser Lifecycle: `LAUNCHED_MANAGED`, `sam_owned=True`, personal Chrome PIDs untouched (`C04`)
  - Executions / Verifier: `1` invocation -> independent CDP observation `actual_url=https://www.wikipedia.org/; title=Wikipedia` -> `COMPLETED` (`10815.43ms` end-to-end including headless Chrome startup).
- **149-char Historical Query (`Using Wikipedia, search for the Python programming language...`):**
  - `_is_private_preference_query` -> `False`; MainAgent -> `ACTIONABLE_TASK` (`L1_DETERMINISTIC`); Planner -> `browser.perform_web_task(site="wikipedia", ...)`.
- **WS `SUBMIT_COMMAND` + Session Reuse + Fresh Launch + Profile Picker:**
  - `C03` (`"Open https://example.com in Chrome."` over WS `/ws` `SUBMIT_COMMAND`): `REUSED_SESSION` -> `https://example.com/` -> `COMPLETED`.
  - `C05` (after `ctrl.stop()` Playwright disconnect): reconnected cleanly (`REUSED_SESSION`) -> deterministic local portal `/reused_ok` -> `COMPLETED`.
  - `C06` (after `lm.shutdown_all_managed()`): fresh `LAUNCHED_MANAGED` (`127.0.0.1:63851`) -> `/fresh_launch` -> `COMPLETED`.
  - `C12` (account-specific profile): `/api/browser/interactions/pending` -> `/api/browser/interactions/resolve` -> persisted `sam_work`.
  - `C13` (simulated `NoUsableCDPSession`): `1` attempt (no blind retries), `FAILED`, `primary_error="Simulated attachment failure: Chrome CDP unreachable"`.
  - `C14` (`about:blank` observation against `https://example.com`): `nav_ok=False`, `verif_status="NOT_MATCHED"`.

---

## 5. Verification Summary

- **WP5 Server + Real-Chrome Acceptance (`scratch/run_phase16ra_acceptance.py`):** **14 / 14 passed** (details in [02_FOCUSED_ACCEPTANCE.csv](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase16ra/02_FOCUSED_ACCEPTANCE.csv)).
- **Targeted Impact-Selected Offline Suite (`pytest`, 12 test files / `T1`–`T3`):** **98 passed in 157.80s** (zero skipped/failed) across:
  - `tests/execution/test_phase16ra_browser_admission.py` (5 cases: WP1 routing/planner distinctions, WP1 AppResolver fuzzy guard, WP2 profile selection & blank-dest fail-closed, WP3/WP4 provenance `source="TEXT"` + error details + `SAM_RESPONSE`, WP3 unloaded-model Layer 1 & timeout fallback)
  - `tests/services/test_phase15_wp0_closure.py`, `tests/services/test_phase16_wp0_gate.py`
  - `tests/architecture/test_architecture_rules.py`, `tests/architecture/test_unified_execution_authority.py`, `tests/architecture/test_conversation_task_arbitration.py`
  - `tests/execution/test_phase16_browser_acceptance.py`, `tests/execution/test_production_browser_routing.py`, `tests/execution/test_bus_search_authoritative.py`
  - `tests/orchestration/test_phase9e_offline_and_recovery.py`
  - `tests/server/test_websocket_bridge.py`, `tests/server/test_authoritative_endpoints.py`
- *Note:* Per `AGENTS.md` / `docs/TESTING.md`, full `T5` offline regression was NOT run; historical full baseline (`1,944 passed`, `scratch/pytest_9f_final.xml`) remains separate historical context.
- **Remaining Limitations:**
  - `C01`–`C11` automated server probes ran Chrome with `headless=True` for desktop isolation; headed interactive window rendering & manual owner B01 acceptance (`python main.py --server` + React UI) awaits owner live retest.
  - `C08` (`desktop.open_app` Notepad) and `C13` (simulated attachment failure) used test-scoped mocks for OS Notepad launch and CDP unavailability respectively.
  - Non-navigation multi-step autonomous research (`browser.perform_web_task`, e.g., the 149-char Wikipedia extraction query) was verified through admission and deterministic planning in Phase 16R-A; full multi-step execution remains governed by Phase 16 `BrowserTaskManager`.
