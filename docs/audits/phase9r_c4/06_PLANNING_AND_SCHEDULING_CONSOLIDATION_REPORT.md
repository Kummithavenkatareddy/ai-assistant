# Planning, Task Graph & Scheduling Consolidation Report

**Phase:** 9R-C4 (Waves `9R-C4.3` & `9R-C4.4`)

---

## 1. Consolidated Package Layout

- **Planning (`orchestration/planning/`):**
  - [orchestration/planning/graph_builder.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/planning/graph_builder.py) (`1,336` LOC): Houses consolidated `contract_to_task_graph()`, `bind_graph_step_identities()`, and `DeterministicTaskGraphBuilder` (relocated from deleted `core/planner/task_graph_planner.py`).
  - [orchestration/planning/planner.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/planning/planner.py) (`320` LOC): Canonical `Planner` delegating to `agents.planner_agent.PydanticAIPlannerAgent` + heuristic fast-action validation.
  - [orchestration/planning/validator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/planning/validator.py) & [orchestration/planning/interfaces.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/planning/interfaces.py).
  - Deleted `core/planner/task_graph_planner.py` after updating all consumers and `7` test files to `orchestration.planning.graph_builder`.
  - Remaining `core/planner/{__init__,interfaces,validator,planner}.py` converted to pure compatibility re-export shims (`core/planner/schemas.py` re-exports `contracts.planner`).

- **Task Graph (`orchestration/task_graph/`):**
  - Relocated `states.py`, `errors.py`, `task.py`, `task_graph.py`, `validator.py`, `engine.py`, `__init__.py` to `orchestration/task_graph/`.
  - Updated `orchestration/aggregator.py` to import `orchestration.task_graph.engine`.
  - Converted `core/task_graph/*.py` to pure compatibility re-export shims.

- **Scheduling (`orchestration/scheduling/`):**
  - Relocated `interfaces.py`, `models.py`, `scheduler.py` (`1,630` LOC), `__init__.py` to `orchestration/scheduling/`.
  - Added DI parameters (`execution_agent=None`, `verifier_agent=None`, `task_store=None`), `_get_task_store()` helper, and `is_shutdown` property on `DeterministicScheduler`.
  - Converted `core/scheduler/*.py` to pure compatibility re-export shims.

---

## 2. Neutral Cancellation Boundary

- `core/cancellation/token.py` depends strictly on Python stdlib (`threading`, `time`, `typing`) so low-level `execution/drivers/` can check cooperative cancellation without upward coupling to `orchestration/`.
- [orchestration/cancellation/__init__.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/cancellation/__init__.py) cleanly re-exports `CancellationToken`, `CancellationError`, and `TaskCancellationCoordinator`.

---

## 3. Verification

- [tests/orchestration/test_phase9r_c4_planning_and_orchestration.py](file:///c:/Users/kvred/projects/ai-assistant/tests/orchestration/test_phase9r_c4_planning_and_orchestration.py) verifies `contract_to_task_graph`, `bind_graph_step_identities`, `DeterministicTaskGraphBuilder`, `scheduler_workers` projection, recovery non-replay of `OUTCOME_UNKNOWN`/`COMPLETED`, and modification/cancellation safety guards.
- Zero references to deleted `core.planner.task_graph_planner` exist across all non-test and test code.
