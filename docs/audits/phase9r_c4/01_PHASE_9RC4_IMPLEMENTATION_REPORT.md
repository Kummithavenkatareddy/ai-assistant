# Phase 9R-C4 Implementation Report

**Phase:** 9R-C4 — Canonical Agents, Orchestration Decomposition, Runtime Ownership & Lifecycle Consolidation  
**Branch / Base Commit:** `agents-hardening` (`33e50d47c2adc95a9a0c6349118d19cc6cd5125f`)  
**Date:** 2026-11-26  
**Status:** Complete & Verified (**1,836 passed, 0 failed, 0 errors, 0 skipped, 2 deselected** in full offline pytest sweep; **26/26 scenarios passed** in guarded probe with `PROD_DB_TOUCHES=0`, `LIVE_LLM_CALLS=0`; **55 passed** frontend tests + clean production build)

---

## 1. Objectives & Implementation Summary

Phase `9R-C4` executed in eight controlled implementation waves (`9R-C4.0` through `9R-C4.7`):

1. **Wave `9R-C4.0` — Runtime Ownership, Lifecycles, Isolation & Lazy Initialization:**
   - Strengthened [bootstrap/composition.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/composition.py) (`AppRuntime`, `build_runtime`) with explicit dependency injection into `Orchestrator`, `DeterministicScheduler`, canonical `agents/`, and `UnifiedInputPipeline`.
   - Added `isolated=True` self-contained runtime construction (`timeout_resolver_scope()` `ContextVar` scoping in [contracts/timeouts.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/timeouts.py) and `register_global_timeout_resolver` in [services/config_manager.py](file:///c:/Users/kvred/projects/ai-assistant/services/config_manager.py)) plus rollback cleanup `_cleanup_partial_build()` on construction failures.
   - Eliminated import-time side effects in [services/assistant_manager.py](file:///c:/Users/kvred/projects/ai-assistant/services/assistant_manager.py) via PEP 562 `__getattr__("assistant")` and `reset_assistant_manager()`.
   - Added `adopt_existing` support on [bootstrap/composition.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/composition.py) and [bootstrap/lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/lifecycle.py) used by [server/app.py](file:///c:/Users/kvred/projects/ai-assistant/server/app.py) (`lifespan`) so live pre-seeded test/process singletons preserve `process_instance_id` without disabling crash-recovery sweep against dead external processes.

2. **Wave `9R-C4.1` & `9R-C4.2` — Permanent `agents/` Package, Contract Cleanup & Bounded Concurrency:**
   - Created canonical top-level `agents/` package: `agents/__init__.py`, `agents/_concurrency.py`, `agents/main_agent.py`, `agents/planner_agent.py`, `agents/execution_agent.py`, and `agents/verifier_agent.py`.
   - Converted legacy `execution/agents/*.py` modules into zero-logic compatibility shims preserving class identity.
   - Replaced ad-hoc per-call `ThreadPoolExecutor` wrappers with shared [BoundedAgentCallRunner](file:///c:/Users/kvred/projects/ai-assistant/agents/_concurrency.py) (`max_workers=4`, `max_in_flight=8`, cooperative cancellation wakeup, and late-result discard). Fixed `ExecutionAgent._select_tool_via_model` so `TimeoutError`, `CancellationError`, `AgentCapacityExceededError`, and `UnknownToolError` re-raise cleanly without silent fallback.
   - Retired obsolete `contracts/agents/coordinator.py` (`ICoordinator`) and removed it from [contracts/agents/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/agents/__init__.py).

3. **Wave `9R-C4.3` & `9R-C4.4` — Planning Consolidation & `orchestration/` Decomposition:**
   - Consolidated task-graph construction (`contract_to_task_graph`, `bind_graph_step_identities`, `DeterministicTaskGraphBuilder`) into [orchestration/planning/graph_builder.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/planning/graph_builder.py) alongside `orchestration/planning/{planner,validator,interfaces,__init__}.py`, deleting redundant `core/planner/task_graph_planner.py`.
   - Relocated canonical scheduler (`orchestration/scheduling/scheduler.py`) and task graph engine (`orchestration/task_graph/`) into `orchestration/`, leaving zero-logic compatibility shims at `core/scheduler/` and `core/task_graph/`.
   - Decomposed 2,404-LOC `core/orchestrator.py` into [orchestration/orchestrator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/orchestrator.py) (`748` LOC), [orchestration/decision_models.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/decision_models.py) (`172` LOC), [orchestration/lifecycle/](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/__init__.py) (`ApprovalResumptionCoordinator`, `TaskCancellationCoordinator`, `OutcomeEvaluationService`, `TaskContextController`), and [orchestration/recovery/durable_recovery.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/recovery/durable_recovery.py) (`DurableQueueRecoveryService`).
   - Added live `scheduler_workers` projection from `DeterministicScheduler.get_worker_statuses()` in `Orchestrator.get_agents_panel_state()` while maintaining `actual_agent_pool` response compatibility.
   - Created side-effect-free PEP 562 [orchestration/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/__init__.py) and [orchestration/cancellation/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/cancellation/__init__.py) preserving neutral `core.cancellation.token`.

4. **Wave `9R-C4.5` — Routing & Goal Contract Consolidation:**
   - Confirmed zero production callers of `core/conversation_task_router.py`; retained strictly isolated for legacy test suite compatibility pending `9R-C9`.
   - Extracted runtime-neutral [contracts/goal.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/goal.py) (`GoalStatus`, `GoalResult`) and relocated `Goal` / `ExecutionContext` into [orchestration/goal.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/goal.py); deleted legacy `core/goal.py` after updating consumers (`core/proactive_engine.py`, `tests/architecture/test_spotify_driver_boundary.py`).
   - Verified bounded session-scoped `PipelineRoutingRecord` cleanup (`clear_session_routing()`) across concurrent sessions.

5. **Wave `9R-C4.6` — Trusted Lifecycle & Security Boundary Hardening:**
   - Fixed [contracts/tool.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/tool.py) default `verify()` so tools declaring `has_verification=True` without overriding `verify()` fail closed with `VerificationStatus.UNAVAILABLE` and `verified=False`.
   - Hardened [contracts/agents/execution.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/agents/execution.py) `StepExecutionRequest` with recursive nested bypass checks and re-validation inside `to_tool_call_request()` (preventing post-construction dict mutation or `model_copy()` bypasses).
   - Extended `FORBIDDEN_CALLER_FLAGS` in [execution/tools/calling_layer.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/calling_layer.py) with `tool_verified`, `tool_reported_verified`, `assume_verified`, `force_verified`, `trust_execution`.

6. **Wave `9R-C4.7` — Governance, Architecture Rules & Packaging:**
   - Replaced artificial `total_edges <= 1430` ceiling in [tests/architecture/test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py) with semantic architectural checks (`test_dependency_direction_phase9r_c4_boundaries`, pure acyclic `contracts.`/`bootstrap.` invariant, unique `Orchestrator` and `DeterministicScheduler` definitions, retired-file guards for `core/planner/task_graph_planner.py`, `contracts/agents/coordinator.py`, and `core/goal.py`).
   - Updated [AGENTS.md](file:///c:/Users/kvred/projects/ai-assistant/AGENTS.md) and [build_packaging/sam-backend.spec](file:///c:/Users/kvred/projects/ai-assistant/build_packaging/sam-backend.spec) `hiddenimports` for all `agents.*`, `orchestration.*`, and `contracts.goal` submodules.
