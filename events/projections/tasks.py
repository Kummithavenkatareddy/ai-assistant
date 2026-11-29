"""Deterministic Read-Only Task Activity Projections from TaskStateStore."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from contracts.events import TaskActivityProjection


def project_task_summary(task: Any, plan: Optional[Dict[str, Any]] = None) -> TaskActivityProjection:
    """Derive a read-only TaskActivityProjection from a CanonicalTaskState record."""
    recovery = task.recovery_state if isinstance(getattr(task, "recovery_state", None), dict) else {}
    final = recovery.get("final_result", {})
    final = final if isinstance(final, dict) else {}

    verified = (
        task.status == "COMPLETED"
        and final.get("outcome") == "COMPLETED"
        and bool(final.get("completed_steps"))
        and not final.get("failed_steps")
    )

    tool = getattr(task, "active_tool", None) or ""
    phase: Optional[str] = None
    summary: Optional[str] = None
    agent = getattr(task, "active_agent", None)
    step_index: Optional[int] = None
    step_count: Optional[int] = None

    variables = getattr(task, "variables", None)
    steps = variables.get("operational_steps", {}) if isinstance(variables, dict) else {}
    steps = steps if isinstance(steps, dict) else {}

    if task.status == "RUNNING":
        if len(steps) == 1:
            step_id, activity = next(iter(steps.items()))
            if isinstance(activity, dict):
                tool = activity.get("tool", "")
                agent = "verifier" if activity.get("phase") == "verifying" else "executor"
                if activity.get("phase") == "verifying":
                    phase, summary = "verifying", "Checking the result of the current step"
            plan_steps = (plan or {}).get("plan_data", {}).get("tasks", [])
            ids = [str(s.get("step_id") or s.get("task_id")) for s in plan_steps if isinstance(s, dict)]
            if step_id in ids:
                step_index, step_count = ids.index(step_id) + 1, len(ids)

        if phase != "verifying" and tool in {
            "web_search", "search_web", "search", "retrieve", "search_documents",
            "browser.search", "spotify.search", "files.read", "files.list",
        }:
            phase, summary = "searching", "Searching for information"
        elif phase != "verifying" and tool in {"connect", "connect_service"}:
            phase, summary = "connecting", "Connecting to a service"
        elif phase != "verifying" and tool in {"open_calculator", "launch_calculator"}:
            summary = "Opening Calculator"
        elif phase != "verifying" and tool == "desktop.open_app":
            summary = "Opening an application"
        elif len(steps) > 1 or agent == "orchestrator":
            phase, summary = "coordinating", "Coordinating task steps"
            agent = "orchestrator"

    if verified:
        verification_state = "verified"
    elif task.status == "VERIFYING" or phase == "verifying":
        verification_state = "verifying"
    else:
        verification_state = "unknown"

    created_at = getattr(task, "created_at", None)
    completed_at = getattr(task, "completed_at", None)
    duration = round((completed_at or time.time()) - created_at, 2) if created_at else None

    return TaskActivityProjection(
        task_id=task.task_id,
        session_id=getattr(task, "session_id", "default_session") or "default_session",
        goal=getattr(task, "goal", "") or "",
        status=task.status,
        active_agent=agent,
        active_tool=getattr(task, "active_tool", None),
        created_at=created_at,
        updated_at=getattr(task, "updated_at", None),
        completed_at=completed_at,
        duration_seconds=duration,
        task_version=getattr(task, "task_version", 1) or 1,
        context_version=getattr(task, "context_version", 1) or 1,
        parent_task_id=getattr(task, "parent_task_id", None),
        correlation_id=task.task_id,
        activity_phase=phase,
        activity_summary=summary,
        step_index=step_index,
        step_count=step_count,
        verification_state=verification_state,
    )


def project_tasks_snapshot(
    task_store: Any,
    *,
    status: Optional[str] = None,
    session_id: Optional[str] = None,
    limit: int = 200,
) -> List[Dict[str, Any]]:
    """Build deterministic task snapshot dictionaries straight from durable SQLite TaskStateStore."""
    if task_store is None:
        return []
    tasks = task_store.list_canonical_tasks(status=status, session_id=session_id, limit=limit)
    out: List[Dict[str, Any]] = []
    for t in tasks:
        plan = task_store.get_latest_task_plan(t.task_id) if t.status == "RUNNING" else None
        out.append(project_task_summary(t, plan).to_dict())
    return out


__all__ = ["project_task_summary", "project_tasks_snapshot"]
