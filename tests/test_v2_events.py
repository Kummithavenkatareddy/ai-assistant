"""
Unit tests for Sam V2 System Event contracts and correlation tracing.
"""

import pytest
from core.system_events.event_types import SystemEventType
from core.system_events.metadata import EventMetadata
from core.system_events.event import SystemEvent


def test_system_event_construction():
    event = SystemEvent.create(
        event_type=SystemEventType.TASK_STARTED,
        payload={"task_id": "task_1", "tool": "browser.open"},
        session_id="session_123",
        turn_id="turn_456",
        task_id="task_1",
        source="Scheduler",
    )

    assert event.event_type == SystemEventType.TASK_STARTED
    assert event.event_id.startswith("evt_")
    assert event.session_id == "session_123"
    assert event.turn_id == "turn_456"
    assert event.task_id == "task_1"
    assert event.source == "Scheduler"
    assert event.payload["tool"] == "browser.open"
    assert event.metadata.correlation_id is not None


def test_system_event_serialization():
    event = SystemEvent.create(
        event_type=SystemEventType.RESOURCE_ACQUIRED,
        payload={"resource": "whatsapp.session", "mode": "EXCLUSIVE"},
        session_id="s1",
        turn_id="t1",
    )

    d = event.to_dict()
    assert d["event_type"] == "RESOURCE_ACQUIRED"
    assert d["session_id"] == "s1"
    assert d["turn_id"] == "t1"
    assert d["payload"]["resource"] == "whatsapp.session"

    reconstructed = SystemEvent.from_dict(d)
    assert reconstructed.event_id == event.event_id
    assert reconstructed.event_type == SystemEventType.RESOURCE_ACQUIRED
    assert reconstructed.session_id == event.session_id
    assert reconstructed.payload == event.payload


def test_all_expected_event_types_present():
    expected_types = [
        "USER_INPUT",
        "SESSION_CREATED",
        "SESSION_UPDATED",
        "TASK_CREATED",
        "TASK_READY",
        "TASK_STARTED",
        "TASK_WAITING",
        "TASK_COMPLETED",
        "TASK_FAILED",
        "TASK_CANCELLED",
        "TOOL_CALL",
        "TOOL_RESULT",
        "PERMISSION_REQUIRED",
        "CONFIRMATION_RECEIVED",
        "RESOURCE_WAIT",
        "RESOURCE_ACQUIRED",
        "RESOURCE_RELEASED",
        "MODEL_REQUEST",
        "MODEL_RESULT",
        "VERIFICATION",
        "TTS",
        "WAKE",
        "SYSTEM_ERROR",
    ]

    for type_name in expected_types:
        assert hasattr(SystemEventType, type_name), f"Missing SystemEventType: {type_name}"
