"""
Task Cancellation & Versioned Modification Coordinator for Sam Orchestration.
orchestration/lifecycle/cancellation_coordinator.py
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

from events.state import emit_event
from logs.logger import logger


class TaskCancellationCoordinator:
    """Subordinate lifecycle coordinator for cancellation and safe plan modifications."""

    def __init__(
        self,
        *,
        get_task_store: Callable[[], Any],
        get_scheduler: Callable[[], Any],
        get_approval_manager: Callable[[], Any],
        get_pending_manager: Callable[[], Any],
        plan_task_graph_fn: Callable[..., Any],
    ) -> None:
        self._get_task_store = get_task_store
        self._get_scheduler = get_scheduler
        self._get_approval_manager = get_approval_manager
        self._get_pending_manager = get_pending_manager
        self._plan_task_graph = plan_task_graph_fn

    def cancel_task_detailed(
        self,
        task_id: str,
        reason: str = "Cancelled by user",
        session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Authoritatively cancels a task while preserving INVOKING / OUTCOME_UNKNOWN guards."""
        from contracts.task_state import TaskStateEnum

        clean_id = str(task_id or "").strip()
        if not clean_id:
            return {
                "task_id": clean_id,
                "success": False,
                "cancellation_state": "NOT_FOUND",
                "status": "NOT_FOUND",
                "message": "Task identifier is required.",
            }

        store = self._get_task_store()
        sched = self._get_scheduler()

        parent = store.get_canonical_task(clean_id)
        if parent is None:
            sched_task = sched.inspect_task(clean_id) if sched and hasattr(sched, "inspect_task") else None
            if sched_task is None:
                return {
                    "task_id": clean_id,
                    "success": False,
                    "cancellation_state": "NOT_FOUND",
                    "status": "NOT_FOUND",
                    "message": f"Task '{clean_id}' not found.",
                }
            ok = bool(sched.cancel_task(clean_id, reason=reason))
            return {
                "task_id": clean_id,
                "success": ok,
                "cancellation_state": "CANCELLED" if ok else "REJECTED",
                "status": sched_task.status.value if hasattr(sched_task.status, "value") else str(sched_task.status),
                "message": "Scheduler task cancellation processed.",
            }

        if session_id and parent.session_id and parent.session_id != session_id:
            return {
                "task_id": clean_id,
                "success": False,
                "cancellation_state": "REJECTED_SESSION_MISMATCH",
                "status": parent.status,
                "message": f"Task '{clean_id}' does not belong to session '{session_id}'.",
            }

        def _collect_attempts() -> List[Dict[str, Any]]:
            all_attempts = list(store.get_task_execution_attempts(clean_id))
            seen_ids = {a.get("attempt_id") for a in all_attempts}
            plan = store.get_latest_task_plan(clean_id)
            child_ids: List[str] = []
            if plan and isinstance(plan.get("plan_data"), dict):
                for step in plan["plan_data"].get("tasks", []) or []:
                    if isinstance(step, dict) and step.get("task_id"):
                        child_ids.append(step["task_id"])
            if sched and hasattr(sched, "_tasks"):
                for t in list(getattr(sched, "_tasks", {}).values()):
                    if getattr(t, "parent_task_id", None) == clean_id and t.task_id not in child_ids:
                        child_ids.append(t.task_id)
            for cid in child_ids:
                for att in store.get_task_execution_attempts(cid):
                    aid = att.get("attempt_id")
                    if aid not in seen_ids:
                        all_attempts.append(att)
                        seen_ids.add(aid)
            return all_attempts

        attempts = _collect_attempts()
        if parent.status == TaskStateEnum.OUTCOME_UNKNOWN.value or any(
            a.get("status") in ("INVOKING", "OUTCOME_UNKNOWN") for a in attempts
        ):
            if sched:
                try:
                    if hasattr(sched, "cancel_parent_task"):
                        sched.cancel_parent_task(clean_id, reason=reason)
                except Exception as e:
                    logger.debug(f"[CancellationCoordinator] Cooperative sibling cancel note for {clean_id}: {e}")
            c_state = (
                "OUTCOME_UNKNOWN"
                if parent.status == TaskStateEnum.OUTCOME_UNKNOWN.value
                else "AWAITING_RECONCILIATION"
            )
            emit_event("TASK_CANCELLATION_REQUESTED", {
                "task_id": clean_id,
                "reason": reason,
                "status": c_state,
            })
            return {
                "task_id": clean_id,
                "success": False,
                "cancellation_state": c_state,
                "status": parent.status,
                "message": "Cancellation blocked: external effect may be in flight or unknown; state preserved.",
            }

        if parent.status in (
            TaskStateEnum.COMPLETED.value,
            TaskStateEnum.FAILED.value,
            TaskStateEnum.PARTIALLY_COMPLETED.value,
            TaskStateEnum.EXPIRED.value,
            "REJECTED",
        ):
            return {
                "task_id": clean_id,
                "success": False,
                "cancellation_state": "REJECTED_ALREADY_TERMINAL",
                "status": parent.status,
                "message": f"Task already in terminal state '{parent.status}'.",
            }

        if parent.status == TaskStateEnum.CANCELLED.value:
            if sched:
                try:
                    if hasattr(sched, "cancel_parent_task"):
                        sched.cancel_parent_task(clean_id, reason=reason)
                    else:
                        sched.cancel_task(clean_id, reason=reason)
                except Exception:
                    pass
            return {
                "task_id": clean_id,
                "success": True,
                "already_cancelled": True,
                "cancellation_state": "CANCELLED",
                "status": TaskStateEnum.CANCELLED.value,
                "message": "Task already cancelled.",
            }

        sched_info: Dict[str, Any] = {}
        if sched:
            try:
                if hasattr(sched, "cancel_parent_task"):
                    sched_info = sched.cancel_parent_task(clean_id, reason=reason)
                else:
                    sched.cancel_task(clean_id, reason=reason)
            except Exception as e:
                logger.debug(f"[CancellationCoordinator] Scheduler cancel note for {clean_id}: {e}")

        try:
            self._get_approval_manager().revoke_approvals_for_task(clean_id, reason=reason)
        except Exception:
            pass
        pim = self._get_pending_manager()
        if pim:
            try:
                pim.cancel(clean_id, session_id=parent.session_id)
            except Exception:
                pass
        try:
            from interaction.pending.confirmation_manager import get_confirmation_manager
            cm = get_confirmation_manager()
            pending_conf = cm.get_pending()
            if pending_conf and (
                pending_conf.goal_id == clean_id
                or str(pending_conf.goal_id).startswith(f"{clean_id}:")
            ):
                cm.resolve_explicit(
                    "REJECTED",
                    reason=reason,
                    approval_id=getattr(pending_conf, "approval_id", None),
                )
        except Exception:
            pass

        try:
            active_claims = store.get_active_claims()
            for c in active_claims:
                ctid = c.get("task_id", "")
                if ctid == clean_id or ctid.startswith(f"{clean_id}:"):
                    store.finalize_claim(c["claim_id"], status="CANCELLED")
        except Exception:
            pass

        if sched and sched_info.get("in_flight_signalled"):
            has_flight = getattr(sched, "has_in_flight_for_parent", None)
            deadline = time.monotonic() + 0.25
            while time.monotonic() < deadline:
                if has_flight and not has_flight(clean_id):
                    break
                time.sleep(0.01)

        latest_attempts = _collect_attempts()
        latest_parent = store.get_canonical_task(clean_id)
        if latest_parent and (
            latest_parent.status == TaskStateEnum.OUTCOME_UNKNOWN.value
            or any(a.get("status") in ("INVOKING", "OUTCOME_UNKNOWN") for a in latest_attempts)
        ):
            emit_event("TASK_CANCELLATION_REQUESTED", {
                "task_id": clean_id,
                "reason": reason,
                "status": "AWAITING_RECONCILIATION",
            })
            return {
                "task_id": clean_id,
                "success": False,
                "cancellation_state": "OUTCOME_UNKNOWN" if latest_parent.status == TaskStateEnum.OUTCOME_UNKNOWN.value else "AWAITING_RECONCILIATION",
                "status": latest_parent.status,
                "message": "External effect became in-flight or unknown during cancellation; uncertainty preserved.",
            }

        if latest_parent and latest_parent.status == TaskStateEnum.CANCELLED.value:
            emit_event("TASK_CANCELLED", {"task_id": clean_id, "reason": reason})
            return {
                "task_id": clean_id,
                "success": True,
                "cancellation_state": "CANCELLED",
                "status": TaskStateEnum.CANCELLED.value,
                "message": "Task cancelled.",
            }

        has_flight = getattr(sched, "has_in_flight_for_parent", None) if sched else None
        if has_flight and has_flight(clean_id):
            emit_event("TASK_CANCELLATION_REQUESTED", {
                "task_id": clean_id,
                "reason": reason,
                "status": "CANCELLATION_PENDING",
            })
            return {
                "task_id": clean_id,
                "success": True,
                "cancellation_state": "CANCELLATION_PENDING",
                "status": latest_parent.status if latest_parent else "RUNNING",
                "message": "Cancellation requested; cooperative unwind pending.",
            }

        success = False
        final_status = latest_parent.status if latest_parent else "UNKNOWN"
        try:
            res = store.transition_canonical_task(
                clean_id, target_state=TaskStateEnum.CANCELLED.value, reason=reason
            )
            success = bool(res[0] if isinstance(res, tuple) else res)
            refreshed = store.get_canonical_task(clean_id)
            if refreshed:
                final_status = refreshed.status
        except Exception as e:
            logger.debug(f"[CancellationCoordinator] State store cancel note for {clean_id}: {e}")

        if success:
            emit_event("TASK_CANCELLED", {"task_id": clean_id, "reason": reason})
            return {
                "task_id": clean_id,
                "success": True,
                "cancellation_state": "CANCELLED",
                "status": final_status,
                "message": "Task cancelled.",
            }

        return {
            "task_id": clean_id,
            "success": False,
            "cancellation_state": "REJECTED_ALREADY_TERMINAL" if final_status in (
                TaskStateEnum.COMPLETED.value,
                TaskStateEnum.FAILED.value,
                TaskStateEnum.PARTIALLY_COMPLETED.value,
            ) else "REJECTED",
            "status": final_status,
            "message": f"Task cancellation could not transition from '{final_status}'.",
        }

    def modify_task(
        self,
        task_id: str,
        variable_updates: Dict[str, Any],
        reason: str = "User task modification",
    ) -> bool:
        """Applies task modifications with live-execution / OUTCOME_UNKNOWN safety guards."""
        store = self._get_task_store()
        task = store.get_canonical_task(task_id)
        if not task or task.status == "OUTCOME_UNKNOWN":
            return False
        attempts = list(store.get_task_execution_attempts(task_id))
        sched = self._get_scheduler()
        if sched and hasattr(sched, "has_in_flight_for_parent") and sched.has_in_flight_for_parent(task_id):
            logger.warning(f"[CancellationCoordinator] Rejecting live modification for executing task '{task_id}'.")
            return False
        if any(a.get("status") in ("INVOKING", "OUTCOME_UNKNOWN") for a in attempts):
            logger.warning(f"[CancellationCoordinator] Rejecting modification for task '{task_id}' with INVOKING/OUTCOME_UNKNOWN attempt.")
            return False

        modified = store.modify_canonical_task(
            task_id=task_id,
            variable_updates=variable_updates,
            invalidate_milestones=True,
            reason=reason,
        )
        if modified:
            self.replan_task(task_id=task_id, reason=f"Modification: {reason}")
        return bool(modified)

    def replan_task(
        self,
        task_id: str,
        reason: str,
        failed_step_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Produces a new validated plan version for a task while superseding the prior plan."""
        from core.system_events.event_types import SystemEventType

        store = self._get_task_store()
        task = store.get_canonical_task(task_id)
        if not task:
            return None

        current_plan_info = store.get_latest_task_plan(task_id)
        current_version = current_plan_info["version"] if current_plan_info else 1
        new_version = current_version + 1

        emit_event(SystemEventType.ORCHESTRATOR_REPLAN_REQUESTED, {
            "task_id": task_id,
            "current_version": current_version,
            "new_version": new_version,
            "reason": reason,
        })

        if current_plan_info:
            store.update_task_plan_status(current_plan_info["plan_id"], "SUPERSEDED")

        new_graph = self._plan_task_graph(
            task.goal, session_id=task.session_id, request_id=f"replan_{task_id}_{new_version}"
        )
        new_plan_id = f"plan_{task_id}_v{new_version}"
        plan_data = new_graph.to_dict() if hasattr(new_graph, "to_dict") else {}
        store.save_task_plan(
            plan_id=new_plan_id,
            task_id=task_id,
            version=new_version,
            plan_data=plan_data,
            status="VALIDATED",
        )
        return {
            "plan_id": new_plan_id,
            "version": new_version,
            "task_id": task_id,
            "status": "VALIDATED",
        }
