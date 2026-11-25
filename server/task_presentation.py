"""Public operational projection. Never send arguments, reasoning, or raw evidence."""
import time
from server.schemas import TaskSummaryItem


def task_summary(task, plan=None):
    recovery = task.recovery_state if isinstance(task.recovery_state, dict) else {}
    final = recovery.get("final_result", {})
    final = final if isinstance(final, dict) else {}
    # Only the Orchestrator's verified aggregate establishes whole-task success.
    verified = (task.status == "COMPLETED" and final.get("outcome") == "COMPLETED"
                and bool(final.get("completed_steps")) and not final.get("failed_steps"))
    tool = task.active_tool or ""
    phase = None
    summary = None
    agent = task.active_agent
    step_index = None
    step_count = None
    steps = task.variables.get("operational_steps", {}) if isinstance(task.variables, dict) else {}
    steps = steps if isinstance(steps, dict) else {}
    # Exact operation identifiers only; never infer activity from user text.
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
        if phase != "verifying" and tool in {"web_search", "search_web", "search", "retrieve", "search_documents", "browser.search", "spotify.search", "files.read", "files.list"}:
            phase, summary = "searching", "Searching for information"
        elif phase != "verifying" and tool in {"connect", "connect_service"}:
            phase, summary = "connecting", "Connecting to a service"
        elif phase != "verifying" and tool in {"open_calculator", "launch_calculator"}:
            summary = "Opening Calculator"
        elif phase != "verifying" and tool == "desktop.open_app":
            summary = "Opening an application"
        elif len(steps) > 1 or task.active_agent == "orchestrator":
            phase, summary = "coordinating", "Coordinating task steps"
            agent = "orchestrator"
    return TaskSummaryItem(
        task_id=task.task_id, session_id=task.session_id, goal=task.goal,
        status=task.status, active_agent=agent,
        active_tool=task.active_tool, created_at=task.created_at,
        updated_at=task.updated_at, completed_at=task.completed_at,
        duration_seconds=round((task.completed_at or time.time()) - task.created_at, 2) if task.created_at else None,
        task_version=task.task_version, context_version=task.context_version,
        parent_task_id=task.parent_task_id, correlation_id=task.task_id,
        activity_phase=phase, activity_summary=summary,
        step_index=step_index, step_count=step_count,
        verification_state="verified" if verified else (
            "verifying" if task.status == "VERIFYING" or phase == "verifying" else "unknown"),
    )
