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
            all_plans = store.list_task_plans(tid) if hasattr(store, "list_task_plans") else []
            plan = (
                (store.get_active_task_plan(tid) if hasattr(store, "get_active_task_plan") else None)
                or store.get_latest_task_plan(tid)
            )
            task_approvals = am.get_approvals_for_parent_or_task(tid) if hasattr(am, "get_approvals_for_parent_or_task") else []
            if parent.status == "WAITING_FOR_USER" and getattr(parent, "pending_modification_id", "") and not getattr(parent, "modification_pending", False):
                mod_rec = store.get_modification_request(parent.pending_modification_id) if hasattr(store, "get_modification_request") else None
                if mod_rec and str(mod_rec.get("status", "")).upper() == "CLARIFICATION_REQUIRED":
                    # Preserve open modification clarification + fenced prior plan cleanly across restart
                    continue
            if parent.status == "WAITING_FOR_USER" and not getattr(parent, "modification_pending", False) and (not task_approvals or not plan):
                continue

            admission = next((event["payload"] for event in events if event["event_type"] == "REQUEST_ACCEPTED"), None)
            try:
                if admission is None:
                    raise ValueError("Missing durable admission")
                req_payload = dict(admission)
                if parent.goal and req_payload.get("goal") != parent.goal:
                    req_payload["goal"] = parent.goal
                req = OrchestrationRequest.from_dict(req_payload)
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

            if parent.status in ("WAITING_FOR_USER", "WAITING_FOR_APPROVAL") and not getattr(parent, "modification_pending", False):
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
                        tid, "OUTCOME_UNKNOWN", from_state=parent.status,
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
                        tid, "EXPIRED", from_state=parent.status,
                        reason="Pending human approval expired before recovery",
                    )
                    store.persist_lifecycle_event(tid, "RECOVERY_APPLIED", {"action": "EXPIRED_PENDING_APPROVAL"})
                    recovered.append({"task_id": tid, "action": "EXPIRED_PENDING_APPROVAL"})
                    continue
                if not rebound_approved and not has_crash_revoked_pending:
                    continue

            try:
                # Aggregate attempts & events across ALL prior/active plans so uncertain side effects
                # on any fenced/superseded version are never overlooked after restart.
                all_attempts = list(store.get_task_execution_attempts(tid))
                for p_row in all_plans:
                    for step in ((p_row.get("plan_data") or {}).get("tasks") or []):
                        all_attempts.extend(store.get_task_execution_attempts(step["task_id"]))
                all_invoking_global = {
                    (ev["payload"].get("plan_id"), ev["payload"].get("child_task_id"))
                    for ev in events
                    if ev["event_type"] == "STEP_INVOKING"
                }
                all_reports_global = {
                    (ev["payload"].get("plan_id"), ev["payload"].get("child_task_id")): ev["payload"].get("report", {})
                    for ev in events
                    if ev["event_type"] == "EXECUTION_REPORT"
                }
                has_global_unknown = (
                    bool(all_invoking_global - all_reports_global.keys())
                    or any(a.get("status") in ("INVOKING", "OUTCOME_UNKNOWN") for a in all_attempts)
                    or any(rep.get("outcome") == "OUTCOME_UNKNOWN" for rep in all_reports_global.values())
                )

                # Phase 9E: Interrupted modification/fencing before replacement activation
                if getattr(parent, "modification_pending", False) or (
                    plan is not None and plan.get("status") in ("FENCED", "SUPERSEDED", "CANDIDATE")
                ):
                    if has_global_unknown:
                        store.transition_canonical_task(
                            tid,
                            "OUTCOME_UNKNOWN",
                            reason="Recovery preserved uncertain invocation during plan modification",
                            updates={
                                "modification_pending": False,
                                "pending_modification_id": "",
                                "resumable": False,
                            },
                        )
                        action = "PRESERVED_OUTCOME_UNKNOWN"
                    else:
                        store.transition_canonical_task(
                            tid,
                            "WAITING_FOR_USER",
                            reason="Interrupted plan modification parked safely without reactivating fenced plan",
                            updates={
                                "modification_pending": False,
                                "pending_modification_id": getattr(parent, "pending_modification_id", "") or "",
                                "pending_question": "The task update was interrupted before activation. Please confirm or resend your update.",
                                "waiting_reason": "Interrupted plan modification requires user confirmation",
                                "resumable": True,
                            },
                        )
                        action = "INTERRUPTED_MODIFICATION_PARKED"
                    store.persist_lifecycle_event(tid, "RECOVERY_APPLIED", {"action": action})
                    recovered.append({"task_id": tid, "action": action})
                    continue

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
                    verifications = {
                        (
                            str(event["payload"].get("report", {}).get("task_id") or event["payload"].get("child_task_id") or ""),
                            str(event["payload"].get("report", {}).get("attempt_id") or ""),
                        ): event["payload"]["report"]
                        for event in events
                        if event["event_type"] == "VERIFICATION_REPORT"
                        and event["payload"].get("plan_id") == plan["plan_id"]
                        and isinstance(event["payload"].get("report"), dict)
                    }
                    invoking = {
                        event["payload"]["child_task_id"]
                        for event in events
                        if event["event_type"] == "STEP_INVOKING" and event["payload"].get("plan_id") == plan["plan_id"]
                    }
                    attempts = list(store.get_task_execution_attempts(tid))
                    for step in data["tasks"]:
                        attempts.extend(store.get_task_execution_attempts(step["task_id"]))
                    unknown = (
                        has_global_unknown
                        or bool(invoking - all_reports.keys())
                        or any(attempt["status"] in ("INVOKING", "OUTCOME_UNKNOWN") for attempt in attempts)
                        or any(report["outcome"] == "OUTCOME_UNKNOWN" for report in all_reports.values())
                    )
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
                            from orchestration.lifecycle.approval_resumption import rehydrate_step_from_reports
                            if rehydrate_step_from_reports(
                                child=child,
                                reports=reports,
                                verifications=verifications,
                                scheduler=scheduler,
                            ):
                                pass
                            elif (step.get("input_context") or {}).get("preserved_verified") is True or step.get("status") == "COMPLETED":
                                from contracts.action_result import ActionResult
                                preserved_data = (
                                    step.get("output_data")
                                    or step.get("result_data")
                                    or (step.get("input_context") or {}).get("preserved_output")
                                    or {}
                                )
                                if not isinstance(preserved_data, dict):
                                    preserved_data = {}
                                child.verified = True
                                child.result = ActionResult(
                                    success=True,
                                    action=child.tool_name or child.goal,
                                    data=dict(preserved_data),
                                    message="Preserved verified completed step",
                                    verified=True,
                                    verification_status="VERIFIED",
                                    task_id=child.task_id,
                                    tool_name=child.tool_name,
                                )
                                child.transition_to(TaskStatus.COMPLETED, force=True)
                            if (
                                child.tool_name == "files.discover_project"
                                and child.verified
                                and child.result is not None
                                and isinstance(child.result.data, dict)
                            ):
                                _rp = str(child.result.data.get("repo_path") or child.result.data.get("path") or "").strip()
                                if _rp and os.path.isdir(_rp):
                                    try:
                                        from capabilities.filesystem.project_discovery import get_project_context_cache
                                        get_project_context_cache().record_verified(
                                            parent.session_id,
                                            _rp,
                                            project_name=str(child.result.data.get("repo_name") or child.result.data.get("name") or ""),
                                        )
                                    except Exception:
                                        pass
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
                        if current.status in ("PLANNING", "VERIFYING", "RECOVERING", "WAITING_FOR_USER", "WAITING_FOR_APPROVAL"):
                            store.transition_canonical_task(tid, "RUNNING", from_state=current.status, reason="Recover original plan")
                        self._schedule_parent(req, graph)
                        action = "PLAN_RESUMED"
                store.persist_lifecycle_event(tid, "RECOVERY_APPLIED", {"action": action})
                recovered.append({"task_id": tid, "action": action})
            except Exception as exc:
                store.persist_lifecycle_event(tid, "RECOVERY_FAILED", {"error_type": type(exc).__name__})
                raise RuntimeError(f"Recovery failed for {tid}") from exc

        return {"recovered_count": len(recovered), "tasks": recovered}


