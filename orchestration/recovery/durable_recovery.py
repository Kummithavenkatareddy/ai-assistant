"""
Durable Queue Crash Recovery Service for Sam Orchestration.
orchestration/recovery/durable_recovery.py

Reconstructs safe queued/approved/interrupted parent tasks from persistent
TaskStateStore and ApprovalManager records while preserving OUTCOME_UNKNOWN
and completed/cancelled non-replay guarantees.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Dict

from logs.logger import logger


class DurableQueueRecoveryService:
    """Cohesive startup/recovery coordinator owned by Orchestrator."""

    def __init__(
        self,
        *,
        get_task_store: Callable[[], Any],
        get_scheduler: Callable[[], Any],
        get_approval_manager: Callable[[], Any],
        plan_and_schedule_fn: Callable[..., Any],
        schedule_parent_fn: Callable[..., Any],
    ) -> None:
        self._get_task_store = get_task_store
        self._get_scheduler = get_scheduler
        self._get_approval_manager = get_approval_manager
        self._plan_and_schedule = plan_and_schedule_fn
        self._schedule_parent = schedule_parent_fn
        self._lock = threading.RLock()

    def recover(self) -> Dict[str, Any]:
        with self._lock:
            return self._recover_locked()

    def _recover_locked(self) -> Dict[str, Any]:
        from pydantic import ValidationError
        from contracts.agents.orchestration import OrchestrationRequest
        from contracts.agents.execution import StepExecutionReport
        from orchestration.task_graph.task import Task
        from orchestration.task_graph.task_graph import TaskGraph
        from orchestration.task_graph.states import TaskStatus
        from security.approval_manager import ApprovalManager

        store = self._get_task_store()
        scheduler = self._get_scheduler()
        am = self._get_approval_manager()
        if str(store.db_path) != ":memory:" and os.path.abspath(str(am.db_path)) != os.path.abspath(str(store.db_path)):
            am = ApprovalManager(
                db_path=str(store.db_path),
                process_instance_id=am.process_instance_id,
                audit_ledger=am.audit_ledger,
            )
        am.expire_overdue_approvals()
        now = time.time()
        recovered = []

        for parent in store.get_nonterminal_canonical_tasks():
            tid = parent.task_id
            if parent.parent_task_id:
                continue
            if parent.status in ("OUTCOME_UNKNOWN", "PAUSED"):
                continue
            events = store.get_task_events(tid, limit=100000)
            plan = store.get_latest_task_plan(tid)
            task_approvals = am.get_approvals_for_parent_or_task(tid) if hasattr(am, "get_approvals_for_parent_or_task") else []
            if parent.status == "WAITING_FOR_USER" and (not task_approvals or not plan):
                continue

            admission = next((event["payload"] for event in events if event["event_type"] == "REQUEST_ACCEPTED"), None)
            try:
                if admission is None:
                    raise ValueError("Missing durable admission")
                req = OrchestrationRequest.from_dict(admission)
                if not req.goal.strip() or req.task_id != tid or req.session_id != parent.session_id:
                    raise ValueError("Invalid durable admission identity or goal")
            except (ValidationError, ValueError, TypeError):
                if parent.status == "WAITING_FOR_USER":
                    continue
                target = (
                    "OUTCOME_UNKNOWN" if parent.status in ("RUNNING", "VERIFYING", "RECOVERING")
                    else "PAUSED" if parent.status == "WAITING_FOR_RESOURCE" else "WAITING_FOR_USER"
                )
                ok, _, _ = store.transition_canonical_task(
                    tid,
                    target,
                    from_state=parent.status,
                    reason="Recovery blocked: missing or invalid durable admission",
                    updates={
                        "waiting_reason": "Recovery requires review of the original request",
                        "pending_question": "This saved task cannot be safely resumed. Please review it or submit a new request.",
                        "resumable": False,
                    },
                )
                if not ok:
                    raise RuntimeError(f"Could not safely park invalid recovery record {tid}")
                store.persist_lifecycle_event(tid, "RECOVERY_BLOCKED", {
                    "reason_code": "INVALID_DURABLE_ADMISSION",
                    "status": target,
                })
                logger.warning("[RECOVERY] Parked task %s: missing or invalid durable admission", tid)
                recovered.append({"task_id": tid, "action": "REVIEW_REQUIRED"})
                continue

            if plan and scheduler.inspect_graph(plan["plan_id"]) is not None:
                continue

            if parent.status == "WAITING_FOR_USER":
                if not task_approvals or not plan:
                    continue
                data_tmp = plan.get("plan_data") or {}
                attempts_w = list(store.get_task_execution_attempts(tid))
                for step in (data_tmp.get("tasks") or []):
                    attempts_w.extend(store.get_task_execution_attempts(step["task_id"]))
                invoking_ev = {
                    ev["payload"].get("child_task_id")
                    for ev in events
                    if ev["event_type"] == "STEP_INVOKING" and ev["payload"].get("plan_id") == plan["plan_id"]
                }
                reports_w = {
                    ev["payload"]["child_task_id"]: ev["payload"]["report"]
                    for ev in events
                    if ev["event_type"] == "EXECUTION_REPORT" and ev["payload"].get("plan_id") == plan["plan_id"]
                }
                if (
                    bool(invoking_ev - reports_w.keys())
                    or any(a["status"] in ("INVOKING", "OUTCOME_UNKNOWN") for a in attempts_w)
                    or any(r.get("outcome") == "OUTCOME_UNKNOWN" for r in reports_w.values())
                ):
                    store.transition_canonical_task(
                        tid, "OUTCOME_UNKNOWN", from_state="WAITING_FOR_USER",
                        reason="Recovery preserved uncertain invocation",
                    )
                    store.persist_lifecycle_event(tid, "RECOVERY_APPLIED", {"action": "PRESERVED_OUTCOME_UNKNOWN"})
                    recovered.append({"task_id": tid, "action": "PRESERVED_OUTCOME_UNKNOWN"})
                    continue

                rebound_approved = []
                for appr in task_approvals:
                    if (
                        appr.get("status") == "APPROVED"
                        and not appr.get("claimed_by_attempt_id")
                        and float(appr.get("expires_at_utc") or 0.0) > now
                    ):
                        if am.rebind_approved_approval_for_recovery(appr["approval_id"]):
                            rebound_approved.append(appr)
                has_live_pending = any(
                    a.get("status") == "PENDING"
                    and a.get("process_instance_id") == am.process_instance_id
                    and float(a.get("expires_at_utc") or 0.0) > now
                    for a in task_approvals
                )
                has_crash_revoked_pending = any(
                    a.get("status") == "REVOKED"
                    and a.get("revocation_reason") in ("PROCESS_RESTARTED", "PROCESS_CRASH_RECOVERY")
                    for a in task_approvals
                )
                has_expired_unhandled = (
                    any(a.get("status") == "EXPIRED" for a in task_approvals)
                    and not rebound_approved
                    and not has_live_pending
                )
                if has_expired_unhandled and not has_crash_revoked_pending:
                    store.transition_canonical_task(
                        tid, "EXPIRED", from_state="WAITING_FOR_USER",
                        reason="Pending human approval expired before recovery",
                    )
                    store.persist_lifecycle_event(tid, "RECOVERY_APPLIED", {"action": "EXPIRED_PENDING_APPROVAL"})
                    recovered.append({"task_id": tid, "action": "EXPIRED_PENDING_APPROVAL"})
                    continue
                if not rebound_approved and not has_crash_revoked_pending:
                    continue

            try:
                if not plan:
                    if parent.status not in ("CREATED", "QUEUED", "PLANNING"):
                        raise ValueError("Active parent has no durable plan")
                    if parent.status == "CREATED":
                        store.transition_canonical_task(tid, "QUEUED", from_state="CREATED", reason="Recovery admission")
                    self._plan_and_schedule(req)
                    if store.get_canonical_task(tid).status == "FAILED":
                        raise RuntimeError("Recovered planning or admission failed")
                    action = "PLANNING_RESUMED"
                else:
                    data = plan["plan_data"]
                    if not isinstance(data.get("tasks"), list) or not data["tasks"]:
                        raise ValueError("Invalid persisted plan")
                    all_reports = {
                        event["payload"]["child_task_id"]: event["payload"]["report"]
                        for event in events
                        if event["event_type"] == "EXECUTION_REPORT" and event["payload"].get("plan_id") == plan["plan_id"]
                    }
                    reports = {
                        cid: rep for cid, rep in all_reports.items()
                        if rep.get("outcome") != "WAITING_FOR_CONFIRMATION"
                    }
                    invoking = {
                        event["payload"]["child_task_id"]
                        for event in events
                        if event["event_type"] == "STEP_INVOKING" and event["payload"].get("plan_id") == plan["plan_id"]
                    }
                    attempts = list(store.get_task_execution_attempts(tid))
                    for step in data["tasks"]:
                        attempts.extend(store.get_task_execution_attempts(step["task_id"]))
                    unknown = bool(invoking - all_reports.keys()) or any(
                        attempt["status"] in ("INVOKING", "OUTCOME_UNKNOWN") for attempt in attempts
                    )
                    unknown = unknown or any(report["outcome"] == "OUTCOME_UNKNOWN" for report in all_reports.values())
                    if unknown:
                        store.transition_canonical_task(
                            tid, "OUTCOME_UNKNOWN", reason="Recovery preserved uncertain invocation"
                        )
                        action = "PRESERVED_OUTCOME_UNKNOWN"
                    else:
                        approved_by_child: Dict[str, Dict[str, Any]] = {}
                        for appr in task_approvals:
                            if (
                                appr.get("status") == "APPROVED"
                                and not appr.get("claimed_by_attempt_id")
                                and float(appr.get("expires_at_utc") or 0.0) > now
                                and am.rebind_approved_approval_for_recovery(appr["approval_id"])
                            ):
                                approved_by_child[appr["task_id"]] = appr

                        graph = TaskGraph(graph_id=plan["plan_id"], session_id=parent.session_id)
                        for step in data["tasks"]:
                            if step.get("parent_task_id") != tid:
                                raise ValueError("Persisted child/parent binding mismatch")
                            child = Task(
                                task_id=step["task_id"],
                                parent_task_id=tid,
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
                            if child.task_id in reports:
                                report = StepExecutionReport.from_dict(reports[child.task_id])
                                if report.task_id != child.task_id or report.step_id != child.step_id:
                                    raise ValueError("Persisted execution report identity mismatch")
                                child.attempt_id = report.attempt_id
                                result = report.to_action_result()
                                if report.is_success:
                                    result = scheduler._verify_assigned_step(child, result)
                                child.result = result
                                child.transition_to(TaskStatus.COMPLETED if result.verified else TaskStatus.FAILED, force=True)
                            elif child.task_id in approved_by_child:
                                child.confirmation_state = "CONFIRMED"
                                child.execution_context["approved_approval_id"] = approved_by_child[child.task_id]["approval_id"]
                            graph.add_task(child)
                        for step in data["tasks"]:
                            for dependency in step["dependencies"]:
                                graph.add_dependency(step["task_id"], dependency)
                        graph.validate()
                        if parent.status == "QUEUED":
                            store.transition_canonical_task(tid, "PLANNING", from_state="QUEUED", reason="Recover validated plan")
                        current = store.get_canonical_task(tid)
                        if not current or current.status in ("CANCELLED", "COMPLETED", "FAILED", "EXPIRED", "PARTIALLY_COMPLETED", "OUTCOME_UNKNOWN"):
                            continue
                        if current.status in ("PLANNING", "VERIFYING", "RECOVERING", "WAITING_FOR_USER"):
                            store.transition_canonical_task(tid, "RUNNING", from_state=current.status, reason="Recover original plan")
                        self._schedule_parent(req, graph)
                        action = "PLAN_RESUMED"
                store.persist_lifecycle_event(tid, "RECOVERY_APPLIED", {"action": action})
                recovered.append({"task_id": tid, "action": action})
            except Exception as exc:
                store.persist_lifecycle_event(tid, "RECOVERY_FAILED", {"error_type": type(exc).__name__})
                raise RuntimeError(f"Recovery failed for {tid}") from exc

        return {"recovered_count": len(recovered), "tasks": recovered}
