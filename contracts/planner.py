"""
Declarative Planner Schema Contracts for Sam V2.
contracts/planner.py

Runtime-neutral declarative plan structures shared between PlannerAgent,
PlanProposalContract, and deterministic PlanValidator without reverse
dependencies into core/.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class PlannedTask:
    """Declarative task specification produced by the Planner."""
    task_id: str
    goal: str
    tool_name: str = ""
    tool_args: Dict[str, Any] = field(default_factory=dict)
    parent_task_id: Optional[str] = None
    dependencies: List[str] = field(default_factory=list)
    priority: int = 50  # Maps to TaskPriority (e.g. 50 = USER_COMMAND)
    assigned_agent: str = "ExecutionAgent"
    resources: List[str] = field(default_factory=list)
    permission_level: str = "SAFE"
    confirmation_required: bool = False
    timeout: float = 30.0
    retry_policy: Dict[str, Any] = field(default_factory=lambda: {"max_retries": 1, "backoff_s": 1.0})
    idempotency_key: Optional[str] = None
    context: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "tool_name": self.tool_name,
            "tool_args": self.tool_args,
            "parent_task_id": self.parent_task_id,
            "dependencies": self.dependencies,
            "priority": self.priority,
            "assigned_agent": self.assigned_agent,
            "resources": self.resources,
            "permission_level": self.permission_level,
            "confirmation_required": self.confirmation_required,
            "timeout": self.timeout,
            "retry_policy": self.retry_policy,
            "idempotency_key": self.idempotency_key,
            "context": self.context,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> PlannedTask:
        return cls(
            task_id=str(data.get("task_id", "")),
            goal=str(data.get("goal", "")),
            tool_name=str(data.get("tool_name", "")),
            tool_args=dict(data.get("tool_args", {})),
            parent_task_id=data.get("parent_task_id"),
            dependencies=list(data.get("dependencies", [])),
            priority=int(data.get("priority", 50)),
            assigned_agent=str(data.get("assigned_agent", "ExecutionAgent")),
            resources=list(data.get("resources", [])),
            permission_level=str(data.get("permission_level", "SAFE")),
            confirmation_required=bool(data.get("confirmation_required", False)),
            timeout=float(data.get("timeout", 30.0)),
            retry_policy=dict(data.get("retry_policy", {"max_retries": 1, "backoff_s": 1.0})),
            idempotency_key=data.get("idempotency_key"),
            context=dict(data.get("context", {})),
        )


@dataclass
class PlannerOutput:
    """Strict structured output contract for Planner proposals."""
    plan_id: str = field(default_factory=lambda: f"plan_{uuid.uuid4().hex[:12]}")
    session_id: str = "default_session"
    turn_id: str = "default_turn"
    goal: str = ""
    tasks: List[PlannedTask] = field(default_factory=list)
    explanation: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "goal": self.goal,
            "tasks": [t.to_dict() for t in self.tasks],
            "explanation": self.explanation,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> PlannerOutput:
        tasks_data = data.get("tasks", [])
        tasks = [PlannedTask.from_dict(t) if isinstance(t, dict) else t for t in tasks_data]
        return cls(
            plan_id=str(data.get("plan_id", f"plan_{uuid.uuid4().hex[:12]}")),
            session_id=str(data.get("session_id", "default_session")),
            turn_id=str(data.get("turn_id", "default_turn")),
            goal=str(data.get("goal", "")),
            tasks=tasks,
            explanation=str(data.get("explanation", "")),
            metadata=dict(data.get("metadata", {})),
        )


__all__ = ["PlannedTask", "PlannerOutput"]
