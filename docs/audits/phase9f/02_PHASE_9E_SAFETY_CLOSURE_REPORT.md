# Phase 9E Safety Closure Report (WP1, WP2, WP5)

**Phase:** `9F` — Runtime Stabilization, Bounded Resource Lifecycle, Orchestration Safety Closure & Native Windows Development Readiness  
**Status:** Safety-closed and verified under isolated `TESTING=1` execution (`tests/orchestration/test_phase9f_runtime_stabilization.py`: 19 passed; `tests/orchestration/test_phase9e_live_modification.py`, `tests/orchestration/test_phase9e_offline_and_recovery.py`, `tests/interaction/test_phase9e_continuation_and_modification_routing.py`, `tests/security/test_phase9e_security_and_terminal.py` passing in Phase 9F regression).

---

## 1. WP1 — Atomic Invocation Safety Linearization & Deterministic Barrier Proofs

### 1.1 Closed Gap: TOCTOU Between Plan Eligibility Check & `INVOKING` Boundary
Previously, `ToolCallingLayer` evaluated `_check_orchestrated_plan_eligible()` and then persisted the invoking boundary in a separate transaction (`store.record_invoking_boundary`), leaving a race window where a concurrent `admit_modification_and_fence_tx()` call could fence or supersede the active plan between the check and the transition to `INVOKING`.

### 1.2 Production Changes
- `persistence/task_state_store.py`:
  - `record_invoking_boundary(...)` now accepts `parent_task_id`, `plan_id`, and `plan_version` and atomically executes `_check_plan_eligibility_conn(...)` + verifies `trusted_approvals.status == 'CLAIMED'` inside a single `BEGIN IMMEDIATE` SQLite transaction before updating `CAPABILITY_ISSUED -> INVOKING`.
  - If a concurrent modification fenced or superseded the plan or invalidated/revoked the approval before that `BEGIN IMMEDIATE` lock was acquired, `record_invoking_boundary` returns failure (`PLAN_NOT_ELIGIBLE` / approval claim rejection), guaranteeing fail-closed fencing with zero external adapter calls.
- `execution/tools/calling_layer.py`:
  - Wired deterministic `set_test_barrier_hook` / `_fire_barrier` instrumentation across all 7 pre- and post-invocation lifecycle stages: `initial_eligibility`, `approval_claim`, `capability_reservation`, `invoking_boundary`, `adapter_enter`, `result_receipt`, and `verification`.
  - Passes canonical `parent_task_id`, `plan_id`, `plan_version` directly to `store.record_invoking_boundary(...)`.
  - Tracks per-parent active execution count via `_in_flight_parent_counts` / `has_in_flight_for_parent(...)`.
- `orchestration/lifecycle/outcome_evaluator.py` & `orchestration/scheduling/scheduler.py`:
  - Added CAS and stale-plan / `modification_pending` / `FENCED` / `SUPERSEDED` guards inside `OutcomeEvaluator.finalize_parent(...)` and `DeterministicScheduler._sync_parent_after_step_change(...)` so delayed callbacks from superseded `v1` graphs can never overwrite active `v2` parent state.

### 1.3 Verified Concurrency Scenarios
1. **Modification wins at all pre-invocation barriers** (`test_wp1_modification_wins_at_pre_invocation_barriers_zero_adapter_calls` parameterized across `[initial_eligibility, dispatch_claim, invoking_boundary]`): adapter call count == `0`; stale `v1` step blocked.
2. **Sensitive approval atomic invoking boundary** (`test_wp1_sensitive_atomic_invoking_boundary_fenced_inside_begin_immediate`): sensitive `bus.book` fenced at `invoking_boundary` fails closed inside `BEGIN IMMEDIATE` with `0` adapter invocations.
3. **Invocation wins at `adapter_enter` barrier** (`test_wp1_invocation_wins_barrier_enters_settlement_without_duplicate_execution`): modification enters `WAITING_FOR_SETTLEMENT`, waits cleanly via event-driven waiter until `v1` finishes/cancels without duplicate execution (`len(tool.calls) == 1`), and safely transitions to `v2`.
4. **Late callback non-interference** (`test_wp1_late_old_graph_finalization_callback_cannot_overwrite_v2_parent`): delayed completion callback from superseded `v1` graph leaves `v2` active plan untouched.

