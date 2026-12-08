# Phase 9R-C6: Deterministic State Projections & `core/agent_pool.py` Retirement Report

**Phase:** `9R-C6`  
**Projection Package:** `events/projections/` (`tasks.py`, `agents.py`, `runtime.py`, `__init__.py`)

---

## 1. Objective Achieved

Phase `9R-C6` eliminated fabricated parallel worker state (`core/agent_pool.py`) from all production runtime paths and centralized read-only derivation over durable `TaskStateStore` and live `DeterministicScheduler` state:

1. **Task Activity Projection (`events/projections/tasks.py`)**
   - `project_task_summary(task, plan=None) -> TaskActivityProjection` derives `activity_phase`, `activity_summary`, step progress (`step_index`, `step_count`), duration, and honest `verification_state` (`"verified"`, `"verifying"`, or `"unknown"`).
   - `project_tasks_snapshot(task_store, *, status=None, session_id=None, limit=50)` produces serialized read-only projection dictionaries for REST/WS handshakes.
   - `server/task_presentation.py` delegates `task_summary()` directly to `project_task_summary()`.

2. **Agents & Worker Panel Projection (`events/projections/agents.py`)**
   - `project_agents_panel_state(scheduler, task_store, default_max_workers=4)` builds both `actual_agent_pool` (preserving frontend schema expectations) and `scheduler_workers` strictly from `DeterministicScheduler.get_worker_statuses()`, `DeterministicScheduler.get_active_tasks()`, and `TaskStateStore.get_nonterminal_canonical_tasks()`.
   - When scheduler worker slots have not yet initialized, deterministic `Worker-1..N` `IDLE` projections matching `max_workers` are emitted without instantiating a competing thread/worker pool.
   - `orchestration/orchestrator.py:get_agents_panel_state()` now delegates cleanly to `project_agents_panel_state(self._scheduler, self._task_state_store)` and no longer imports or calls `core.agent_pool`.

3. **Runtime Readiness Projection (`events/projections/runtime.py`)**
   - `project_runtime_readiness(execution_ready=..., runtime=..., task_store=..., approval_manager=...) -> RuntimeReadinessProjection` aggregates `AppRuntime` lifecycle state, `DeterministicScheduler` readiness, canonical `EventBus` readiness, independent voice/conversation state dimensions, active task count, pending approval count, and `degraded_reasons`.

## 2. Production Retirement of `core/agent_pool.py`

- **Production callers remaining:** `0` across all non-shim production packages (enforced fail-closed by `test_dependency_direction_phase9r_c6_boundaries`).
- `core/agent_pool.py` remains on disk only for pre-existing legacy unit tests pending `9R-C9` test retirement and file removal.
- Zero `events/projections/` module imports `orchestration/`, `execution/`, `persistence/`, `security/`, or `core/`.
