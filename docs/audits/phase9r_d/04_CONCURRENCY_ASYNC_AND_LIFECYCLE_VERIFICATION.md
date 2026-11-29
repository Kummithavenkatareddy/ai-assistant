# Phase 9R-D — Concurrency, Async & Lifecycle Verification (`04`)

---

## 1. Bounded Agent Concurrency & Cancellation

- **`BoundedAgentCallRunner` (`agents/_concurrency.py`):** Verified `max_workers=4`, `max_in_flight=8` capacity limit enforcement (`AgentCapacityExceededError` when saturated), timeout isolation without poisoning subsequent calls, and cooperative cancellation wakeup (`ACC-14`, `test_worker_projection.py::test_03`).
- **`AppRuntime` Lifecycle (`bootstrap/lifecycle.py`):** Shutdown stops `DeterministicScheduler`, isolated per-runtime `BoundedAgentCallRunner`, database connections (`persistence.database.close_connections_for_path`), memory singletons (preserving shared-DB live peer runtimes via `has_other_active_runtime_for_db`), and provider HTTP sessions.

---

## 2. Live Scheduler Worker Telemetry Fix (Phase `9R-D` Correction)

Reconciling retired `tests/core/test_agent_pool_architecture.py` onto real `DeterministicScheduler` revealed that `DeterministicScheduler._worker_statuses` was initialized (`worker_0..worker_{N-1}`) and exposed via `get_worker_statuses()`, **but never updated inside `_execute_task_worker`**. Prior `test_worker_projection.py::test_02` mocked `scheduler.get_worker_statuses`, masking that real runs always projected all workers as `IDLE`.

- **Fix Applied (`orchestration/scheduling/scheduler.py`):**
  - Added thread-safe `_claim_worker_slot(task)` and `_release_worker_slot(worker_id)` wrapped around `_execute_task_worker` (`try ... finally`), returning shallow-copied `WorkerStatus` snapshots in `get_worker_statuses()`.
- **Observed Proof (`test_05_real_scheduler_worker_saturation_and_drain` & `ACC-15`):**
  - With `max_workers=3` and `4` canonical barrier tasks submitted, `project_agents_panel_state()` accurately reported **`3` active `RUNNING` workers**, constrained concurrent execution strictly to `3`, and drained all slots back to `IDLE` (`task_id=None`) upon completion.

---

## 3. Isolated Multi-Runtime & Process-Kill Verification

- Shared-DB peer shutdown (`test_shared_db_peer_runtime_shutdown_preserves_peer_memory` & `ACC-20`): shutting down `rt1` preserves `rt2`'s active memory singletons and task store; shutting down both resets DB connections cleanly.
- Subprocess hard-kill recovery (`tests/execution/test_phase8_process_recovery.py`, 4 parametrized cases): killing child Python processes at `PREPARING`, `CAPABILITY_ISSUED`, and `INVOKING` preserves SQLite audit ledger integrity and transitions attempts fail-closed (`FAILED` vs `OUTCOME_UNKNOWN`).
