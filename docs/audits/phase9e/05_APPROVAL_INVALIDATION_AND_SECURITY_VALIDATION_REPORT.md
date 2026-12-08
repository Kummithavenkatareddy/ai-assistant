# Phase 9E — Approval Invalidation & Security Validation Report

**Status:** Verified (`tests/security/test_phase9e_security_and_terminal.py`, `S07`, `S08`, `S13`, `S21`, `S26`, `S27`)

## 1. Obsolete Approval Revocation & Binding Guards

- `ApprovalManager.revoke_approvals_for_plan` atomically revokes `PENDING` and `APPROVED` (unclaimed) approvals bound to superseded `(parent_task_id, plan_id, plan_version)` entries and appends tamper-evident `APPROVAL_REVOKED` entries to `trusted_audit_ledger`.
- `ApprovalManager.claim_approval_for_attempt` (`Step 2.5`) queries `canonical_tasks` (`status`, `modification_pending`, `active_plan_id`, `active_plan_version`) and `task_plans` inside the `BEGIN IMMEDIATE` transaction before binding any attempt to an approval — failing closed if a modification is pending, the parent is `OUTCOME_UNKNOWN`/terminal, or the approval's bound `plan_id`/`plan_version` is fenced or no longer active.
- `DeterministicScheduler.confirm_task` re-validates `_is_step_plan_eligible(task)` prior to transitioning a `WAITING_FOR_CONFIRMATION` step to `READY`.

## 2. Forbidden Caller Control Flag Rejection

All entry points reject forged control/bypass/verification flags (`bypass_approval`, `confirmed`, `_confirmed`, `approved`, `is_confirmed`, `is_approved`, `bypass_permission`, `skip_confirmation`, `skip_recipient_check`, `force_safe`, `trusted_override`, `tool_verified`, `tool_reported_verified`, `skip_verification`, `bypass_verification`, `assume_verified`, `force_verified`, `trust_execution`):

1. `TaskModificationRequest` validators (`_assert_no_forbidden_flags`, `is_authorization is False`) — enforced across Python callers and `POST /api/tasks/{task_id}/modify` (HTTP `400`).
2. `PlanValidator.validate_replacement` (`_FORBIDDEN_STEP_META_KEYS`) — rejects replacement steps attempting to smuggle bypass flags into `tool_arguments` or `input_context`.
3. `ToolCallingLayer._check_orchestrated_plan_eligible` — validates `(parent_task_id, plan_id, plan_version)` at pre-approval claim, pre-`record_invoking_boundary`, and pre-`tool.execute`.

## 3. Session Ownership & Non-Bypass Guarantees

- `PlanModificationCoordinator.modify_task_detailed`, `continue_task`, `admit_modification_and_fence_tx`, and `POST /api/tasks/{task_id}/modify` enforce strict session ownership (`REJECTED_SESSION_MISMATCH` / `SESSION_MISMATCH`) so a secondary session cannot hijack, modify, or continue another session's tasks.
- `continue_task` refuses to advance tasks in `WAITING_FOR_APPROVAL` (`APPROVAL_STILL_REQUIRED` while `PENDING`) or `OUTCOME_UNKNOWN` (`OUTCOME_UNKNOWN_BLOCKED`).