---

## 2. WP2 — Completed-Effect Provenance Integrity, Dependency Cascade & Replacement Validator

### 2.1 Closed Gap: Self-Reported Execution Success vs Verified Side Effects
`calling_layer.py` records `execution_attempts.status = 'SUCCEEDED'` when `_do_execute` finishes, before independent verification (`tool.verify()` / `VerifierAgent`) completes. Treating raw `SUCCEEDED` or planner-supplied `preserved_verified=True` flags as proof of verification risked skipping re-execution of unverified or invalidated steps.

### 2.2 Production Changes
- `orchestration/lifecycle/modification_coordinator.py` (`_reconcile_steps`):
  - Requires trusted independent verification provenance (`VERIFICATION_REPORT` / `STEP_RESULT` / `EXECUTION_REPORT` with verified outcome or `verified_artifacts` / verified node state); raw `att_status == 'SUCCEEDED'` without verification proof is downgraded to `StepDisposition.REVALIDATE` instead of `StepDisposition.PRESERVE`.
  - Enforces dependency invalidation cascade: when an upstream step transitions to `SUPERSEDE` (e.g., origin changed from Bengaluru to Mysuru), all downstream dependent steps in the prior plan — even if previously verified — are invalidated to `StepDisposition.SUPERSEDE`.
- `orchestration/planning/validator.py` (`validate_replacement`):
  - Verifies that any preserved step (`PRESERVE` / `COMPLETED`) retains matching `tool_name`, unchanged `tool_arguments`, and non-invalidated dependencies.
  - Rejects `stale` plan references and refuses planner-forged `preserved_verified` flags unless backed by verified coordinator reconciliation.

### 2.3 Verified Scenarios
- `test_wp2_unverified_succeeded_attempt_not_preserved_and_planner_cannot_forge` (`PASSED`)
- `test_wp2_changed_upstream_dependency_invalidates_downstream_verified_step` (`PASSED`)
- `test_wp2_irreversible_whatsapp_message_preserved_never_auto_resent` (`PASSED`: already-sent `whatsapp.send_message` verified via `VERIFICATION_REPORT` stays `StepDisposition.PRESERVE` with `0` extra sends while subsequent steps replan cleanly).

---

## 3. WP5 — Clarification Continuation, Idempotency Payload Fingerprinting & Multi-Turn Stability

### 3.1 Closed Defects Found During Phase 9F Testing
1. **`MainAgent` isolated `task_store` wiring (`bootstrap/composition.py`)**: Isolated runtimes previously instantiated `MainAgent(call_runner=agent_runner)` without `task_store=task_store`, causing `_resolve_pending_modification_clarifications` inside isolated runtimes to query the wrong `TaskStateStore` instance. Fixed by passing `task_store=task_store` in both `can_adopt_orch` and fresh branches of `build_runtime`.
2. **Cleared clarification parameter persistence (`orchestration/lifecycle/modification_coordinator.py`)**: When Turn 2 answered `"Chennai."` via `resolve_modification_clarification`, `orig_params["missing_parameter"]` and `orig_reason` were carried into Turn 2's `modify_task_detailed`, re-triggering `CLARIFICATION_REQUIRED`. Fixed by popping `"missing_parameter"` once resolved, stripping synthetic `(updated: missing_parameter=...)` markers, and skipping reason re-detection when `trusted_source == "CLARIFICATION_ANSWER"`.
3. **SHA-256 idempotency payload fingerprinting (`persistence/task_state_store.py`)**: `admit_modification_and_fence_tx` computes `_compute_modification_digest` across payload, `parent_task_id`, and `session_id`: identical retries return `idempotent_replay=True`, while mutated retries with the same `modification_request_id` reject with `IDEMPOTENCY_KEY_CONFLICT`.

### 3.2 Verified Scenarios
- `test_wp5_end_to_end_modification_clarification_continuation_and_idempotency_conflicts` (`PASSED`)
- `test_wp5_ambiguous_clarification_across_two_waiting_tasks` (`PASSED`)
