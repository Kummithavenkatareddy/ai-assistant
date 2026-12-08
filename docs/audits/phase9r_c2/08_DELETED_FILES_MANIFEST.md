# SAM Phase 9R-C2 — Deleted Files Manifest

**Total Files Deleted:** `40` (`15,244` lines removed across deleted files; additional `519` lines removed via `process_turn()` stripping in `core/orchestrator.py`).  
**Rollback Backup Snapshot:** `C:\Users\kvred\.gemini\antigravity\brain\cae38095-ef49-4758-96be-0780353502ee\scratch\rollback_9rc2\files\` (preserving pre-deletion copies; workspace edits remain unstaged per Phase `9R-C2` Git rules).

## 1. Wave 9R-C2.1 Deleted Production Files (`7` files, `2,354` LOC)

| File Path | LOC | Replaced By |
|---|---:|---|
| `core/workflow_context.py` | 93 | `core/context/manager.py`, `core/session/context.py` |
| `core/workflow_engine.py` | 383 | `core/orchestrator.py`, `core/scheduler/scheduler.py` |
| `core/workflow_planner.py` | 284 | `execution/agents/planner_agent.py`, `core/planner/planner.py` |
| `core/intent_router.py` | 45 | `execution/agents/main_agent.py`, `core/interaction/router.py` |
| `workflows/whatsapp/langgraph_workflow.py` | 425 | `workflows/whatsapp/workflow.py` |
| `services/action_executor.py` | 1,119 | `execution/tools/calling_layer.py` |
| `infrastructure/__init__.py` | 5 | Canonical `core/`, `persistence/`, `providers/` |

## 2. Wave 9R-C2.2 Deleted Production Files (`12` files, `2,421` LOC)

| File Path | LOC | Replaced By |
|---|---:|---|
| `core/harness/__init__.py` | 31 | `core/agent_harness.py` |
| `core/harness/harness.py` | 284 | `core/agent_harness.py` (`APP_DISPLAY_NAMES` -> `core/conversation_manager.py`) |
| `core/llm_router.py` | 416 | `providers/llm/gateway.py` (`FAST_ACTION_PATTERNS` -> `core/planner/planner.py`) |
| `core/coordinator/__init__.py` | 16 | `core/orchestrator.py` |
| `core/coordinator/coordinator.py` | 487 | `core/orchestrator.py` |
| `core/coordinator/interfaces.py` | 42 | `contracts/agents/orchestration.py` |
| `core/coordinator/results.py` | 30 | `contracts/action_result.py` |
| `core/coordinator/router.py` | 150 | `core/unified_input_pipeline.py` |
| `core/integration/__init__.py` | 21 | Direct canonical `Orchestrator` + `ToolCallingLayer` |
| `core/integration/runtime.py` | 370 | `Orchestrator` + `DeterministicScheduler` |
| `core/integration/production_adapter.py` | 245 | `execution/adapters/` |
| `core/integration/controlled_adapters.py` | 329 | `execution/adapters/` |

## 3. Wave 9R-C2.3 Deleted Production Files (`4` files, `7,231` LOC)

| File Path | LOC | Replaced By |
|---|---:|---|
| `core/executive_agent.py` | 3,317 | `Orchestrator` + `PydanticAIExecutionAgent` + `AgentHarness` |
| `core/task_scheduler.py` | 1,931 | `core/scheduler/scheduler.py` (`DeterministicScheduler`) + `core/resources/resource_manager.py` |
| `core/fast_router.py` | 633 | `orchestration/fast_path/` + `core/interaction/router.py` (`normalize_addressing` extracted) |
| `core/multi_level_decision_router.py` | 1,350 | `core/task_ownership_resolver.py` + `contracts/decision_routing.py` + `security/log_redaction.py` (`sanitize_prompt` extracted) |

## 4. Wave 9R-C2.3 Deleted Legacy Scripts (`15` files, `2,624` LOC)

| Script Path | LOC | Reason |
|---|---:|---|
| `scripts/phase_c_compound_smoke_test.py` | 141 | Targeted deleted `core.task_scheduler` |
| `scripts/runtime_hardening_smoke_test.py` | 153 | Targeted deleted `core.executive_agent` |
| `scripts/smoke_test_deterministic_g2.py` | 180 | Targeted deleted `core.task_scheduler` |
| `scripts/smoke_test_g2_canonical_open_app.py` | 168 | Targeted deleted `core.task_scheduler` |
| `scripts/smoke_test_g6_waiting_timeout.py` | 265 | Targeted deleted `core.task_scheduler` |
| `scripts/smoke_test_hardware_spotify_real.py` | 131 | Targeted deleted `core.executive_agent` |
| `scripts/smoke_test_native_apps.py` | 154 | Targeted deleted `core.task_scheduler` |
| `scripts/smoke_test_production_main_pipeline.py` | 211 | Targeted deleted `core.executive_agent` |
| `scripts/smoke_test_reliability_phase.py` | 194 | Targeted deleted `core.task_scheduler` |
| `scripts/validate_execution_routing_runtime.py` | 121 | Targeted deleted `core.executive_agent` / legacy routing |
| `scripts/validate_phase_a_runtime.py` | 187 | Targeted deleted `core.task_scheduler` & `MockSystemTool` override |
| `scripts/validate_task_ownership_runtime.py` | 109 | Targeted deleted `core.executive_agent` |
| `scripts/verify_execution_flow_smoke.py` | 175 | Targeted deleted `core.task_scheduler` & `core.fast_router` |
| `scripts/verify_real_hardware_transport.py` | 201 | Targeted deleted `core.fast_router` & `core.executive_agent` |
| `scripts/verify_spotify_acceptance_real.py` | 234 | Targeted deleted `core.fast_router` & `core.executive_agent` |

*(Note: Active canonical smoke script `scripts/smoke_test_waiting_for_user_phase13.py` targets `AgentHarness`, `TaskStateStore`, `PendingInteractionManager`, `ConversationTaskRouter`, and `DeadlineManager` with zero legacy imports, and was preserved.)*

## 5. Wave 9R-C2.3 Deleted Obsolete Tests (`2` files, `614` LOC)

| Test File Path | LOC | Disposition Rationale |
|---|---:|---|
| `tests/architecture/test_executive_agent_boundary.py` | 347 | Tested deleted `ExecutiveAgent`, `TaskScheduler.AuthoritativeResourceLock`, `FastRouter`, and `process_turn()` invariants superseded by canonical `ToolCallingLayer`/`ResourceManager` tests. |
| `tests/hardening/test_ambiguous_contact_resumption.py` | 267 | Tested deleted `ExecutiveAgent.execute_step` & `ExecutiveAgent.goals` directly; contact-selection routing & `PendingInteraction` coverage preserved in `tests/hardening/test_pending_interaction_routing.py`. |

## 6. Anti-Resurrection Enforcement

All 23 deleted production modules and 15 deleted scripts are listed in `RETIRED_LEGACY_FILES` / `RETIREMENT_LEGACY_MODULES` in [tests/architecture/test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py) with `REVIEWED_LEGACY_IMPORT_ALLOWLIST = {}` (`LEGACY_HITS = 0`).
