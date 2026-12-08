# Orchestration Decomposition & Subordinate Coordinator Report

**Phase:** 9R-C4 (Wave `9R-C4.4`)  
**Baseline `core/orchestrator.py` Size:** `2,404` LOC -> **Post-Decomposition [orchestration/orchestrator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/orchestrator.py):** `748` LOC (**−68.9%** monolithic concentration; [core/orchestrator.py](file:///c:/Users/kvred/projects/ai-assistant/core/orchestrator.py) reduced to a `38`-LOC compatibility shim)

---

## 1. Decomposed Module Inventory

| Module | LOC | Single Cohesive Responsibility |
|---|---:|---|
| [orchestration/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/__init__.py) | 38 | PEP 562 lazy package export surface |
| [orchestration/orchestrator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/orchestrator.py) | 748 | Task admission (`submit_task`), planning/scheduling dispatch, and public facade |
| [orchestration/decision_models.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/decision_models.py) | 172 | `OrchestrationDecision`, `ExecutionRoute`, `ExecutionMode`, `ActionResultEvaluation`, contact validation |
| [orchestration/lifecycle/approval_resumption.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/approval_resumption.py) | 492 | REST/WS/conversational approval resolution, binding checks, and parked-graph resumption |
| [orchestration/lifecycle/cancellation_coordinator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/cancellation_coordinator.py) | 373 | Cooperative cancellation, `INVOKING`/`OUTCOME_UNKNOWN` guards, live modification refusal, versioned replanning |
| [orchestration/lifecycle/outcome_evaluator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/outcome_evaluator.py) | 311 | Parent outcome aggregation (`finalize_parent`), retry registry, and `evaluate_action_result` |
| [orchestration/lifecycle/context_controller.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/context_controller.py) | 271 | Active `TaskContext`, workflow continuation/superseding, ownership evaluation |
| [orchestration/recovery/durable_recovery.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/recovery/durable_recovery.py) | 282 | Startup durable queue recovery preserving `OUTCOME_UNKNOWN` & terminal non-replay |
| [orchestration/cancellation/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/cancellation/__init__.py) | 16 | Re-exports neutral `core.cancellation.token` + `TaskCancellationCoordinator` |
| [orchestration/goal.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/goal.py) | 285 | `Goal` & `ExecutionContext` (relocated from retired `core/goal.py`) |

---

## 2. Dynamic Forwarding & Testability Invariant

`Orchestrator.__init__` wires subordinate coordinator callbacks (`schedule_parent_fn`, `plan_task_graph_fn`, `plan_and_schedule_fn`) through lambdas delegating to `self`, so per-instance overrides or mocks (e.g., custom `plan_task_graph` or `_plan_and_schedule` in recovery tests) always dispatch cleanly through the bound coordinator.

---

## 3. UI Agents Panel Projection (`AgentPool` + `DeterministicScheduler`)

`Orchestrator.get_agents_panel_state()` now includes `scheduler_workers` projected directly from `DeterministicScheduler.get_worker_statuses()` alongside compatibility fields (`system_roles`, `actual_agent_pool`, `max_active_agents`, `active_tasks_count`, `queued_tasks`), preserving existing panel contracts while making scheduler telemetry primary.

---

## 4. Unique Authority Enforcement

`tests/architecture/test_architecture_rules.py:test_dependency_direction_phase9r_c4_boundaries` enforces via AST that `class Orchestrator` exists exclusively in `orchestration/orchestrator.py` and `class DeterministicScheduler` exists exclusively in `orchestration/scheduling/scheduler.py`.
