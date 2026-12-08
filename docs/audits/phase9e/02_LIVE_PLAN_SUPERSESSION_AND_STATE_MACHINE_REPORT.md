# Phase 9E — Live Plan Supersession & Control-Plane State-Machine Report

**Status:** Verified Architecture Baseline (`agents-hardening` / Phase `9E`)

## 1. Authoritative Control-Plane Entry Points

All live task modifications, replanning requests, and semantic continuations enter through the single canonical path:

- `UnifiedInputPipeline` (`interaction/input_pipeline.py`) -> `MainAgent` (`agents/main_agent.py`) -> `Orchestrator` (`orchestration/orchestrator.py`) -> `PlanModificationCoordinator` (`orchestration/lifecycle/modification_coordinator.py`) -> `TaskStateStore` (`persistence/task_state_store.py`) / `DeterministicScheduler` (`orchestration/scheduling/scheduler.py`) / `ApprovalManager` (`security/approval_manager.py`).
- External REST/WS entry points route through `POST /api/tasks/{task_id}/modify` (`server/router.py`) and `MODIFY_TASK` (`server/ws.py`) directly into `Orchestrator.modify_task_detailed(...)`.
- Legacy entry points (`Orchestrator.modify_task`, `Orchestrator.replan_task`, `TaskCancellationCoordinator.modify_task`, `TaskCancellationCoordinator.replan_task`) delegate to `PlanModificationCoordinator`.

## 2. Typed Modification & Step Reconciliation Contracts

Defined in `contracts/agents/orchestration.py` (strict Pydantic models with `extra="forbid"` and zero runtime imports):

- `ModificationStatus`: `ACCEPTED`, `WAITING_FOR_SETTLEMENT`, `CLARIFICATION_REQUIRED`, `REJECTED`, `VERSION_CONFLICT`, `REPLACEMENT_PLANNING_FAILED`, `REPLACEMENT_ACTIVATED`, `BLOCKED_BY_UNCERTAINTY`
- `StepDisposition`: `PRESERVE`, `REVALIDATE`, `SUPERSEDE`, `CANCEL_BEFORE_INVOCATION`, `WAIT_FOR_SETTLEMENT`, `BLOCKED_BY_UNCERTAINTY`
- `TaskModificationRequest`: enforces optimistic concurrency fields (`expected_plan_id`, `expected_plan_version`, `expected_context_version`), non-authorization invariant (`is_authorization=False`), and recursive forbidden bypass flag checks across `updated_parameters` and `metadata` via `_assert_no_forbidden_flags`.
- `TaskModificationResult`: records `prior_plan_id`, `prior_plan_version`, `active_plan_id`, `active_plan_version`, `invalidated_approval_ids`, `fenced_step_ids`, `reconciled_steps`, `preserved_step_ids`, `superseded_step_ids`, `uncertain_step_ids`, and `idempotent_replay`.

## 3. Atomic Supersession Protocol

1. **Admission & Ownership Check (`admit_modification_and_fence_tx`, SQLite `BEGIN IMMEDIATE`)**:
   - Verifies session ownership, rejects terminal states (`COMPLETED`, `FAILED`, `CANCELLED`, `EXPIRED`, `REJECTED`), rejects `OUTCOME_UNKNOWN` parent tasks or `OUTCOME_UNKNOWN` child attempts, enforces optimistic CAS (`expected_plan_id`, `expected_plan_version`, `expected_context_version`) and single-in-progress modification mutex (`modification_pending = 1`), atomically marks non-terminal prior plans `FENCED` (`is_active = 0`), and persists the modification request row.
2. **In-Memory Fencing & Approval Invalidation**:
   - `DeterministicScheduler.fence_parent_plan` records `_fenced_parents` and `_fenced_graph_ids`, detaches obsolete graph completion callbacks (`_completion_callbacks.pop`), cancels unclaimed queued/waiting steps (`SupersededPlanError`), and signals any in-flight tokens.
   - `ApprovalManager.revoke_approvals_for_plan` transitions pending/granted prior-plan approvals to `REVOKED` with tamper-evident `APPROVAL_REVOKED` audit entries.
3. **Bounded Settlement**:
   - While any child attempt remains in flight (`has_in_flight_for_parent` or `INVOKING` attempt), `modify_task_detailed` waits up to `settlement_timeout_seconds` and otherwise transitions cleanly to `WAITING_FOR_SETTLEMENT` with a daemon worker completing settlement once in-flight work finishes or transitions to `OUTCOME_UNKNOWN` / user cancellation (`TASK_CANCELLATION_REQUESTED`).
4. **Reconciliation, Planning & Validation**:
   - Verified completed steps unaffected by parameter/goal deltas become `PRESERVE`; affected completed steps become `SUPERSEDE`; pending/cancelled/failed steps become `CANCEL_BEFORE_INVOCATION` / `SUPERSEDE`.
   - `Planner.plan_replacement` and `PlanValidator.validate_replacement` synthesize and validate replacement `v_next` without re-using uncertain operations, stale element/observation refs, unverified preserved refs, or forbidden keys.
   - Planning/validation failure never reactivates fenced `v_prev`.
5. **Atomic Activation (`activate_replacement_plan_tx`, SQLite `BEGIN IMMEDIATE`)**:
   - Marks `v_prev` `SUPERSEDED` (`superseded_by_plan_id = v_next`, `is_active = 0`), activates `v_next` (`status = 'VALIDATED'`, `is_active = 1`, guarded by unique partial index `idx_tp_one_active_per_task`), supersedes unclaimed dispatch claims, updates canonical task versions, clears `modification_pending = 0`, clears scheduler parent fence, and schedules `v_next` (unless prior task was `PAUSED`).
