# Phase V3-B — 01. Permission Lifecycle Closure

**Status:** Closed for controlled automated verification (physical owner approval & `PHYSICAL_SAFETY_PENDING` remain pending)  
**Git Base:** `a3600c8` (all changes uncommitted; zero destructive Git operations)

## 1. Objective

Phase V3-A.1 demonstrated `PENDING -> APPROVED -> removed from pending`. Phase V3-B closes the full execution continuation lifecycle using SAM's real persistent stores (`persistence.task_state_store.TaskStateStore` and `security.approval_manager.ApprovalManager`) and hardens voice approval guards in `interaction/routing/pending_resolver.py`.

## 2. Two-Sided Single-Attempt Approval Claim Proof

`ApprovalManager.claim_approval_for_attempt(attempt_id, approval_id, lease_id)` (`security/approval_manager.py:633`) runs inside `BEGIN IMMEDIATE` and performs two-sided verification against both `execution_attempts` and `trusted_approvals`:

- Verifies `attempt.status == 'PREPARING'`.
- Verifies `attempt.process_instance_id == self.process_instance_id`.
- Verifies `attempt.approval_id IS NULL` (rejects pre-bound attempts with `AttemptAlreadyBoundError`).
- Verifies `attempt.lease_id == lease_id` (`LeaseMismatchError`).
- Verifies plan fencing (`task_plans.status` not in `FENCED`, `SUPERSEDED`, `CANCELLED`, `REJECTED`, `FAILED`).
- Transitions the approval atomically to `CLAIMED` so no second attempt can reuse it.

### Important Test Discovery Fixed in V3-B

During initial V3-B execution, `tests/ui/test_v3b_annotations_and_lifecycle.py` and `scratch/run_v3b_acceptance.py` passed `approval_id=aid` into `TaskStateStore.create_execution_attempt(...)`. That correctly triggered `AttemptAlreadyBoundError` inside `claim_approval_for_attempt()`. Removing the pre-binding argument (leaving `approval_id=None` on creation so `claim_approval_for_attempt()` performs the atomic binding) closed the test cleanly without altering any production security check.

### Verified Acceptance Trace (`06_COMPLETE_APPLICATION_TASK_TRACE.csv`)

| Step | Stage | Task ID | Approval ID | Result | Detail |
|---:|---|---|---|---|---|
| 1 | `REQUEST_CREATED` | `task_v3b_exec` | `appr-3b9f6a411c084cc68457ba82dc3696c8` | `PENDING` | `visible_in_pending=1` (isolated per session; `s_other` sees `0`) |
| 2 | `EXPLICIT_DECISION` | `task_v3b_exec` | `appr-3b9f6a411c084cc68457ba82dc3696c8` | `APPROVED` | `automated_test_owner_sim` (not physical human) |
| 3 | `SINGLE_ATTEMPT_CLAIM` | `task_v3b_exec` | `appr-3b9f6a411c084cc68457ba82dc3696c8` | `True` | `duplicate_claim_blocked=True` (`claim2` raised) |
| 4 | `TOOL_DISPATCH_AND_EFFECT` | `task_v3b_exec` | `appr-3b9f6a411c084cc68457ba82dc3696c8` | `VERIFIED` | `file_exists=True`, exact authorized content read back |
| 5 | `ANNOTATION_CLEANUP` | `task_v3b_exec` | `appr-3b9f6a411c084cc68457ba82dc3696c8` | `CLEARED` | `hidden_immediately_on_complete` |

Additional unit assertions verified in `tests/ui/test_v3b_annotations_and_lifecycle.py::test_full_approval_to_single_attempt_claim_to_effect_verification`:
- Session isolation: `am.list_pending_approvals(session_id="s_other")` returns `0` entries while `s_lc` has `1`.
- Expiry enforcement: `ttl_seconds=-1.0` followed by `am.expire_overdue_approvals()` removes the entry from pending and marks status `EXPIRED`.

## 3. Voice Approval Guard Hardening (`interaction/routing/pending_resolver.py`)

`PendingInteractionResolver.resolve()` enforces fail-closed guards before any voice confirmation can approve a pending request:

| Threat / Condition | Guard | Return Reason | Left Pending? |
|---|---|---|---|
| TTS echo (`is_tts_echo=True` or `source in ("TTS", "TTS_ECHO")`) | Explicit echo block | `tts_echo_cannot_approve` | Yes |
| Untrusted source (`TOOL`, `TOOL_OUTPUT`, `WEB`, `WEB_CONTENT`, `DOCUMENT`, `ASSISTANT`, `UNTRUSTED`, `SYSTEM`) | Source allow/block check | `untrusted_source_cannot_approve` | Yes |
| Missing `stt_confidence` when `source == "VOICE"` | Fail-closed confidence check | `missing_stt_confidence_voice_approval_left_pending` | Yes |
| Invalid / non-numeric `stt_confidence` | Type/value guard | `invalid_stt_confidence_voice_approval_left_pending` | Yes |
| Low `stt_confidence < 0.70` | Threshold check | `low_confidence_voice_approval_left_pending` | Yes |
| Stale `expected_revision != pending_conf.revision` | Revision pinning | `stale_approval_revision` | Yes |
| Multiple unresolved requests across `ApprovalManager` + `PendingInteractionManager` | Cross-store ambiguity check (`total_pending > 1`) | Clarifies instead of approving | Yes |

Verified by `tests/ui/test_v3b_annotations_and_lifecycle.py::test_voice_approval_rejects_missing_conf_tts_echo_and_stale_revision`.

## 4. Honest Evidence Boundaries

- The approval-to-effect trace exercised SAM's real SQLite `ApprovalManager` and `TaskStateStore` classes directly against a temporary isolated database with `automated_test_owner_sim` supplying the approval decision.
- It must **not** be reported as a physical human clicking a live desktop Permission Centre card in an interactive end-to-end session.
- Full multi-step orchestrator/scheduler continuation with live human approval in an interactive desktop session remains an owner acceptance activity alongside `PHYSICAL_SAFETY_PENDING`.
