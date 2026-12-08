# SAM — Phase 9A: Isolated Test & Benchmark Baseline

**Audit Date:** 2026-11-25  
**Repository Baseline:** Branch `agents-hardening`, Commit `356c5321192bb27d82ffa37c46baff514750006b`  
**Runtime Versions:** Python `3.14.3` (`agent\Scripts\python.exe`), Node `v24.14.0`, npm `11.9.0`  
**Isolation Configuration:** `$env:SAM_DATABASE_PATH` & `$env:SAM_DATA_DIR` redirected to `$env:TEMP\sam_phase9a_audit\*`; `$env:TESTING = '1'`; Windows Python 3.14 native DLL preload (`import win32api, win32gui, grpc, greenlet`). Production `database/memory.db` untouched.

---

## 1. Summary of Executed Isolated Suites

| Suite / Command | Scope | Passed | Failed | Errors / Notes | Status |
| :--- | :--- | :---: | :---: | :--- | :--- |
| **Frontend Vitest + Vite** | `npm --prefix frontend test; npm --prefix frontend run build` | 52 | 0 | 8/8 test files green; `tsc && vite build` succeeded (`396.76 kB`) | **TEST VERIFIED (PASS)** |
| **Tauri Rust Check** | `cargo check --manifest-path src-tauri/Cargo.toml --offline` | — | 1 build error | `tauri-build` failed: `resource path 'binaries\sam-backend' doesn't exist` | **TEST VERIFIED (FAIL)** |
| **Phase 7/8/9 & Readiness** | `test_phase9_*`, `test_orb_projection`, `test_recovery_invalid_admission`, `test_server_{fresh_startup,readiness}`, `test_phase8_*`, `test_orchestrator_phase7` | 108 | 8 | All 8 failures in `test_orchestrator_phase7.py`; 100% Phase 8/9/Orb/Server readiness passed | **TEST VERIFIED (PARTIAL)** |
| **Core Contracts & Server** | `tests/contracts`, `tests/routing`, `tests/planning`, `tests/security`, `tests/pipelines`, `tests/server`, `tests/capabilities` | 298 | 1 | `test_canonical_to_graph_mapping_completeness` failed (`PARTIALLY_COMPLETED`) | **TEST VERIFIED (PARTIAL)** |
| **Voice, Providers & Verifier** | `test_frontend_audio_architecture`, `test_voice_{foundation,session}`, `test_audio_hardware_ownership`, `test_llm_gateway*`, `test_openwakeword*`, `test_executor_agent`, `test_verifier*`, `test_safe_execution_boundary`, `test_orchestrator_verification_gate`, `test_permissions_shadow_mode`, `test_whatsapp_resolution_remediation` | 115 | 0 | 1 `laya` checkpoint temperature `RuntimeWarning`; daemon `TTSRuntime` log stream noise on exit | **TEST VERIFIED (PASS)** |
| **Database Isolation** | `tests/database/test_database_isolation.py` | 0 | 0 | Collection `ImportError`: circular import (`memory/__init__` <-> `core/__init__` / `context_assembler.py`) | **TEST VERIFIED (COLLECTION ERROR)** |
| **Core, Orchestration, Arch** | `tests/core`, `tests/orchestration`, `tests/architecture` | 541 | 35 | Legacy `process_turn`/`TaskScheduler` mocks + contract neutrality + waiting/spotify checks | **TEST VERIFIED (PARTIAL)** |
| **Hardening, Packaging, STT, Memory, Runtime** | `tests/hardening`, `tests/packaging`, `tests/stt`, `tests/memory`, `tests/runtime/test_{r1_runtime_smoke,runtime_startup,e2e_scenarios}` | 270 | 8 | 7 failures in `tests/hardening/`, 1 in `test_r1_runtime_smoke.py`; all `packaging`, `stt`, `memory` passed | **TEST VERIFIED (PARTIAL)** |
| **Workflow, E2E UX & Drivers** | `test_orchestration_reliability`, `test_agent_activity_task_ux`, `test_platform_discovery`, `test_production_browser_routing`, `test_desktop_drivers` | 28 | 3 | 2 in `test_orchestration_reliability`, 1 in `test_production_browser_routing` (`TaskGraph.tasks` removed) | **TEST VERIFIED (PARTIAL)** |
| **SQLite Benchmark** | `agent\Scripts\python.exe scripts/benchmark_phase8.py` | — | — | Exit 0 (`100` claims / `4` workers in `1.307s`; `p50=17.48ms`, `p95=69.06ms`, `remaining_active_claims=0`) | **TEST VERIFIED (PASS)** |

**Total Isolated Test Accounting (Executed):**
- **Frontend:** `52 passed, 0 failed` (`8/8` test files)
- **Python Executed Assertions:** `1,360 passed, 55 failed` across `1,415` executed test cases, plus `1` collection `ImportError` (`tests/database/test_database_isolation.py`).

---

## 2. Detailed Breakdown of Observed Failures & Root Causes

### 2.1 Production Bugs Surfaced by Tests
1. **`tests/contracts/test_task_state_invariants.py::TestStateMappingsAndOwnership::test_canonical_to_graph_mapping_completeness`**:
   - Error: `AssertionError: Missing graph mapping for PARTIALLY_COMPLETED`.
   - Root cause: `TaskStateEnum.PARTIALLY_COMPLETED` and `TaskStateEnum.OUTCOME_UNKNOWN` in `contracts/task_state.py` were not added to `CANONICAL_TO_GRAPH_STATUS_MAP` (`L175-189`).
