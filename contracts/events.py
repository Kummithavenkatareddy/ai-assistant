"""Neutral Typed Event Contracts and State Projection Models for SAM."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class EventCategory(str, Enum):
    """Semantic ownership classification for SAM events and projections."""

    OPERATIONAL = "OPERATIONAL"
    TASK_LIFECYCLE = "TASK_LIFECYCLE"
    SECURITY_AUDIT = "SECURITY_AUDIT"
    TELEMETRY = "TELEMETRY"
    PROJECTION = "PROJECTION"
    TRANSPORT = "TRANSPORT"


@dataclass(frozen=True)
class EventEnvelope:
    """Neutral typed envelope for operational domain notifications.

    Pure observation/notification structure — carries correlation fields without
    authorizing execution or mutating durable task state.
    """

    event_type: str
    category: EventCategory = EventCategory.OPERATIONAL
    event_id: str = field(default_factory=lambda: f"evt_{uuid.uuid4().hex[:12]}")
    schema_version: str = "1.0"
    source_component: str = "CORE"
    timestamp_utc: float = field(default_factory=time.time)
    monotonic_ns: int = field(default_factory=time.monotonic_ns)
    session_id: Optional[str] = None
    turn_id: Optional[str] = None
    task_id: Optional[str] = None
    parent_task_id: Optional[str] = None
    plan_id: Optional[str] = None
    plan_version: Optional[str] = None
    step_id: Optional[str] = None
    attempt_id: Optional[str] = None
    correlation_id: Optional[str] = None
    causation_id: Optional[str] = None
    sequence_number: Optional[int] = None
    task_version: Optional[int] = None
    payload: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "category": self.category.value,
            "schema_version": self.schema_version,
            "source_component": self.source_component,
            "timestamp_utc": self.timestamp_utc,
            "monotonic_ns": self.monotonic_ns,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "task_id": self.task_id,
            "parent_task_id": self.parent_task_id,
            "plan_id": self.plan_id,
            "plan_version": self.plan_version,
            "step_id": self.step_id,
            "attempt_id": self.attempt_id,
            "correlation_id": self.correlation_id,
            "causation_id": self.causation_id,
            "sequence_number": self.sequence_number,
            "task_version": self.task_version,
            "payload": dict(self.payload),
        }


def extract_event_payload(data: Any) -> Dict[str, Any]:
    """Unwrap emit_event() envelope payloads cleanly while supporting flat bus dicts.

    emit_event() wraps business fields under ``data["data"]`` alongside top-level
    envelope metadata (``event``, ``state``, ``timestamp``, ``request_id``).
    Consumers expecting inner fields like ``task_id``, ``correlation_id``,
    ``outcome``, ``turn_id``, or ``status`` MUST read the unwrapped inner dict
    first and only fall back to non-envelope top-level fields when missing.
    """
    if not isinstance(data, dict):
        return {}
    inner = data.get("data")
    if isinstance(inner, dict):
        merged = dict(inner)
        for key in ("request_id", "correlation_id", "session_id", "turn_id", "task_id", "timestamp"):
            if key not in merged or merged.get(key) in (None, ""):
                val = data.get(key)
                if val not in (None, ""):
                    merged[key] = val
        return merged
    return dict(data)


@dataclass(frozen=True)
class TaskActivityProjection:
    """Read-only projection summarizing durable task state for UI and polling."""

    task_id: str
    session_id: str
    goal: str
    status: str
    active_agent: Optional[str] = None
    active_tool: Optional[str] = None
    created_at: Optional[float] = None
    updated_at: Optional[float] = None
    completed_at: Optional[float] = None
    duration_seconds: Optional[float] = None
    task_version: int = 1
    context_version: int = 1
    parent_task_id: Optional[str] = None
    correlation_id: Optional[str] = None
    activity_phase: Optional[str] = None
    activity_summary: Optional[str] = None
    step_index: Optional[int] = None
    step_count: Optional[int] = None
    verification_state: str = "unknown"
    active_plan_id: Optional[str] = None
    active_plan_version: int = 0
    modification_pending: bool = False
    modification_status: Optional[str] = None
    is_parked_historical: bool = False
    browser_progress: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "session_id": self.session_id,
            "goal": self.goal,
            "status": self.status,
            "active_agent": self.active_agent,
            "active_tool": self.active_tool,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "completed_at": self.completed_at,
            "duration_seconds": self.duration_seconds,
            "task_version": self.task_version,
            "context_version": self.context_version,
            "parent_task_id": self.parent_task_id,
            "correlation_id": self.correlation_id,
            "activity_phase": self.activity_phase,
            "activity_summary": self.activity_summary,
            "step_index": self.step_index,
            "step_count": self.step_count,
            "verification_state": self.verification_state,
            "active_plan_id": self.active_plan_id,
            "active_plan_version": self.active_plan_version,
            "modification_pending": self.modification_pending,
            "modification_status": self.modification_status,
            "is_parked_historical": self.is_parked_historical,
            "browser_progress": self.browser_progress,
        }


@dataclass(frozen=True)
class RuntimeReadinessProjection:
    """Read-only snapshot of independent runtime subsystems and readiness gates."""

    execution_ready: bool
    runtime_started: bool
    runtime_shutdown: bool
    scheduler_ready: bool
    event_bus_ready: bool
    system_state: str
    voice_input_state: str
    speech_playback_state: str
    conversation_state: str
    active_tasks_count: int
    pending_approvals_count: int
    vad_active: bool
    audio_frames_received: int
    degraded_reasons: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "execution_ready": self.execution_ready,
            "runtime_started": self.runtime_started,
            "runtime_shutdown": self.runtime_shutdown,
            "scheduler_ready": self.scheduler_ready,
            "event_bus_ready": self.event_bus_ready,
            "system_state": self.system_state,
            "voice_input_state": self.voice_input_state,
            "speech_playback_state": self.speech_playback_state,
            "conversation_state": self.conversation_state,
            "active_tasks_count": self.active_tasks_count,
            "pending_approvals_count": self.pending_approvals_count,
            "vad_active": self.vad_active,
            "audio_frames_received": self.audio_frames_received,
            "degraded_reasons": list(self.degraded_reasons),
        }


__all__ = [
    "EventCategory",
    "EventEnvelope",
    "RuntimeReadinessProjection",
    "TaskActivityProjection",
]
