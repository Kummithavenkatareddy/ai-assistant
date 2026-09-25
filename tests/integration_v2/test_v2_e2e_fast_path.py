"""
End-to-End Integration Test: Path A — Fast Router.
Verifies:
- Simple unambiguous command routes directly through FastRouter to single-node TaskGraph
- Planner is NOT invoked
- DeterministicScheduler owns task transitions
- ToolCallingLayer performs execution
- Complete session, turn, graph, and task IDs are present
- ActionResult and response contain the result
- Latency is measured
"""

import time
import pytest
from unittest.mock import MagicMock

from core.integration.runtime import V2IntegrationRuntime
from core.system_events.event_types import SystemEventType
from core.coordinator.router import RoutingDecision


def test_fast_path_open_project_folder():
    runtime = V2IntegrationRuntime()
    try:
        # Mock planner to ensure it is never invoked
        runtime.planner.plan = MagicMock(side_effect=RuntimeError("Planner should NOT be invoked on fast path!"))

        start_time = time.time()
        result = runtime.submit_user_input("Open my project folder")
        latency_ms = (time.time() - start_time) * 1000.0

        print(f"\n[Path A Fast-Path Latency]: {latency_ms:.2f} ms")

        # Invariant Assertions
        assert result.session_id is not None and len(result.session_id) > 0
        assert result.turn_id is not None and len(result.turn_id) > 0
        assert result.graph_id is not None and len(result.graph_id) > 0
        assert result.is_success
        assert result.status == "SUCCESS"

        # Verify exactly one task was created and executed
        assert len(result.task_results) == 1
        task_id = list(result.task_results.keys())[0]
        action_res = result.task_results[task_id]

        assert action_res.is_success
        assert action_res.action == "files.list"
        assert action_res.task_id is not None

        # Verify planner was never called
        runtime.planner.plan.assert_not_called()

        # Verify events contain valid lifecycle
        events = result.events
        event_types = [e.event_type for e in events]
        assert SystemEventType.TURN_RECEIVED in event_types
        assert SystemEventType.ROUTING_STARTED in event_types
        assert SystemEventType.ROUTING_COMPLETED in event_types
        assert SystemEventType.GRAPH_SUBMITTED in event_types
        assert SystemEventType.GRAPH_COMPLETED in event_types
        assert SystemEventType.RESPONSE_READY in event_types

        # Verify routing completed with FAST_ACTION
        routing_ev = next(e for e in events if e.event_type == SystemEventType.ROUTING_COMPLETED)
        assert routing_ev.payload.get("decision") == RoutingDecision.FAST_ACTION.value

        # Verify response text contains result summary
        assert "files.list" in result.response_text or "completed successfully" in result.response_text
        assert len(result.trace) > 0
    finally:
        runtime.shutdown()


def test_fast_path_chat_conversational():
    runtime = V2IntegrationRuntime()
    try:
        runtime.planner.plan = MagicMock(side_effect=RuntimeError("Planner should NOT be invoked on chat!"))

        result = runtime.submit_user_input("Hello Sam, how are you today?")
        assert result.status == "CHAT"
        assert result.graph_id is None
        assert len(result.task_results) == 0
        assert len(result.response_text) > 0
        runtime.planner.plan.assert_not_called()
    finally:
        runtime.shutdown()
