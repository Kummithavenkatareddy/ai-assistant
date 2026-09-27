"""
Canonical SystemEvent data structure for Sam V2 Event Bus.
"""

from __future__ import annotations
from dataclasses import dataclass, field
import uuid
import time
from typing import Dict, Any, Optional

from core.system_events.event_types import SystemEventType
from core.system_events.metadata import EventMetadata
from contracts.execution_identity import generate_correlation_id


@dataclass
class SystemEvent:
    """
    Observable event emitted through EventBus for UI, logging, and telemetry.
    Pure notification primitive — NOT an execution scheduler.
    """
    event_id: str = field(default_factory=lambda: f"evt_{uuid.uuid4().hex[:10]}")
    event_type: SystemEventType = SystemEventType.TASK_CREATED
    timestamp: float = field(default_factory=time.time)
    session_id: str = "default_session"
    turn_id: Optional[str] = None
    task_id: Optional[str] = None
    parent_task_id: Optional[str] = None
    correlation_id: str = field(default_factory=generate_correlation_id)
    source: str = "CORE"
    payload: Dict[str, Any] = field(default_factory=dict)
    _metadata: Optional[EventMetadata] = None

    def __post_init__(self):
        if not isinstance(self.event_type, SystemEventType):
            self.event_type = SystemEventType(str(self.event_type))

    @property
    def metadata(self) -> EventMetadata:
        if self._metadata is None:
            self._metadata = EventMetadata(
                correlation_id=self.correlation_id,
                source_component=self.source,
                timestamp=self.timestamp,
            )
        return self._metadata

    @classmethod
    def create(
        cls,
        event_type: SystemEventType,
        payload: Dict[str, Any],
        session_id: str = "default_session",
        turn_id: Optional[str] = None,
        task_id: Optional[str] = None,
        parent_task_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        source: str = "CORE",
    ) -> "SystemEvent":
        return cls(
            event_type=event_type,
            payload=payload,
            session_id=session_id,
            turn_id=turn_id,
            task_id=task_id,
            parent_task_id=parent_task_id,
            correlation_id=correlation_id or generate_correlation_id(),
            source=source,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type.value,
            "timestamp": self.timestamp,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "task_id": self.task_id,
            "parent_task_id": self.parent_task_id,
            "correlation_id": self.correlation_id,
            "source": self.source,
            "payload": dict(self.payload),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SystemEvent":
        return cls(
            event_id=data.get("event_id", f"evt_{uuid.uuid4().hex[:10]}"),
            event_type=SystemEventType(data["event_type"]),
            timestamp=data.get("timestamp", time.time()),
            session_id=data.get("session_id", "default_session"),
            turn_id=data.get("turn_id"),
            task_id=data.get("task_id"),
            parent_task_id=data.get("parent_task_id"),
            correlation_id=data.get("correlation_id", generate_correlation_id()),
            source=data.get("source", "CORE"),
            payload=data.get("payload", {}),
        )
