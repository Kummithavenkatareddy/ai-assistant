# Phase 9R-C1 — Executive Summary & Regression Baseline (`08_PHASE_9RC1_EXECUTIVE_SUMMARY.md`)

**Date:** 2026-11-26  
**Branch / Base Commit:** `agents-hardening` (`33e50d47c2adc95a9a0c6349118d19cc6cd5125f`)  
**Decision:** **Phase 9R-C1 COMPLETE — Ready for Controlled Phase 9R-C2 Legacy Retirement**

---

## 1. Key Outcomes Delivered

1. **Repository & Packaging Reproducibility:**
   - Verified `git ls-files -- scratch/chrome_profile/` = **`0`** (506 `D` + 1 `R` already staged in Git index; **529** local files preserved intact).
   - Relocated all **7** first-party modules (`1,385` LOC) from git-ignored `models/resource_manager/` to tracked [`providers/resource_manager/`](file:///c:/Users/kvred/projects/ai-assistant/providers/resource_manager/__init__.py), updated all **6** internal importers plus [`build_packaging/sam-backend.spec`](file:///c:/Users/kvred/projects/ai-assistant/build_packaging/sam-backend.spec), and verified clean-clone subprocess imports without `models/`.
2. **Hermetic Persistence Concurrency & Recipient Provenance:**
   - Added collection/import-time isolation (`_ensure_collection_time_isolation`, `pytest_configure`/`pytest_unconfigure`) in [`tests/conftest.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/conftest.py).
   - Added thread-safe shared `:memory:` locking & eviction (`get_sqlite_lock`, `reset_in_memory_connections`) and `file:` URI production-dir fail-closed checks in [`persistence/database.py`](file:///c:/Users/kvred/projects/ai-assistant/persistence/database.py) + [`core/task_state_store.py`](file:///c:/Users/kvred/projects/ai-assistant/core/task_state_store.py).
   - Closed caller provenance gaps across [`core/unified_input_pipeline.py`](file:///c:/Users/kvred/projects/ai-assistant/core/unified_input_pipeline.py), [`execution/tools/calling_layer.py`](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/calling_layer.py), and [`security/permission_manager.py`](file:///c:/Users/kvred/projects/ai-assistant/security/permission_manager.py) (`FORBIDDEN_CALLER_FLAGS`, context `input_source` propagation, `_TRUSTED_IDENTITY_SOURCES`).
3. **Memory Schema Conflict Reproduced Without Premature Refactor:**
   - Documented `MemoryManager` vs `LayeredMemoryManager` `episodic_memories` collision under isolated `%TEMP%` SQLite DBs in [`03_MEMORY_SCHEMA_CONFLICT_AND_REMEDIATION.md`](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase9r_c1/03_MEMORY_SCHEMA_CONFLICT_AND_REMEDIATION.md) & [`tests/memory/test_memory_schema_conflict_9rc1.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/memory/test_memory_schema_conflict_9rc1.py) (fresh startup unblocked).
4. **All Historical Barge-In (`7`) & WhatsApp Hardening (`3`) Failures Eliminated:**
   - [`tests/core/test_phase3_barge_in.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/core/test_phase3_barge_in.py) restored to **32 passed / 32 total** (`0` failed), adding genuine `TranscriptQualityGate` + `IntentionalSpeechGate` noise/silence coverage.
   - All **3** legacy WhatsApp hardening failures migrated onto canonical `Orchestrator -> DeterministicScheduler -> ExecutionAgent -> AgentHarness -> ToolCallingLayer -> ApprovalManager -> Fake Adapter -> VerifierAgent` (`0` remaining `ActionExecutor` callers in `tests/`).
5. **AST Architecture Safeguards & `9R-C2` Readiness:**
   - Enforced zero unauthorized legacy imports (`REVIEWED_LEGACY_IMPORT_ALLOWLIST` across 457 non-test Python files), security boundary purity, hardcoded DB literal ban, `BaseTool.execute` override guard, zero `models.resource_manager` imports, and Tarjan SCC non-growth (`3` SCCs, max `118`) in [`tests/architecture/test_architecture_rules.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py).

---

## 2. Exact Executed Verification Matrix

| Check | Exact Command / Scope | Result | Duration | Notes |
|---|---|---|---|---|
| **Full Backend Suite Collection** | `pytest tests/ --collect-only -q` | **`1,882` collected**, **`0` errors** | `7.14s` | +31 tests added over `1,851` `9R-C0` baseline |
| **Canonical Phase 9D + 9R-C0 + 9R-C1 Regression Suite (`task-1269`)** | `tests/{security,contracts,database,memory,routing,pipelines,server,providers}`, 19 canonical `tests/architecture/*` files, `tests/runtime/{test_e2e_scenarios,test_runtime_startup,test_server_fresh_startup,test_server_readiness}.py`, `tests/core/test_phase3_barge_in.py`, `tests/hardening/test_whatsapp_*.py`, `tests/execution/{test_phase8*,test_phase9*,test_desktop_drivers}.py`, `tests/whatsapp/test_whatsapp_desktop_fixes.py`, `tests/services/{test_phase9c_voice_decoupling,test_tts_debug_audio_control}.py` | **`780 passed`**, `0` failed, `0` skipped, `0` errors | `342.62s` (`5m 42s`) | Zero failures across all canonical Phase 9D, 9R-C0, and 9R-C1 tests |
| **WP1–WP6 Targeted Suite (`task-1193`)** | `9R-C1` new suites (persistence, provenance, memory schema, resource_manager) + `test_phase3_barge_in.py` + `test_whatsapp_*.py` + `test_architecture_rules.py` | **`82 passed`**, `0` failed, `0` skipped | `58.26s` | 100% pass across all restored, migrated, & new tests |
| **Broadest Safe Offline Backend Sweep (`task-1289`)** | `pytest tests/ -m "not hardware and not live_app and not live_llm and not benchmark" -q --tb=line` | Collected **`1,882`** / Selected **`1,880`** / Deselected **`2`** -> **`1,805 passed`**, **`75 failed`**, **`2 errors`**, `0` skipped, `0` xfailed | `965.40s` (`16m 05s`) | Excluded only the 2 native `sam-desktop.exe` binary checks in `test_desktop_native_e2e.py`. Detailed failure triage below. |
| **Standalone Routing Re-Check (`task-1311`)** | `pytest tests/routing/test_main_agent_task_control.py -q` | **`4 passed`**, `0` failed | `5.60s` | Confirms `test_cancellation_without_active_task_triggers_clarification` failure inside `task-1289` was singleton pollution from prior legacy tests |
| **Guarded 15-Scenario Dynamic Probe (`task-1248`)** | `run_probe_9rc1.py` (isolated `%TEMP%` DB, live UIA patched to fail, mocked LLM/TTS) | **`PROBE_SCENARIOS=15_PASSED`**, `SQLITE_CONNECT_COUNT=684`, **`PROD_TOUCHES=0`** | ~8s | All 15 runtime scenarios + startup recovery passed with 0 prod DB opens |
| **Frontend Vitest Unit Suite (`task-1111`)** | `frontend/`: `npm test -- --run` (`9` test files) | **`55 passed`**, `0` failed | `6.68s` | Verified on final tree |
| **Frontend Production Build (`task-1111`)** | `frontend/`: `npm run build` (`tsc && vite build`) | **Passed** (`dist/assets/index-C0yq8EOI.js 401.15 kB`) | `5.86s` | Zero TS/Vite errors |

---

## 3. Broad Sweep (`task-1289`: 75 Failures, 2 Errors) Honest Triage

None of the `75` failures or `2` errors in the full 1,880-test sweep occur inside the canonical `780`-test regression baseline (`task-1269`) or `9R-C0`/`9R-C1` verification suites:

1. **Legacy Pre-9C/9D Module & Mock Suites (~49 tests + 2 WinError 32 teardown errors):** Tests targeting retired modules (`ExecutiveAgent`, `TaskScheduler`, `FastRouter`, `ConversationTaskRouter._last_routing_decision`) or obsolete Phase 7 `TaskGraph.tasks` / unmocked offline Planner expectations (`test_executive_agent_boundary.py` [4], `test_conversation_task_router.py` [2], `test_g6_waiting_for_user_timeout.py` [1], `test_spotify_driver_boundary.py` [1], `test_r1_runtime_smoke.py` [1], `test_phase2c_canonical_routing.py` [7], `test_phase3_2_reliability_hardening.py` [1], `test_deterministic_latency.py` [2], `test_ambiguous_contact_resumption.py` [3], `test_orchestrator_phase7.py` [13 + 2 errors], `test_orchestrator_verification_gate.py` [7], `test_phase_c_orchestration.py` [10], `test_orchestration_reliability.py` [2], `test_production_browser_routing.py` [1], `test_spotify_workflow.py` [1], `test_stt_large_v3.py::test_16` [1]). Scheduled for `9R-C2` / `9R-C9` cleanup/migration.
2. **Pre-Phase-9B Direct `tool.execute()` Capability Assertions (`9` tests):** `test_spotify_selection_contract.py` [3], `test_whatsapp_confirmation_integrity.py` [1], `test_whatsapp_workflow.py` [3], `test_desktop_native_e2e.py::test_e2e_dynamic_risk_file_modification_diff` [1], and `test_oct13_defect_regressions.py::test_individual_validated_contact` [1].
3. **Environment / Test-Drift (`8` tests):** `test_browser_decision_loop.py` [4], `test_browser_session_ownership.py` [1 — expects `'Profile 10'`], `test_generic_browser_automation.py` [1], `test_spotify_engineering_fix.py` [1], and `test_frontend_audio_architecture.py::test_04` [1 — mock missing `should_abort` kwarg added in `9R-C0`].
4. **Cross-Test Singleton Leakage (`1` test):** `tests/routing/test_main_agent_task_control.py::test_cancellation_without_active_task_triggers_clarification` fails only after prior unisolated legacy tests leave state in `PendingInteractionManager`/`TaskStateStore`; passes **4/4** in `task-1269` and `task-1311`.
