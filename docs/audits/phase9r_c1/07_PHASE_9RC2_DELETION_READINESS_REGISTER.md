# Phase 9R-C1 — Phase 9R-C2 Legacy Deletion Readiness Register (`07_PHASE_9RC2_DELETION_READINESS_REGISTER.md`)

**Date:** 2026-11-26  
**Status:** Ready-for-`9R-C2` Baseline (verified via static AST across 3,148 non-test Python files and full `tests/` scan). **Zero legacy production modules were deleted in Phase `9R-C1`.**

---

## 1. Complete Retirement Target Inventory & Exact Remaining References

| Legacy Module / Directory | Non-Test Importers (`task-1060.log` AST) | Test File Importers (Static `tests/` AST) | Legacy Script Importers | Reachable from `main.py` / `server/`? | Phase `9R-C2` Prerequisite & Safe Sequence |
|---|---|---|---|---|---|
| `core/executive_agent.py` (`ExecutiveAgent`) | `core/confirmation_manager.py:572` (`def resolve_confirmation`), `core/task_scheduler.py:1841,1864` | **18** test files | `runtime_hardening_smoke_test.py`, `smoke_test_hardware_spotify_real.py`, `smoke_test_production_main_pipeline.py`, `verify_real_hardware_transport.py`, `verify_spotify_acceptance_real.py` | **No (`0` active calls)** | Clean `core/confirmation_manager.py:resolve_confirmation` fallback & migrate remaining `18` legacy tests |
| `core/task_scheduler.py` (`TaskScheduler`) | `core/agent_pool.py` (4 methods), `core/harness/harness.py:15` | **17** test files | **9** smoke scripts (`scripts/*`) | **No (`0` active calls)** | Extract/retire legacy `core/agent_pool.py` `TaskStatus` usage; archive/migrate scripts & tests |
| `core/harness/harness.py` (`SamHarness`) & `core/harness/__init__.py` | `core/orchestrator.py:1788` (`_get_harness` lazy helper), `core/conversation_manager.py:1198` (`format_app_display_name`) | **1** test file (`tests/architecture/test_deterministic_app_execution.py`) | None | **No (`0` active calls; `_get_harness` is dead helper)** | Move `format_app_display_name` to a canonical utility; remove `Orchestrator._get_harness` + dead `process_turn()` |
| `services/action_executor.py` (`ActionExecutor`) | `services/assistant_manager.py:9` (legacy `execute_last_intent` helper only) | **`0` test files** (migrated in `9R-C1` WP4!) | None | **No (`0` active calls; also broken at L353 `NameError: active_goal`) | Clean dead `ActionExecutor` import from `services/assistant_manager.py` -> immediate deletion |
| `core/fast_router.py` | `core/orchestrator.py:38`, `core/conversation_manager.py:119`, `core/conversation_task_router.py:1244`, `core/harness/harness.py:14`, `core/intent_router.py:7`, `core/task_scheduler.py:22` | **11** test files | `verify_execution_flow_smoke.py`, `verify_real_hardware_transport.py`, `verify_spotify_acceptance_real.py` | Only unused module import / dead helpers | Strip unused imports in `orchestrator.py` + `conversation_manager.py` + `conversation_task_router.py`, migrate router tests |
| `core/intent_router.py` | `core/workflow_planner.py:67` | **`0` test files** | None | **No** | Delete right after/with `core/workflow_planner.py` |
| `core/llm_router.py` | `providers/llm/gemini_client.py:146` (`_get_conversation_context`, `_get_working_memory_context`), `core/workflow_engine.py:370`, `services/assistant_manager.py:10,716` | **1** test file (`tests/orchestration/test_llm_router.py`) | None | `gemini_client.ask_gemini` fallback helper only | Extract context helpers to `core/context/` or `memory/` before deleting `core/llm_router.py` |
| `core/multi_level_decision_router.py` | `core/conversation_task_router.py:1500`, `core/task_scheduler.py:1603` | **3** test files | None | **No** | Decouple `conversation_task_router.py` (`sanitize_prompt`), delete with `core/task_scheduler.py` |
| `core/workflow_engine.py`, `core/workflow_planner.py`, `core/workflow_context.py` | Internal (`workflow_engine` <-> `workflow_context`), `core/workflow_planner.py` | **`0` test files** | None | **No** | Immediate safe batch deletion alongside `core/intent_router.py` |
| `workflows/whatsapp/langgraph_workflow.py` | `core/orchestrator.py:1943` (`create_workflow` dead method) | **`0` test files** | None | **No** | Strip `Orchestrator.create_workflow` -> immediate safe deletion (unlocks dropping `langgraph` dep) |
| `core/coordinator/` (`Coordinator`, `FastRouter`, etc.) | `core/integration/runtime.py:35-37`, `core/planner/planner.py:230` (`FAST_ACTION_PATTERNS` only) | **3** test files (`test_coordinator_and_delegation.py`, `test_migrated_system_e2e.py`, `test_human_in_the_loop_approvals.py`) | None | **No (`core/integration/` is offline test harness only)** | Extract `FAST_ACTION_PATTERNS` into `core/planner/`, retire `Coordinator` + `core/integration/` harness |
| `core/orchestrator.py:process_turn()` | Internal dead legacy method on `Orchestrator` | `test_14` checks `assert_not_called` (mock target only — remove check during `9R-C2`) | None | **No (`0` production callers)** | Delete `process_turn()` & `create_workflow()` methods on `Orchestrator` cleanly |

---

## 2. Immediate `9R-C2` Execution Order (Lowest Blast Radius First)

1. **Wave 1 (`0` test callers, `0` prod callers):** Delete `core/workflow_context.py`, `core/workflow_engine.py`, `core/workflow_planner.py`, `core/intent_router.py`, and strip `Orchestrator.create_workflow` + delete `workflows/whatsapp/langgraph_workflow.py`. Clean `services/assistant_manager.py` legacy `ActionExecutor` reference and delete `services/action_executor.py`.
2. **Wave 2 (`0` prod reachability, small helper extractions):** Extract `format_app_display_name` -> strip `Orchestrator._get_harness` -> delete `core/harness/`. Extract context helpers from `core/llm_router.py` -> clean `gemini_client.py` & `assistant_manager.py` -> delete `core/llm_router.py`. Extract `FAST_ACTION_PATTERNS` -> retire `core/coordinator/`.
3. **Wave 3 (`test` + `script` migrations):** Migrate/tag `core/executive_agent.py`, `core/task_scheduler.py`, `core/fast_router.py`, and `core/multi_level_decision_router.py`, then delete all four modules plus `Orchestrator.process_turn()`.
4. **AST Safeguard Enforcement:** Remove corresponding rows from `REVIEWED_LEGACY_IMPORT_ALLOWLIST` in [`tests/architecture/test_architecture_rules.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py) in the exact same `9R-C2` commits so zero orphan imports survive.
