# SAM — Phase 9D Crash Recovery & Restart Validation

**Authoritative Recovery Method:** `Orchestrator.recover_durable_queue()` / `_recover_durable_queue()` ([core/orchestrator.py](file:///c:/Users/kvred/projects/ai-assistant/core/orchestrator.py))  
**Database Startup Sweep:** `ApprovalManager.startup_crash_recovery_sweep()` ([security/approval_manager.py](file:///c:/Users/kvred/projects/ai-assistant/security/approval_manager.py))

---

## 1. Recovery Matrix Across Suspended & Restarted States

`Orchestrator._recover_durable_queue()` inspects durable `canonical_tasks`, `task_lifecycle_events`, `task_plans`, `task_execution_attempts`, and `trusted_approvals` on the matching store database (`store.db_path`):

| Pre-Crash State | Durable Evidence | Recovery Behavior | Validated By |
|---|---|---|---|
| **Clarification-only / Parked invalid task (`WAITING_FOR_USER`, no approval or plan)** | `task_approvals == []` or `plan is None` | Remains parked in `WAITING_FOR_USER` (`0` recoveries, no self-transition failure, no invalid-admission churn) | `test_recovery_invalid_admission.py`, `test_server_fresh_startup.py` |
| **Waiting on `PENDING` approval, process restarted** | `startup_crash_recovery_sweep()` revokes prior-process `PENDING` (`PROCESS_RESTARTED`) | `has_crash_revoked_pending` detects prior suspension cleanly; re-hydrates `TaskGraph` skipping completed steps; suspended step triggers fresh `PENDING` prompt for new `process_instance_id` without executing sensitive tool | `test_wp8_crash_recovery_pending_approved_invoking_and_completed` |
| **User granted `APPROVED`, process crashed before claim** | Unclaimed `APPROVED` with `expires_at_utc > now` | `ApprovalManager.rebind_approved_approval_for_recovery()` binds new `process_instance_id` inside SQLite transaction; `_recover_durable_queue()` rebuilds `TaskGraph` preserving completed steps and executes the approved step once | `test_wp8_crash_recovery_pending_approved_invoking_and_completed` |
| **Waiting step timed out while server was offline** | `EXPIRED` row in `trusted_approvals`, no rebound/live approval | Transitions parent `WAITING_FOR_USER -> EXPIRED` without re-executing (`EXPIRED_PENDING_APPROVAL`) | `test_wp6_lifecycle_edge_cases_expiry_revoke_tamper_and_cancel`, `_recover_durable_queue()` |
| **Crash inside active side effect (`STEP_INVOKING` without `EXECUTION_REPORT`, or `INVOKING`/`OUTCOME_UNKNOWN` attempt)** | Missing `EXECUTION_REPORT` for `STEP_INVOKING` step (`all_reports`), or `attempt.status in ("INVOKING", "OUTCOME_UNKNOWN")` | Preserves uncertainty (`WAITING_FOR_USER` / active -> `OUTCOME_UNKNOWN`, `PRESERVED_OUTCOME_UNKNOWN`); zero blind replay of sensitive side effects | `test_wp8_crash_recovery_pending_approved_invoking_and_completed` |
| **Crash during `WAITING_FOR_CONFIRMATION` (clean suspension before restart)** | `EXECUTION_REPORT` with `outcome == "WAITING_FOR_CONFIRMATION"` | `all_reports` proves `AgentHarness` call returned before crash, preventing false `OUTCOME_UNKNOWN` classification | `core/orchestrator.py` (`_recover_durable_queue`) |
| **Already completed / cancelled before restart** | Terminal canonical row | Never re-dispatched or re-opened on `recover_durable_queue()` | `test_wp8_crash_recovery_pending_approved_invoking_and_completed` |
| **Live single-user `PENDING` approval still owned by current `process_instance_id`** | Active `PENDING`, matching `process_instance_id`, unexpired | Remains parked in `WAITING_FOR_USER` without duplicate re-dispatch | `_recover_durable_queue()` |

---

## 2. Database Migration & Legacy Compatibility

Both `TaskStateStore` and `ApprovalManager._ensure_phase9d_columns()` inspect `PRAGMA table_info(trusted_approvals)` and apply idempotent `ALTER TABLE trusted_approvals ADD COLUMN ...` statements for pre-9D SQLite schemas missing Phase 9D columns (`parent_task_id`, `step_id`, `plan_id`, `plan_version`, `attempt_id`, `request_id`, `confirmation_id`, `resolved_by`, `resolved_at_utc`, `reason`). Verified in `test_wp1_wp2_waiting_outcome_propagation_and_legacy_db_migration`.
