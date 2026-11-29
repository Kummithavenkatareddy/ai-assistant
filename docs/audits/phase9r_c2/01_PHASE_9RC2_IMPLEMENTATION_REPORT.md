# SAM Phase 9R-C2 — Implementation Report
## Controlled Legacy Authority Retirement, Duplicate Implementation Removal & Canonical Runtime Preservation

**Phase:** `9R-C2`  
**Date:** 2026-11-26  
**Branch:** `agents-hardening`  
**Base Commit:** `33e50d47c2adc95a9a0c6349118d19cc6cd5125f`  
**Git Shortstat (cumulative `9R-C0`/`C1`/`C2` working tree):** `128 files changed, 3,091 insertions(+), 20,186 deletions(-)`

---

## 1. Phase Objective

Phase 9R-C2 is the first substantial legacy code retirement batch in the 9R-C consolidation sequence. Its mandate was to eliminate all execution authorities, scheduler implementations, routing layers, and integration harnesses that were superseded by the canonical production runtime established during Phases 9R-C0 and 9R-C1, without breaking any production path, security invariant, or meaningful behavioral test.

The phase was executed in four numbered sub-waves plus a preparatory hygiene wave:

| Wave | Label | Scope |
|---|---|---|
| `9R-C2.0` | Pre-deletion hygiene | Test fixture isolation, singleton teardown, conftest hardening |
| `9R-C2.1` | Zero-import-caller deletions | Workflow triad + ActionExecutor + infrastructure shim |
| `9R-C2.2` | Helper-extraction deletions | Harness, LLM router, Coordinator package, Integration package |
| `9R-C2.3` | Major authority retirement | ExecutiveAgent, TaskScheduler, FastRouter, MultiLevelDecisionRouter |

---

## 2. Wave 9R-C2.0 — Pre-Deletion Hygiene & Fixture Isolation

Before any module was deleted, singleton pollution between test suites was identified as a risk factor that could cause false negatives during post-deletion verification. The following hardening was applied:

### 2.1 `tests/conftest.py` — `_cleanup_test_singletons()` Teardown

Added a `_cleanup_test_singletons()` teardown function called at the end of every test that sets the `isolate_env` fixture. It explicitly resets module-level singletons and forces `gc.collect()` to release OS handles:

**Modules reset:**
- `core.orchestrator` — `_orchestrator_singleton`
- `core.task_state_store` — `_task_state_store_singleton`
- `core.pending_interaction` — `_pending_interaction_manager_singleton`
- `core.confirmation_manager` — `_confirmation_manager_singleton`
- `core.session.manager` — `_session_manager_singleton`
- `security.approval_manager` — `_approval_manager_singleton`
- `security.capability` — `_capability_signer_singleton`
- `persistence.database` — open in-memory connection pool

**Problem resolved:** `tests/routing/test_main_agent_task_control.py::test_cancellation_without_active_task_triggers_clarification` previously failed only when run after legacy integration suites that left stale `PendingInteractionManager` and `TaskStateStore` state. After this fix it passes reliably in isolation and in full sweeps.

### 2.2 `tests/execution/test_orchestrator_phase7.py` — Teardown WinError 32 Elimination

Replaced `tempfile.TemporaryDirectory()` teardown (which failed with `WinError 32` on Windows when test-process file handles were still open) with:
- `pytest`-native `tmp_path` fixture for directory lifetime management
- `monkeypatch.setenv` for environment isolation
- `reset_in_memory_connections()` call before teardown
- explicit `gc.collect()` to release SQLite file handles

This eliminated 2 persistent `ERROR` entries that appeared as noise in every prior full-suite run.

---

## 3. Wave 9R-C2.1 — Zero-Import-Caller Deletions (7 Files, 2,354 LOC)

The first deletion wave targeted modules that had **zero active production callers** and **zero test-file importers** at the time of the 9R-C1 deletion readiness baseline:

### 3.1 Workflow Triad

| File | LOC | Preparatory Action |
|---|---:|---|
| `core/workflow_context.py` | 93 | Extracted `format_conversation_context_for_prompt`, `format_working_memory_context_for_prompt` → `core/context/manager.py`; updated `providers/llm/gemini_client.py` importer |
| `core/workflow_engine.py` | 383 | No live symbols extracted; deleted directly |
| `core/workflow_planner.py` | 284 | No live symbols extracted; deleted directly |

The `core/workflow_planner.py` → `core/intent_router.py` import chain was severed simultaneously. `Orchestrator.create_workflow()` (the only dormant production caller of `workflows/whatsapp/langgraph_workflow.py`) was stripped from `core/orchestrator.py` prior to deletion.

### 3.2 `core/intent_router.py` (45 LOC)

Sole non-test importer was the deleted `core/workflow_planner.py`. Deleted in the same wave with no symbol extraction required.

### 3.3 `workflows/whatsapp/langgraph_workflow.py` (425 LOC)

Sole non-test importer was the now-stripped `Orchestrator.create_workflow()`. Deleted after that method was removed. The active WhatsApp workflow (`workflows/whatsapp/workflow.py`) and all production adapters (`execution/adapters/whatsapp.py`) were unaffected.

