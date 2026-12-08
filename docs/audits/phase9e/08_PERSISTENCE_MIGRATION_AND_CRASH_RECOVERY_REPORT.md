# Phase 9E — Persistence Migration & Crash Recovery Report (`WP2` / `WP10`)

**Status:** Implemented & Verified (`TESTING=1`, Isolated Temp SQLite + Real Subprocess Crash/Restart)  
**Primary Authoritative Scope:** `persistence/migrations/v001_task_approval_schema.py`, `persistence/task_state_store.py`, `orchestration/recovery/durable_recovery.py`

---

## 1. Schema Evolution (`005_phase9e_plan_versioning_and_modifications`)

All Phase `9E` persistence extensions were applied through the sole canonical SQLite migration mechanism (`persistence/migrations/`) under migration `005_phase9e_plan_versioning_and_modifications`:

- **Applied Migration Sequence Verified (`scripts/run_acceptance_9e.py`):**
  1. `001_task_approval_base_tables`
  2. `002_browser_task_context_columns`
  3. `003_canonical_task_versioning_columns`
  4. `004_phase9d_approval_binding_columns`
  5. `005_phase9e_plan_versioning_and_modifications`
- **New Schema Objects Verified Present:**
  - Table `task_modification_requests` (durable admission, fencing state, reconciliation summary, and outcome ledger)
  - Unique partial index `idx_tp_one_active_per_task` (guarantees at most one active `task_plans` row per `task_id` at the SQLite constraint level)
  - Index `idx_tp_task_version` (efficient lookup and uniqueness/ordering over `(task_id, plan_version)`)

Production `database/memory.db` (`14831616` bytes) and `database/contacts.db` (`24576` bytes) remained completely untouched throughout testing; all checks ran against hermetic isolated DB paths enforced by `persistence/database.py` under `TESTING=1`.

---

## 2. Transactional Plan Versioning & Fencing (`TaskStateStore`)

Implemented in `persistence/task_state_store.py`:
- `admit_modification_and_fence_tx(...)`: Atomically records a durable modification request, checks expected version preconditions (preventing `VERSION_CONFLICT`), fences the currently active parent plan, and marks modification pending state on the canonical task.
- `activate_replacement_plan_tx(...)`: Atomically marks the prior plan superseded, promotes the newly validated replacement plan with incremented `plan_version`, updates canonical `active_plan_id` / `active_plan_version`, and clears pending fence state only on clean activation.
- `record_modification_outcome_tx(...)`: Persists final modification disposition (`REPLACEMENT_ACTIVATED`, `CLARIFICATION_REQUIRED`, `REJECTED`, `VERSION_CONFLICT`, `REPLACEMENT_PLANNING_FAILED`, `BLOCKED_BY_UNCERTAINTY`, etc.).
- Read/query APIs: `get_active_task_plan(...)`, `get_task_plan_by_id(...)`, `list_task_plans(...)`, `get_modification_request(...)`, `list_modification_requests(...)`, `is_plan_eligible(...)`.
- Dispatch & State Hardening:
  - Hardened `claim_dispatch(...)` against non-eligible, fenced, superseded, or stale-plan attempts.
  - Hardened `get_active_tasks(...)` and `get_parent_and_child_execution_attempts(...)` for multi-plan parent/child execution inspection.
  - Coerced `pending_modification_id` `None -> ""` in `transition_canonical_task(...)` to avoid SQLite `NULL` binding/comparison drift.

---

## 3. Durable Crash Recovery (`DurableQueueRecoveryService`)

Hardened `orchestration/recovery/durable_recovery.py` to reconcile durable SQLite state across interrupted restarts:
- Correctly handles tasks interrupted mid-modification (fenced active plans, candidate replacement plans not yet promoted, superseded plans, and newly activated replacement plans).
- Prevents stale superseded-plan dispatches from resurrecting after process restart while preserving activated replacement plans and completed verified steps.

---

## 4. Verification Evidence

- **Schema & Acceptance Script:** `$env:TESTING='1'; .\agent\Scripts\python.exe scripts/run_acceptance_9e.py` -> `ACCEPT_RC=0`, `phase9e_tables_present` all `true`, `phase9e_indexes_present` all `true`, `isolation_preserved: true`.
- **Unit & Crash Recovery Tests:** `tests/orchestration/test_phase9e_offline_and_recovery.py` (`13 passed`, including `WP10` crash recovery tests with a **real subprocess kill and restart** against a shared hermetic SQLite database).
