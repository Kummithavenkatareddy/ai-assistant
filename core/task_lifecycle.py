"""
Task Lifecycle and Agent Pool Event Contracts for Sam.

Defines the authoritative set of lifecycle events emitted by the execution pipeline
and the Agent Pool / Worker instances.
Every task/action/agent event includes: request_id, session_id, goal_id, task_id,
agent_id, owner, action, state, timestamp, duration, resource, attempt.

Phase B Configuration:
  MAX_ACTIVE_AGENTS = 3 (pool capacity)
  MAX_CONCURRENT_LLM_REQUESTS = 2 (bounded LLM reasoning)
  MAX_DESKTOP_FOCUS = 1 (exclusive DESKTOP_INPUT lock)
"""

from __future__ import annotations

from enum import Enum
from typing import Optional, Dict, Any
import time


# Phase B AgentPool Capacity and Concurrency Configuration
MAX_ACTIVE_AGENTS: int = 3
MAX_CONCURRENT_LLM_REQUESTS: int = 2
MAX_DESKTOP_FOCUS: int = 1


class AgentState(str, Enum):
    """Authoritative lifecycle states for an Agent Worker instance in the pool."""
    IDLE = "IDLE"
    ASSIGNED = "ASSIGNED"
    REASONING = "REASONING"
    WAITING_FOR_RESOURCE = "WAITING_FOR_RESOURCE"
    WAITING_FOR_LLM_RESOURCE = "WAITING_FOR_LLM_RESOURCE"
    READY_TO_EXECUTE = "READY_TO_EXECUTE"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    RECOVERING = "RECOVERING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


# Alias for backward/alternative naming
AgentStatus = AgentState


class AgentLifecycleEvent(str, Enum):
    """Authoritative lifecycle event names emitted by worker agents and AgentPool."""
    AGENT_CREATED = "AGENT_CREATED"
    AGENT_ASSIGNED = "AGENT_ASSIGNED"
    AGENT_STATE_CHANGED = "AGENT_STATE_CHANGED"
    AGENT_REASONING_STARTED = "AGENT_REASONING_STARTED"
    AGENT_REASONING_COMPLETED = "AGENT_REASONING_COMPLETED"
    AGENT_WAITING_FOR_RESOURCE = "AGENT_WAITING_FOR_RESOURCE"
    AGENT_EXECUTION_STARTED = "AGENT_EXECUTION_STARTED"
    AGENT_ACTION_STARTED = "AGENT_ACTION_STARTED"
    AGENT_ACTION_COMPLETED = "AGENT_ACTION_COMPLETED"
    AGENT_VERIFICATION_STARTED = "AGENT_VERIFICATION_STARTED"
    AGENT_VERIFICATION_COMPLETED = "AGENT_VERIFICATION_COMPLETED"
    AGENT_COMPLETED = "AGENT_COMPLETED"
    AGENT_FAILED = "AGENT_FAILED"
    AGENT_CANCELLED = "AGENT_CANCELLED"
    AGENT_RELEASED = "AGENT_RELEASED"


class TaskLifecycleEvent(str, Enum):
    """Authoritative lifecycle event names emitted by the execution pipeline."""
    TASK_CREATED = "TASK_CREATED"
    TASK_ASSIGNED = "TASK_ASSIGNED"
    TASK_READY = "TASK_READY"
    TASK_EXECUTION_STARTED = "TASK_EXECUTION_STARTED"
    ACTION_STARTED = "ACTION_STARTED"
    ACTION_COMPLETED = "ACTION_COMPLETED"
    VERIFICATION_STARTED = "VERIFICATION_STARTED"
    VERIFICATION_COMPLETED = "VERIFICATION_COMPLETED"
    TASK_COMPLETED = "TASK_COMPLETED"
    ACTION_FAILED = "ACTION_FAILED"
    TASK_FAILED = "TASK_FAILED"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"
    RESOURCE_REQUESTED = "RESOURCE_REQUESTED"
    RESOURCE_GRANTED = "RESOURCE_GRANTED"
    RESOURCE_WAITING = "RESOURCE_WAITING"
    RESOURCE_RELEASED = "RESOURCE_RELEASED"
    TASK_GRAPH_CREATED = "TASK_GRAPH_CREATED"


class OrchestrationPolicy(str, Enum):
    """Authoritative routing policy categories for Orchestrator decisions."""
    FAST_DETERMINISTIC = "FAST_DETERMINISTIC"
    PLANNED = "PLANNED"
    AMBIGUOUS = "AMBIGUOUS"
    RECOVERY = "RECOVERY"


def make_lifecycle_payload(
    event: TaskLifecycleEvent,
    *,
    request_id: Optional[str] = None,
    session_id: Optional[str] = None,
    goal_id: Optional[str] = None,
    task_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    owner: Optional[str] = None,
    action: Optional[str] = None,
    state: Optional[str] = None,
    resource: Optional[str] = None,
    attempt: int = 1,
    duration_ms: Optional[float] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Builds a standardised lifecycle event payload with all required tracing fields."""
    payload: Dict[str, Any] = {
        "event": event.value if hasattr(event, "value") else str(event),
        "timestamp": time.time(),
        "request_id": request_id or "",
        "session_id": session_id or "default_session",
        "goal_id": goal_id or "",
        "task_id": task_id or "",
        "agent_id": agent_id or "",
        "owner": owner or agent_id or "",
        "action": action or "",
        "state": state or "",
        "resource": resource or "",
        "attempt": attempt,
    }
    if duration_ms is not None:
        payload["duration_ms"] = round(duration_ms, 2)
    if extra:
        payload.update(extra)
    return payload


def make_agent_lifecycle_payload(
    event: AgentLifecycleEvent,
    *,
    agent_id: str,
    request_id: Optional[str] = None,
    session_id: Optional[str] = None,
    goal_id: Optional[str] = None,
    task_id: Optional[str] = None,
    state: Optional[str] = None,
    action: Optional[str] = None,
    resource: Optional[str] = None,
    llm: Optional[str] = None,
    attempt: int = 1,
    duration_ms: Optional[float] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Builds a standardised Agent lifecycle event payload with all correlation fields."""
    payload: Dict[str, Any] = {
        "event": event.value if hasattr(event, "value") else str(event),
        "timestamp": time.time(),
        "agent_id": agent_id,
        "owner": agent_id,
        "request_id": request_id or "",
        "session_id": session_id or "default_session",
        "goal_id": goal_id or "",
        "task_id": task_id or "",
        "state": state or "",
        "action": action or "",
        "resource": resource or "",
        "llm": llm or "NONE",
        "attempt": attempt,
    }
    if duration_ms is not None:
        payload["duration_ms"] = round(duration_ms, 2)
    if extra:
        payload.update(extra)
    return payload

