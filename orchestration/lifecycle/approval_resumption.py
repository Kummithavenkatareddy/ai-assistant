"""
Approval Resumption Coordinator for Sam Orchestration.
orchestration/lifecycle/approval_resumption.py

Subordinate lifecycle collaborator delegated by Orchestrator:
- Resolves human approval decisions across REST, WebSocket, and conversational paths.
- Enforces binding verification via ApprovalManager and resumes parked/active graphs
  through DeterministicScheduler without ever invoking OS drivers directly.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional

from events.state import emit_event
from logs.logger import logger


def rehydrate_step_from_reports(
    *,
    child: Any,
    reports: Dict[str, Any],
    verifications: Dict[tuple[str, str], Dict[str, Any]],
    scheduler: Any,
) -> bool:
    """
    Reconstructs a persisted child step's execution and verification result without
    re-running side effects or repeating deterministic verification when a bound
    VERIFICATION_REPORT already exists for `(child.task_id, report.attempt_id)`.
    """
    from contracts.agents.execution import StepExecutionReport
    from contracts.agents.verification import VerificationReport
    from orchestration.task_graph.states import TaskStatus

    if child.task_id not in reports:
        return False

    report = StepExecutionReport.from_dict(reports[child.task_id])
    if report.task_id != child.task_id or report.step_id != child.step_id:
        raise ValueError("Persisted execution report identity mismatch")
    child.attempt_id = report.attempt_id
    res = report.to_action_result()

    persisted_ver = verifications.get((child.task_id, report.attempt_id))
    if persisted_ver is not None:
        v_rep = VerificationReport.from_dict(persisted_ver)
        res = v_rep.to_action_result(res)
        child.verified = bool(v_rep.is_verified)
    elif report.is_success:
        res = scheduler._verify_assigned_step(child, res)

    child.result = res
    child.transition_to(TaskStatus.COMPLETED if res.verified else TaskStatus.FAILED, force=True)
    return True


class ApprovalResumptionCoordinator:
    """Cohesive approval resolution & graph resumption coordinator owned by Orchestrator."""

    def __init__(
        self,
        *,
        get_task_store: Callable[[], Any],
        get_scheduler: Callable[[], Any],
        get_approval_manager: Callable[[], Any],
        schedule_parent_fn: Callable[..., Any],
    ) -> None:
        self._get_task_store = get_task_store
        self._get_scheduler = get_scheduler
        self._get_approval_manager = get_approval_manager
        self._schedule_parent = schedule_parent_fn

    def resume_parked_parent_with_approval(self, parent_task_id: str, approval_rec: Dict[str, Any]) -> bool:
        """Rebuilds an offline/parked plan from TaskStateStore and dispatches the newly approved step cleanly."""
        if not parent_task_id:
            return False
        from contracts.agents.orchestration import OrchestrationRequest
        from contracts.agents.execution import StepExecutionReport
        from orchestration.task_graph.task import Task
        from orchestration.task_graph.task_graph import TaskGraph
        from orchestration.task_graph.states import TaskStatus

        store = self._get_task_store()
        scheduler = self._get_scheduler()
        parent = store.get_canonical_task(parent_task_id)
        if not parent or parent.status in ("CANCELLED", "COMPLETED", "FAILED", "EXPIRED", "PARTIALLY_COMPLETED", "OUTCOME_UNKNOWN"):
            return False
        plan = store.get_latest_task_plan(parent_task_id)
        if not plan:
            return False
        if scheduler.inspect_graph(plan["plan_id"]) is not None:
            return scheduler.confirm_task(approval_rec["task_id"], approval_id=approval_rec["approval_id"])

        events = store.get_task_events(parent_task_id, limit=100000)
        admission = next((e["payload"] for e in events if e["event_type"] == "REQUEST_ACCEPTED"), None)
        if not admission:
            return False
        req = OrchestrationRequest.from_dict(admission)
        data = plan.get("plan_data") or {}
        reports = {
            e["payload"]["child_task_id"]: e["payload"]["report"]
            for e in events
            if e["event_type"] == "EXECUTION_REPORT"
            and e["payload"].get("plan_id") == plan["plan_id"]
            and e["payload"].get("report", {}).get("outcome") != "WAITING_FOR_CONFIRMATION"
        }
        verifications = {
            (
                str(e["payload"].get("report", {}).get("task_id") or e["payload"].get("child_task_id") or ""),
                str(e["payload"].get("report", {}).get("attempt_id") or ""),
            ): e["payload"]["report"]
            for e in events
            if e["event_type"] == "VERIFICATION_REPORT"
            and e["payload"].get("plan_id") == plan["plan_id"]
            and isinstance(e["payload"].get("report"), dict)
        }
        am = self._get_approval_manager()
        am.rebind_approved_approval_for_recovery(approval_rec["approval_id"])

        graph = TaskGraph(graph_id=plan["plan_id"], session_id=parent.session_id)
        for step in (data.get("tasks") or []):
            child = Task(
                task_id=step["task_id"],
                parent_task_id=parent_task_id,
                step_id=step["step_id"],
                session_id=parent.session_id,
                goal=step["goal"],
                tool_name=step["tool_name"],
                tool_arguments=step["tool_arguments"],
                input_context=step["input_context"],
                required_resources=step["required_resources"],
                timeout=step["timeout"],
                retry_policy={"max_retries": 0},
            )
            if not rehydrate_step_from_reports(
                child=child,
                reports=reports,
                verifications=verifications,
                scheduler=scheduler,
            ) and child.task_id == approval_rec["task_id"]:
                child.confirmation_state = "CONFIRMED"
                child.execution_context["approved_approval_id"] = approval_rec["approval_id"]
            graph.add_task(child)
        for step in (data.get("tasks") or []):
            for dep in step.get("dependencies", []):
                graph.add_dependency(step["task_id"], dep)
        graph.validate()
        if parent.status in ("WAITING_FOR_USER", "RECOVERING", "PAUSED"):
            store.transition_canonical_task(parent_task_id, "RUNNING", from_state=parent.status, reason="Approval granted; resuming plan")
        self._schedule_parent(req, graph)
        return True

    def resolve_approval(
        self,
        *,
        decision: str,
        approval_id: Optional[str] = None,
        confirmation_id: Optional[str] = None,
        user_id: str = "desktop_user",
        session_id: Optional[str] = None,
        parent_task_id: Optional[str] = None,
        plan_id: Optional[str] = None,
        plan_version: Optional[str] = None,
        approved_arguments: Optional[Dict[str, Any]] = None,
        approval_method: str = "UI_BUTTON",
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Single canonical approval resolution control-plane implementation."""
        from security.approval_manager import (
            ApprovalError,
            ApprovalExpiredError,
            ApprovalBindingMismatchError,
            InvalidApprovalStateError,
            ProcessInstanceMismatchError,
        )

        norm_dec = str(decision or "").strip().upper()
        if norm_dec in ("APPROVED", "CONFIRMED", "APPROVE", "YES"):
            target_decision = "APPROVED"
        elif norm_dec in ("REJECTED", "DENIED", "REJECT", "NO", "CANCEL"):
            target_decision = "REJECTED"
        else:
            return {
                "success": False,
                "status": "INVALID_DECISION",
                "error_code": "INVALID_DECISION",
                "approval_id": approval_id,
                "message": f"Unsupported approval decision '{decision}'. Expected 'APPROVED' or 'REJECTED'.",
            }

        am = self._get_approval_manager()
        store = self._get_task_store()
        scheduler = self._get_scheduler()

        resolved_rec = None
        if approval_id:
            resolved_rec = am.get_approval(approval_id)
        if resolved_rec is None and confirmation_id:
            if hasattr(am, "find_approval_by_confirmation_id"):
                resolved_rec = am.find_approval_by_confirmation_id(confirmation_id)
            if resolved_rec is None:
                try:
                    from interaction.pending.confirmation_manager import get_confirmation_manager
                    pend = get_confirmation_manager().get_pending()
                    if pend and pend.confirmation_id == confirmation_id and getattr(pend, "approval_id", None):
                        resolved_rec = am.get_approval(pend.approval_id)
                except Exception:
                    pass

        if resolved_rec is None:
            return {
                "success": False,
                "status": "NOT_FOUND",
                "error_code": "APPROVAL_NOT_FOUND",
                "approval_id": approval_id,
                "message": "Approval record not found.",
            }

        appr_id = resolved_rec["approval_id"]
        child_task_id = resolved_rec["task_id"]
        bound_parent = resolved_rec.get("parent_task_id") or parent_task_id or ""
        bound_step = resolved_rec.get("step_id") or ""
        bound_plan_id = resolved_rec.get("plan_id") or ""
        bound_plan_version = str(resolved_rec.get("plan_version") or "")
        bound_session = resolved_rec.get("session_id") or ""

        if session_id and bound_session and bound_session != session_id:
            return {
                "success": False,
                "status": "REJECTED_SESSION_MISMATCH",
                "error_code": "SESSION_MISMATCH",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "message": f"Approval '{appr_id}' does not belong to session '{session_id}'.",
            }
        if parent_task_id and resolved_rec.get("parent_task_id") and resolved_rec["parent_task_id"] != parent_task_id:
            return {
                "success": False,
                "status": "BINDING_MISMATCH",
                "error_code": "PARENT_TASK_MISMATCH",
                "approval_id": appr_id,
                "message": "Parent task binding mismatch.",
            }
        if plan_id and bound_plan_id and bound_plan_id != plan_id:
            return {
                "success": False,
                "status": "BINDING_MISMATCH",
                "error_code": "PLAN_MISMATCH",
                "approval_id": appr_id,
                "message": "Plan binding mismatch.",
            }
        if plan_version and bound_plan_version and bound_plan_version != str(plan_version):
            return {
                "success": False,
                "status": "BINDING_MISMATCH",
                "error_code": "PLAN_VERSION_MISMATCH",
                "approval_id": appr_id,
                "message": "Plan version binding mismatch.",
            }

        cur_status = resolved_rec["status"]
        if cur_status == "EXPIRED":
            return {
                "success": False,
                "status": "EXPIRED",
                "error_code": "APPROVAL_EXPIRED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "idempotent": True,
                "message": "Approval already expired.",
            }
        if cur_status == "REVOKED":
            return {
                "success": target_decision == "REJECTED",
                "status": "REVOKED",
                "error_code": "APPROVAL_REVOKED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "idempotent": True,
                "message": "Approval was already revoked.",
            }
        if cur_status == "REJECTED":
            if target_decision == "REJECTED":
                return {
                    "success": True,
                    "status": "REJECTED",
                    "approval_id": appr_id,
                    "task_id": child_task_id,
                    "parent_task_id": bound_parent or None,
                    "step_id": bound_step or None,
                    "idempotent": True,
                    "resumed": False,
                    "message": "Approval already rejected.",
                }
            return {
                "success": False,
                "status": "REJECTED",
                "error_code": "CONFLICTING_DECISION",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "message": "Approval was already rejected and cannot be approved.",
            }
        if cur_status in ("APPROVED", "CLAIMED", "CONSUMED", "FAILED_EXECUTION") and target_decision == "APPROVED":
            return {
                "success": True,
                "status": cur_status,
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "idempotent": True,
                "resumed": False,
                "message": f"Approval already in '{cur_status}' state.",
            }

        if bound_parent:
            parent_state = store.get_canonical_task(bound_parent)
            if parent_state is not None:
                if session_id and parent_state.session_id and parent_state.session_id != session_id:
                    return {
                        "success": False,
                        "status": "REJECTED_SESSION_MISMATCH",
                        "error_code": "SESSION_MISMATCH",
                        "approval_id": appr_id,
                        "message": "Parent task session mismatch.",
                    }
                if parent_state.status in ("CANCELLED", "COMPLETED", "FAILED", "EXPIRED", "PARTIALLY_COMPLETED", "OUTCOME_UNKNOWN"):
                    if resolved_rec["status"] == "PENDING":
                        am.revoke_approvals_for_task(bound_parent, reason=f"Parent already {parent_state.status}")
                    return {
                        "success": False,
                        "status": parent_state.status,
                        "error_code": f"PARENT_{parent_state.status}",
                        "approval_id": appr_id,
                        "task_id": child_task_id,
                        "parent_task_id": bound_parent,
                        "step_id": bound_step or None,
                        "message": f"Cannot resolve approval: parent task is already {parent_state.status}.",
                    }
            latest_plan = store.get_latest_task_plan(bound_parent)
            if latest_plan and bound_plan_id:
                if str(latest_plan.get("plan_id")) != bound_plan_id or str(latest_plan.get("version")) != bound_plan_version:
                    return {
                        "success": False,
                        "status": "STALE_PLAN_VERSION",
                        "error_code": "STALE_PLAN_VERSION",
                        "approval_id": appr_id,
                        "task_id": child_task_id,
                        "parent_task_id": bound_parent,
                        "step_id": bound_step or None,
                        "message": "Approval refers to a superseded plan version.",
                    }

        if cur_status == "PENDING" and float(resolved_rec.get("expires_at_utc") or 0.0) <= time.time():
            am.expire_overdue_approvals()
            scheduler.reject_task(child_task_id, reason="Approval expired before resolution", error_type="ApprovalExpiredError")
            emit_event("APPROVAL_RESOLVED", {"approval_id": appr_id, "task_id": child_task_id, "status": "EXPIRED"})
            return {
                "success": False,
                "status": "EXPIRED",
                "error_code": "APPROVAL_EXPIRED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "message": "Approval expired before a decision was recorded.",
            }

        if cur_status in ("APPROVED", "CLAIMED", "CONSUMED", "FAILED_EXECUTION"):
            if cur_status == "APPROVED":
                attempts = store.get_task_execution_attempts(child_task_id)
                if not any(a.get("status") in ("INVOKING", "OUTCOME_UNKNOWN", "SUCCEEDED") for a in attempts):
                    revoked_ok = am.revoke_approval(appr_id, reason=reason or "Revoked by user before invocation")
                    if revoked_ok:
                        scheduler.reject_task(child_task_id, reason=reason or "Approval revoked before invocation")
                        emit_event("APPROVAL_RESOLVED", {
                            "approval_id": appr_id,
                            "task_id": child_task_id,
                            "parent_task_id": bound_parent or None,
                            "step_id": bound_step or None,
                            "status": "REVOKED",
                        })
                        return {
                            "success": True,
                            "status": "REVOKED",
                            "approval_id": appr_id,
                            "task_id": child_task_id,
                            "parent_task_id": bound_parent or None,
                            "step_id": bound_step or None,
                            "resumed": False,
                            "message": "Approval revoked before execution commenced.",
                        }
            return {
                "success": False,
                "status": cur_status,
                "error_code": "ALREADY_IN_FLIGHT_OR_CONSUMED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "message": f"Cannot reject approval in '{cur_status}' state after claim/invocation.",
            }

        try:
            am.record_human_decision(
                approval_id=appr_id,
                decision=target_decision,
                user_id=user_id,
                approval_method=approval_method,
                approved_arguments=approved_arguments if target_decision == "APPROVED" else None,
                session_id=session_id or None,
                expected_parent_task_id=bound_parent or None,
                expected_step_id=bound_step or None,
                expected_plan_id=bound_plan_id or None,
                expected_plan_version=bound_plan_version or None,
                reason=reason or "",
            )
        except ApprovalExpiredError:
            scheduler.reject_task(child_task_id, reason="Approval expired before decision", error_type="ApprovalExpiredError")
            emit_event("APPROVAL_RESOLVED", {"approval_id": appr_id, "task_id": child_task_id, "status": "EXPIRED"})
            return {
                "success": False,
                "status": "EXPIRED",
                "error_code": "APPROVAL_EXPIRED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "message": "Approval expired before resolution.",
            }
        except (ApprovalBindingMismatchError, ProcessInstanceMismatchError, InvalidApprovalStateError, ApprovalError) as err:
            return {
                "success": False,
                "status": "REJECTED_BINDING_OR_STATE",
                "error_code": type(err).__name__,
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "message": str(err),
            }

        try:
            from interaction.pending.confirmation_manager import get_confirmation_manager
            cm = get_confirmation_manager()
            pend = cm.get_pending()
            if target_decision == "APPROVED":
                args_to_cache = resolved_rec.get("arguments") or {}
                cm.mark_confirmed(
                    goal_id=child_task_id,
                    action_name=resolved_rec["tool_name"],
                    parameters=args_to_cache,
                    approval_id=appr_id,
                )
                if pend and (getattr(pend, "approval_id", None) == appr_id or pend.goal_id == child_task_id):
                    cm.resolve_explicit("CONFIRMED", reason=reason or "User approved", approval_id=appr_id)
            else:
                if pend and (getattr(pend, "approval_id", None) == appr_id or pend.goal_id == child_task_id):
                    cm.resolve_explicit("REJECTED", reason=reason or "User rejected", approval_id=appr_id)
        except Exception as cm_err:
            logger.debug(f"[ApprovalResumption] ConfirmationManager sync notice: {cm_err}")

        if target_decision == "APPROVED":
            if bound_parent:
                store.persist_lifecycle_event(bound_parent, "APPROVAL_GRANTED", {
                    "approval_id": appr_id,
                    "child_task_id": child_task_id,
                    "step_id": bound_step,
                    "plan_id": bound_plan_id,
                    "plan_version": bound_plan_version,
                    "approved_by": user_id,
                    "approval_method": approval_method,
                })
            resumed = scheduler.confirm_task(child_task_id, approval_id=appr_id)
            if not resumed and bound_parent:
                updated_rec = am.get_approval(appr_id) or resolved_rec
                resumed = self.resume_parked_parent_with_approval(bound_parent, updated_rec)
            emit_event("APPROVAL_RESOLVED", {
                "approval_id": appr_id,
                "confirmation_id": resolved_rec.get("confirmation_id") or confirmation_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "status": "APPROVED",
                "resumed": resumed,
            })
            return {
                "success": True,
                "status": "APPROVED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "resumed": bool(resumed),
                "message": "Approval granted and step scheduled for resumption.",
            }
        else:
            if bound_parent:
                store.persist_lifecycle_event(bound_parent, "APPROVAL_REJECTED", {
                    "approval_id": appr_id,
                    "child_task_id": child_task_id,
                    "step_id": bound_step,
                    "plan_id": bound_plan_id,
                    "plan_version": bound_plan_version,
                    "rejected_by": user_id,
                    "approval_method": approval_method,
                    "reason": reason or "Rejected by user",
                })
            scheduler.reject_task(child_task_id, reason=reason or "Approval rejected by user")
            emit_event("APPROVAL_RESOLVED", {
                "approval_id": appr_id,
                "confirmation_id": resolved_rec.get("confirmation_id") or confirmation_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "status": "REJECTED",
                "resumed": False,
            })
            return {
                "success": True,
                "status": "REJECTED",
                "approval_id": appr_id,
                "task_id": child_task_id,
                "parent_task_id": bound_parent or None,
                "step_id": bound_step or None,
                "resumed": False,
                "message": "Approval rejected and suspended step aborted.",
            }