2. **`tests/database/test_database_isolation.py` (Collection Error)**:
   - Error: `ImportError: cannot import name 'MemoryContextBundle' from partially initialized module 'memory.layered_memory_manager'`.
   - Root cause: Import cycle `memory/__init__.py` -> `memory/layered_memory_manager.py:33` -> `core/task_state_store.py` -> `core/__init__.py:6` -> `core/context_assembler.py:54` -> `memory.layered_memory_manager`.
3. **`cargo check --manifest-path src-tauri/Cargo.toml --offline`**:
   - Error: `resource path 'binaries\sam-backend' doesn't exist`.
   - Root cause: `tauri-build` validates release bundle resource path unconditionally when unbuilt.
4. **Live Cloud LLM Errors During Fallback Tests**:
   - During unmocked planning/embedding calls (`test_orchestrator_phase7.py`, `test_orchestration_reliability.py`, `test_ambiguous_contact_resumption.py`), gateway failed over across `OPENROUTER` (`401`), `GEMINI` (`400 INVALID_ARGUMENT`), and `OPENAI` (`429 RATE_LIMIT`). When `Planner._try_heuristic_plan()` had no match (e.g., `"Send email"`), `Planner.plan()` raised `PlanValidationError`, breaking `modify_task()` offline.

### 2.2 Phase 7/8 -> Phase 9 Drift Failures (Test Expectation vs New Runtime)
1. **`tests/execution/test_orchestrator_phase7.py` (8 failures)**:
   - `test_queued_task_survives_restart_and_is_reconstructed`, `test_interrupted_pre_invocation_attempt_resets_safely`, `test_interrupted_post_invocation_attempt_strictly_preserves_outcome_unknown`, `test_scenario_4_interrupted_execution_recovery`, `test_scenario_6_restart_recovery_multi_task`: Phase 9 `recover_durable_queue()` requires valid durable admission (`REQUEST_ACCEPTED` + `plan_id`) and otherwise transitions records to `WAITING_FOR_USER` / `OUTCOME_UNKNOWN` with action `REVIEW_REQUIRED` (`Recovery blocked: missing or invalid durable admission`).
   - `test_final_task_result_mapping_to_canonical_state`: Still asserted pre-Phase-9 `OUTCOME_UNKNOWN -> TaskStateEnum.FAILED`; Phase 9 correctly maps to `TaskStateEnum.OUTCOME_UNKNOWN`.
   - `test_task_modification_updates_parameters_and_triggers_replanning`: Failed in offline LLM `PlanValidationError`.
   - `test_scenario_2_simple_desktop_task_lifecycle`: Mocked `scheduler.tool_calling_layer`, whereas Phase 9 routes `parent_task_id` nodes through `ExecutionAgent -> AgentHarness` (which also caused `MagicMock` `StepExecutionReport` validation failure) and real `VerifierAgent` (`spotify` verifier returned `OUTCOME_UNKNOWN`).
2. **`tests/core` / `tests/orchestration` / `tests/architecture` (35 failures)** & **`tests/hardening` (7 failures)**:
   - Tests such as `test_phase2c_canonical_routing.py`, `test_phase3_barge_in.py`, `test_phase_c_orchestration.py`, `test_conversation_task_router.py`, `test_executive_agent_boundary.py`, `test_ambiguous_contact_resumption.py` assert legacy calls (`Orchestrator.process_turn`, `TaskScheduler.create_task`, `ExecutiveAgent._start_goal_execution`), which Phase 9 bypassed/replaced with `MainAgent -> Orchestrator.submit_task`.
3. **`test_orchestration_reliability.py` & `test_production_browser_routing.py` (`TaskGraph.tasks`)**:
   - Tests assert `len(graph.tasks) >= 1`, raising `AttributeError: 'TaskGraph' object has no attribute 'tasks'`.

---

## 3. Isolated Hardware Benchmark (`scripts/benchmark_phase8.py`)

**[TEST VERIFIED]** Measured on local workstation (`Python 3.14.3`, `8` logical CPUs, `33,957,662,720` bytes RAM):
- **4x `TaskStateStore` cold bootstrap:** `87.68 ms`
- **100 SQLite atomic dispatch claims + finalizations (4 worker threads):** `1.307s` wall time
- **Claim latency:** `p50 = 17.48 ms`, `p95 = 69.06 ms`
- **Process RSS memory:** `82.5 MB` before -> `83.8 MB` active -> `83.3 MB` after shutdown (`0` leaked claims)

---

## 4. Suites Explicitly Classified as `NOT RUN` (Isolation / Safety Boundary)

To satisfy strict verification-only rules (no live external transactions, WhatsApp sends, real desktop GUI/browser side-effects, or audio hardware mutation), the following suites were **NOT RUN** during this audit:
- Live Browser / Chrome CDP tests: `tests/execution/test_authoritative_dom_first_browser.py`, `test_browser_decision_loop.py`, `test_browser_session_ownership.py`, `test_bus_search_authoritative.py`, `test_context_aware_browser_automation.py`, `test_generic_browser_automation.py`, `test_hardened_browser_architecture.py`, `tests/workflows/test_browser_workflow.py`, `tests/workflows/test_search_routing.py`.
- Live WhatsApp / Spotify desktop integration tests: `tests/whatsapp/`, `tests/workflows/test_whatsapp_*.py`, `tests/workflows/test_spotify_*.py`.
- Full native desktop E2E / live mic & vision hardware tests: `tests/e2e/test_desktop_native_e2e.py`, `tests/e2e/test_migrated_system_e2e.py`, `tests/services/test_audio_service.py`, `tests/services/test_stt_large_v3.py`, `tests/services/test_stt_startup_resolution.py`, `tests/services/test_wake_diagnostics.py`, `tests/services/test_vision_service.py`.
