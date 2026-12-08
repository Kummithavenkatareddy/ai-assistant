"""Deterministic Agent Activity & Scheduler Worker Panel Projection.

Derives both ``actual_agent_pool`` (compatible UI schema) and ``scheduler_workers``
exclusively from authoritative ``DeterministicScheduler.get_worker_statuses()``
and ``TaskStateStore``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def project_agents_panel_state(
    scheduler: Any,
    task_store: Any,
    *,
    default_max_workers: int = 4,
) -> Dict[str, Any]:
    """Build read-only agent role and worker panel projection from authoritative runtime sources."""
    active_sched_tasks = (
        scheduler.get_active_tasks()
        if scheduler is not None and hasattr(scheduler, "get_active_tasks")
        else []
    )
    sched_workers = (
        scheduler.get_worker_statuses()
        if scheduler is not None and hasattr(scheduler, "get_worker_statuses")
        else []
    )
    max_workers = getattr(scheduler, "max_workers", default_max_workers) if scheduler is not None else default_max_workers

    active_canonical = (
        task_store.get_nonterminal_canonical_tasks()
        if task_store is not None and hasattr(task_store, "get_nonterminal_canonical_tasks")
        else []
    )

    queued_payload: List[Dict[str, Any]] = [
        {
            "task_id": ct.task_id,
            "command": ct.goal,
            "status": ct.status,
            "priority": ct.priority or "NORMAL",
            "required_resources": list(ct.required_resources or []),
        }
        for ct in active_canonical
    ]
    seen_ids = {item["task_id"] for item in queued_payload}
    for st in active_sched_tasks:
        if st.task_id not in seen_ids:
            queued_payload.append(
                {
                    "task_id": st.task_id,
                    "command": getattr(st, "goal", "") or getattr(st, "tool_name", ""),
                    "status": st.status.value if hasattr(st.status, "value") else str(st.status),
                    "priority": st.priority.value if hasattr(st.priority, "value") else str(st.priority),
                    "required_resources": list(st.required_resources or []),
                }
            )

    sched_worker_payload: List[Dict[str, Any]] = []
    actual_pool_payload: List[Dict[str, Any]] = []

    for sw in sched_workers:
        is_busy = bool(getattr(sw, "is_busy", False))
        task_id = getattr(sw, "current_task_id", None)
        tool_name = getattr(sw, "current_tool_name", None)
        started_at = getattr(sw, "started_at", None)
        worker_id = getattr(sw, "worker_id", "Worker-?")

        sched_worker_payload.append(
            {
                "worker_id": worker_id,
                "is_busy": is_busy,
                "current_task_id": task_id,
                "current_tool_name": tool_name,
                "started_at": started_at,
            }
        )
        # Preserve frontend AgentsView schema derived strictly from DeterministicScheduler workers
        actual_pool_payload.append(
            {
                "agent_id": worker_id,
                "task_id": task_id,
                "state": "RUNNING" if is_busy else "IDLE",
                "current_operation": tool_name,
                "resources": [],
                "llm_usage": False,
                "started_at": started_at,
                "queue_position": 0 if is_busy else None,
            }
        )

    # When scheduler has not initialized worker slots yet, present deterministic IDLE slots
    if not actual_pool_payload and max_workers > 0:
        for idx in range(int(max_workers)):
            wid = f"Worker-{idx + 1}"
            actual_pool_payload.append(
                {
                    "agent_id": wid,
                    "task_id": None,
                    "state": "IDLE",
                    "current_operation": None,
                    "resources": [],
                    "llm_usage": False,
                    "started_at": None,
                    "queue_position": None,
                }
            )

    return {
        "system_roles": [
            {"role": "Coordinator", "status": "ACTIVE", "description": "Global routing, intent classification & session arbitration"},
            {"role": "Planner", "status": "ACTIVE", "description": "DAG task graph planning & schema validation"},
            {"role": "Executor", "status": "ACTIVE", "description": "Typed execution agent & AgentHarness runner"},
            {"role": "Verifier", "status": "ACTIVE", "description": "Execution-level postcondition verification"},
        ],
        "actual_agent_pool": actual_pool_payload,
        "scheduler_workers": sched_worker_payload,
        "max_active_agents": max_workers,
        "active_tasks_count": len(queued_payload),
        "queued_tasks": queued_payload,
    }


__all__ = ["project_agents_panel_state"]
