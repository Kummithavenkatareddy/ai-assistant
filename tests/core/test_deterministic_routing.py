"""
Phase A — Canonical Lifecycle Event Constants & Latency Instrumentation Tests.
"""

from core.system_events.event import SystemEvent
from core.system_events.event_types import SystemEventType
from orchestration.decision_models import ExecutionRoute


def test_canonical_lifecycle_events_exist():
    assert SystemEventType.TASK_CREATED.value == "TASK_CREATED"
    assert SystemEventType.TASK_READY.value == "TASK_READY"
    assert SystemEventType.TOOL_CALL.value == "TOOL_CALL"
    assert SystemEventType.TOOL_RESULT.value == "TOOL_RESULT"
    assert SystemEventType.VERIFICATION.value == "VERIFICATION"
    assert SystemEventType.RESOURCE_WAIT.value == "RESOURCE_WAIT"
    assert SystemEventType.RESOURCE_ACQUIRED.value == "RESOURCE_ACQUIRED"
    assert SystemEventType.RESOURCE_RELEASED.value == "RESOURCE_RELEASED"


def test_canonical_execution_route_constants():
    assert ExecutionRoute.DETERMINISTIC_COMMAND.value == "DETERMINISTIC_COMMAND"
    assert ExecutionRoute.COMPLEX_TASK.value == "COMPLEX_TASK"
    assert ExecutionRoute.CONVERSATION.value == "CONVERSATION"
    assert ExecutionRoute.TASK_CONTROL.value == "TASK_CONTROL"


def test_canonical_system_event_payload_fields():
    ev = SystemEvent(
        event_type=SystemEventType.TOOL_CALL,
        task_id="task_123",
        session_id="sess_abc",
        payload={"action": "spotify_play", "attempt": 1},
    )
    assert ev.event_type == SystemEventType.TOOL_CALL
    assert ev.task_id == "task_123"
    assert ev.session_id == "sess_abc"
    assert ev.payload["action"] == "spotify_play"
    assert ev.payload["attempt"] == 1
    assert ev.timestamp is not None


# ─── Latency stage markers ────────────────────────────────────────────────────

def test_latency_mark_creates_entry():
    from core.latency_instrumentation import mark, _marks, _lock
    req_id = "test_latency_req_01"
    mark(req_id, "ROUTER")
    with _lock:
        stages = _marks.get(req_id, {})
    assert "ROUTER" in stages


def test_latency_mark_no_request_id():
    """mark() with None request_id must be a no-op."""
    from core.latency_instrumentation import mark
    mark(None, "ROUTER")  # Should not raise


def test_latency_mark_metrics_computed():
    from core.latency_instrumentation import mark, _marks, _lock
    import time
    req_id = "test_latency_req_02"
    t0 = time.perf_counter()
    mark(req_id, "ROUTER", t0)
    mark(req_id, "ACTION_STARTED", t0 + 0.1)
    mark(req_id, "ACTION_COMPLETED", t0 + 0.5)
    with _lock:
        stages = _marks.get(req_id, {})
    assert "ROUTER" in stages
    assert "ACTION_STARTED" in stages
    assert "ACTION_COMPLETED" in stages