### 3.4 `services/action_executor.py` (1,119 LOC)

The dead `execute_last_intent` import in `services/assistant_manager.py` was cleaned first (the method had a `NameError: active_goal` at line 353 making it unreachable). Zero test file importers existed after the 9R-C1 WP4 migration. Deleted.

### 3.5 `infrastructure/__init__.py` (5 LOC)

Empty legacy shim directory entry. Deleted. The `infrastructure/` directory itself was removed from the tree.

---

## 4. Wave 9R-C2.2 — Helper-Extraction Deletions (12 Files, 2,421 LOC)

### 4.1 `core/harness/` (`harness.py` 284 LOC + `__init__.py` 31 LOC)

**Active symbols extracted before deletion:**
- `APP_DISPLAY_NAMES`, `format_app_display_name` → `core/conversation_manager.py` (used by `core/conversation_manager.py` and `core/orchestrator.py`)

**Preparatory actions:**
- `Orchestrator._get_harness()` lazy helper (dormant, 0 active callers) stripped from `core/orchestrator.py`
- `core/orchestrator.py` module-level `from core.harness.harness import APP_DISPLAY_NAMES` import replaced with canonical `core.conversation_manager` import

### 4.2 `core/llm_router.py` (416 LOC)

**Active symbols extracted before deletion:**
- `FAST_ACTION_PATTERNS` → `core/planner/planner.py` (used by heuristic fallback planner)

**Preparatory actions:**
- `providers/llm/gemini_client.py:_get_conversation_context`, `_get_working_memory_context` helpers migrated to use `core/context/manager.py` (extracted from `workflow_context.py` in Wave 1)
- `services/assistant_manager.py` stale `llm_router` reference removed

### 4.3 `core/coordinator/` Package (5 Files, 725 LOC total)

| File | LOC | Canonical Replacement |
|---|---:|---|
| `core/coordinator/__init__.py` | 16 | `core/orchestrator.py` |
| `core/coordinator/coordinator.py` | 487 | `core/orchestrator.py` |
| `core/coordinator/interfaces.py` | 42 | `contracts/agents/orchestration.py` |
| `core/coordinator/results.py` | 30 | `contracts/action_result.py` |
| `core/coordinator/router.py` | 150 | `core/unified_input_pipeline.py` |

**Preparatory action:** `FAST_ACTION_PATTERNS` moved to `core/planner/planner.py`. `core/planner/planner.py:230` reference to `core.coordinator` replaced.

### 4.4 `core/integration/` Package (4 Files, 965 LOC total)

| File | LOC | Canonical Replacement |
|---|---:|---|
| `core/integration/__init__.py` | 21 | Direct canonical imports |
| `core/integration/runtime.py` | 370 | `Orchestrator` + `DeterministicScheduler` |
| `core/integration/production_adapter.py` | 245 | `execution/adapters/` |
| `core/integration/controlled_adapters.py` | 329 | `execution/adapters/` |

---

## 5. Wave 9R-C2.3 — Major Authority Retirement (4 Files + 15 Scripts + 2 Tests, 11,195 LOC)

### 5.1 `core/executive_agent.py` (3,317 LOC) — `ExecutiveAgent` Retired

The highest-LOC retirement in the entire 9R consolidation sequence to date. `ExecutiveAgent` was the original monolithic execution loop that predated the PydanticAI agent decomposition.

**Preparatory actions:**
- `core/confirmation_manager.py:resolve_confirmation()` (sole non-test caller at line 572) rewritten to use canonical `ApprovalManager`, `ConfirmationManager`, and `PendingInteractionManager` state updates directly — no `ExecutiveAgent` reference required
- All 18 test files importing `ExecutiveAgent` either migrated to canonical APIs or retired (see §6)

### 5.2 `core/task_scheduler.py` (1,931 LOC) — `TaskScheduler` Retired

`TaskScheduler` was the predecessor to `core/scheduler/scheduler.py` (`DeterministicScheduler`). Its `AuthoritativeResourceLock` was superseded by `core/resources/resource_manager.py`.

**Preparatory actions:**
- `core/agent_pool.py` deferred `from core.task_scheduler import TaskStatus` guards in `AgentWorker` replaced with `from core.task_graph.states import TaskStatus` (`getattr(TaskStatus, "ASSIGNED", TaskStatus.EXECUTING)` pattern)
- All 17 test files importing `TaskScheduler` either migrated or retired (see §6)
- All 9 scripts targeting `TaskScheduler` retired (see §7)

### 5.3 `core/fast_router.py` (633 LOC) — Obsolete Regex Fast Router Retired

**Active symbols extracted before deletion:**
- `normalize_addressing` → `core/interaction/router.py` (used by `core/orchestrator.py:is_new_command`, `decompose_compound_command`)

**Preparatory actions:**
- `core/orchestrator.py` module-level `from core.fast_router import fast_classify_intent` import replaced with an internal `_classify_command_signal()` helper built on:
  - `orchestration.fast_path.whatsapp_parser.parse_whatsapp_intent`
  - `orchestration.fast_path.rule_engine.RuleEngine`
  - `core.interaction.router.get_layer1_intent_router` (for Layer 1 fast-path classification)
