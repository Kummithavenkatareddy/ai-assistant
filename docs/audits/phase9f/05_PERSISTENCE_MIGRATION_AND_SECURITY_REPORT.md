# Persistence, Migration & Security Integrity Report (WP1, WP5, WP6)

**Primary Files Modified & Audited:**
- [task_state_store.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/task_state_store.py)
- [v001_task_approval_schema.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/v001_task_approval_schema.py)
- [v002_contacts_schema.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/v002_contacts_schema.py)
- [v003_memory_schema.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/v003_memory_schema.py)
- [runner.py](file:///c:/Users/kvred/projects/ai-assistant/persistence/migrations/runner.py)
- [calling_layer.py](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/calling_layer.py)
- [approval_manager.py](file:///c:/Users/kvred/projects/ai-assistant/security/approval_manager.py)
- [durable_recovery.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/recovery/durable_recovery.py)

---

## 1. WP6 — Canonical Migration Registry Coexistence & Rollback Atomicity

### 1.1 Domain Migration Partitioning & Schema Reconciliation
Verified via `tests/orchestration/test_phase9f_runtime_stabilization.py::test_wp6_migration_coexistence_and_duplicate_active_plan_rollback` and `scripts/run_acceptance_9e.py`:
- `TASK_APPROVAL_MIGRATIONS` (`v001_task_approval_schema.py`: `001`–`005`), `CONTACTS_MIGRATIONS` (`v002_contacts_schema.py`), and `v003_memory_schema.py` execute cleanly through `persistence/migrations/runner.py` with idempotent ledger recording in `schema_migrations`.
- Re-running `ensure_task_approval_schema`, `ensure_contacts_schema`, and memory schema initializers on the same isolated SQLite DB never collides on migration IDs or raises duplicate-column errors.
- Confirmed `idx_tp_one_active_per_task` partial unique index (`WHERE is_active = 1`) and `idx_tp_task_version` enforce single active plan per `parent_task_id`, causing attempted duplicate active-plan inserts to fail atomically with `sqlite3.IntegrityError` and clean transaction rollback.

### 1.2 Crash Recovery Coexistence (`orchestration/recovery/durable_recovery.py`)
- Tasks parked in `WAITING_FOR_USER` with `pending_modification_id` set prior to a clean or ungraceful restart remain cleanly preserved as `WAITING_FOR_USER` without prematurely re-activating stale fenced `v1` plans or dropping pending clarifications.

---

## 2. WP1 & WP5 — Security & Transactional Guards

1. **Atomic `BEGIN IMMEDIATE` Invoking Boundary (`persistence/task_state_store.py::record_invoking_boundary`):**
   - Verifies active plan eligibility via `_check_plan_eligibility_conn(...)`, checks that `parent_task_id` matches canonical `plan_id`/`plan_version`, and verifies `trusted_approvals.status == 'CLAIMED'` inside the same write lock that promotes the step attempt to `INVOKING`.
2. **Idempotency Payload Fingerprinting (`admit_modification_and_fence_tx`):**
   - Computes SHA-256 `_compute_modification_digest(...)` binding normalized request payload, `parent_task_id`, and `session_id`.
   - Same `modification_request_id` + identical payload -> `idempotent_replay=True` (no extra plan version).
   - Same `modification_request_id` + mutated goal/parameters/task/session -> fail-closed rejection (`IDEMPOTENCY_KEY_CONFLICT`).
3. **Clarification Retention on Fenced Plan (`record_modification_outcome_tx`):**
   - Supports `preserve_pending_modification_id=True` for `CLARIFICATION_REQUIRED` so prior `v1` stays `FENCED` (`is_active=0`) while `pending_modification_id` stays durably attached for multi-turn continuation.
4. **Hermetic Database Safety:**
   - Under `TESTING=1`, unconfigured global DB paths fail closed cleanly; `scripts/run_acceptance_9e.py` confirms `.env`, `database/memory.db`, `database/contacts.db`, `scratch/chrome_profile/`, and `models/resource_manager/` byte sizes, mtimes, and entry counts remained completely untouched (`isolation_preserved: true`).