def inspect_parked_historical_tasks(
    task_store: Any = None,
    stale_after_seconds: float = 3600.0,
) -> Dict[str, Any]:
    """
    Read-only diagnostic inspection of parked WAITING_FOR_USER / recovery-parked
    historical tasks without mutating or deleting SQLite rows.
    """
    store = task_store
    if store is None:
        from persistence.task_state_store import get_task_state_store  # noqa: PLC0415
        store = get_task_state_store()

    now_utc = time.time()
    active_items = list(store.get_active_tasks() or [])
    parked: List[Dict[str, Any]] = []
    live_waiting: List[Dict[str, Any]] = []

    for rec in active_items:
        if getattr(rec, "parent_task_id", None):
            continue
        status = str(getattr(rec, "status", "") or "").upper()
        if status not in ("WAITING_FOR_USER", "WAITING_FOR_APPROVAL", "OUTCOME_UNKNOWN"):
            continue
        updated_at = float(
            getattr(rec, "waiting_since", None)
            or getattr(rec, "updated_at_utc", None)
            or getattr(rec, "updated_at", None)
            or getattr(rec, "created_at_utc", None)
            or getattr(rec, "created_at", None)
            or now_utc
        )
        age_sec = max(0.0, now_utc - updated_at)
        waiting_reason = str(getattr(rec, "waiting_reason", "") or getattr(rec, "pending_question", "") or "")
        is_recovery_parked = (
            "recovery requires review" in waiting_reason.lower()
            or "interrupted" in waiting_reason.lower()
            or status == "OUTCOME_UNKNOWN"
        )
        is_stale = age_sec >= float(stale_after_seconds)
        entry = {
            "task_id": rec.task_id,
            "session_id": getattr(rec, "session_id", ""),
            "status": status,
            "goal": getattr(rec, "goal", ""),
            "waiting_reason": waiting_reason,
            "age_seconds": round(age_sec, 1),
            "is_recovery_parked": is_recovery_parked,
            "is_stale": is_stale,
        }
        if is_recovery_parked or is_stale:
            parked.append(entry)
        else:
            live_waiting.append(entry)

    return {
        "total_active_non_terminal": len([r for r in active_items if not getattr(r, "parent_task_id", None)]),
        "parked_historical_count": len(parked),
        "live_waiting_count": len(live_waiting),
        "parked_tasks": parked,
        "live_waiting_tasks": live_waiting,
        "read_only": True,
    }