- `core/conversation_manager.py` stale `fast_classify_intent` import removed
- `core/conversation_task_router.py` `fast_classify_intent` reference replaced with `parse_whatsapp_intent` + `RuleEngine` path

### 5.4 `core/multi_level_decision_router.py` (1,350 LOC) — Competing Router Retired

**Active symbols extracted before deletion:**
- `sanitize_prompt` → `security/log_redaction.py` (added to `__all__`; used by `core/conversation_task_router.py` and `tests/architecture/test_multi_level_decision_routing.py`)

**Preparatory actions:**
- `core/conversation_task_router.py:1500` reference repointed to `security.log_redaction.sanitize_prompt`
- `core/task_scheduler.py:1603` reference eliminated with `task_scheduler.py` itself

### 5.5 `core/orchestrator.py` — `process_turn()` Method Stripped (519 LOC)

The dormant synchronous turn entrypoint `Orchestrator.process_turn()` was removed from `core/orchestrator.py`. The canonical turn ingress is `UnifiedInputPipeline → Orchestrator.submit_task()`. Zero production callers existed; one test (`test_14`) had a `assert_not_called` mock check that was removed in the same commit.

---

## 6. Test Suite Migrations

### 6.1 Retired Obsolete Test Files (2 Files, 614 LOC)

| File | LOC | Reason |
|---|---:|---|
| `tests/architecture/test_executive_agent_boundary.py` | 347 | 100% bound to `ExecutiveAgent`, `TaskScheduler.AuthoritativeResourceLock`, `FastRouter`, `process_turn()` |
| `tests/hardening/test_ambiguous_contact_resumption.py` | 267 | 100% bound to `ExecutiveAgent.execute_step`, `ExecutiveAgent.goals` |

Coverage from both files is preserved in `tests/hardening/test_pending_interaction_routing.py` (contact-selection routing + `PendingInteraction`) and `tests/architecture/test_unified_execution_authority.py` (`ToolCallingLayer`/`ResourceManager` invariants).

### 6.2 Migrated Test Suites

51 test files were audited and migrated onto canonical APIs. Full enumeration is in [`05_TEST_AND_SCRIPT_MIGRATION_REPORT.md`](./05_TEST_AND_SCRIPT_MIGRATION_REPORT.md).

---

## 7. Script Retirements (15 Files, 2,624 LOC)

All 15 retired scripts targeted deleted modules (`core.executive_agent`, `core.task_scheduler`, `core.fast_router`). The single canonical smoke script (`scripts/smoke_test_waiting_for_user_phase13.py`) was verified to have zero legacy imports and preserved.

Full enumeration is in [`08_DELETED_FILES_MANIFEST.md`](./08_DELETED_FILES_MANIFEST.md).

---

## 8. Anti-Resurrection Enforcement

All 23 deleted production modules are listed in `RETIRED_LEGACY_FILES` and `RETIREMENT_LEGACY_MODULES` in `tests/architecture/test_architecture_rules.py`. The allowlist was set to empty (`REVIEWED_LEGACY_IMPORT_ALLOWLIST = {}`), enforcing `LEGACY_HITS = 0` across all 419 surviving non-test Python modules.

---

## 9. Production Safety Invariants — Verification Summary

| Invariant | Verification Method | Result |
|---|---|---|
| Zero production callers of deleted modules | AST scanner `task-1060.log` baseline + post-deletion scan | ✅ 0 callers |
| Security boundary purity (`security/` no driver imports) | `test_security_boundary_purity_ast` | ✅ Passed |
| Contracts runtime neutrality | `test_dependency_direction_contracts_are_runtime_neutral` | ✅ Passed |
| DB literal ban (`"database/memory.db"` hardcode) | `test_no_hardcoded_db_path` | ✅ Passed |
| `BaseTool.execute` override audit | `test_base_tool_execute_override_count` | ✅ 21 (ceiling 25) |
| SCC non-growth | `test_dependency_cycle_scc_baseline_does_not_grow` | ✅ 3 SCCs, max 105 ≤ 118 |
| Frontend build & unit tests | `npm run build` + `npm test -- --run` | ✅ 55/55 passed |
| Architecture rules guardrail | `test_architecture_rules.py` (11 tests) | ✅ 11/11 passed |

---

## 10. Deferred Items (Not Deleted in 9R-C2)

| Module | Reason Retained | Target |
|---|---|---|
| `core/agent_pool.py` | Powers `Orchestrator.get_agents_panel_state()` for server API | `9R-C4` |
| `core/conversation_task_router.py` | Actively tested; cleanly decoupled from all retired modules | `9R-C4` |
| `core/planner/task_graph_planner.py` | Zero legacy AST edges; active planning tests depend on it | `9R-C4` |
| `core/goal.py` | Data container used by driver tests and response helpers | `9R-C4` |

---

*Phase 9R-C2 implementation complete. Canonical runtime preserved. No production safety regression introduced.*
