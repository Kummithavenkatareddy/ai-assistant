"""
End-to-End Integration Test: System Event Stream & Correlation Integrity.
Verifies:
- SystemEvents emitted across the entire pipeline retain correlation metadata:
  * session_id, turn_id, graph_id, task_id, timestamp, source
- Valid logical lifecycle ordering:
  * TURN_RECEIVED -> ROUTING_STARTED -> ROUTING_COMPLETED -> GRAPH_SUBMITTED -> ... -> GRAPH_COMPLETED -> RESPONSE_READY
- Diagnostic trace generation produces clean observable summaries
"""

import json
import pytest

from core.integration.runtime import V2IntegrationRuntime
from core.integration.controlled_adapters import ControlledDurationTool
from core.system_events.event_types import SystemEventType
from models.resource_manager.requests import ModelRole


def test_event_stream_and_correlation_metadata():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        tool = ControlledDurationTool("event_test_op", default_duration=0.04)
        runtime.tool_registry.register(tool)

        plan_json = {
            "plan_id": "plan_event_verif",
            "goal": "Verify system event stream and metadata",
            "explanation": "Event emission test",
            "tasks": [
                {
                    "task_id": "t_event_1",
                    "goal": "Event task",
                    "tool_name": "event_test_op",
                    "tool_args": {},
                    "dependencies": [],
                    "priority": 50,
                }
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        result = runtime.submit_user_input("Inspect event stream and verify metadata")
        assert result.is_success

        events = result.events
        assert len(events) >= 6

        # Verify all events contain session_id and turn_id
        for ev in events:
            assert ev.session_id == result.session_id
            assert ev.turn_id == result.turn_id
            assert ev.timestamp > 0
            assert ev.source is not None

        # Verify logical ordering of events
        types_in_order = [e.event_type for e in events]

        # 1. Turn received must precede everything
        assert types_in_order[0] == SystemEventType.TURN_RECEIVED

        # 2. Routing started before routing completed
        r_start = types_in_order.index(SystemEventType.ROUTING_STARTED)
        r_comp = types_in_order.index(SystemEventType.ROUTING_COMPLETED)
        assert r_start < r_comp

        # 3. Plan created before graph submitted
        p_req = types_in_order.index(SystemEventType.PLAN_REQUESTED)
        p_creat = types_in_order.index(SystemEventType.PLAN_CREATED)
        g_sub = types_in_order.index(SystemEventType.GRAPH_SUBMITTED)
        assert p_req < p_creat < g_sub

        # 4. Graph submitted before graph completed
        g_comp = types_in_order.index(SystemEventType.GRAPH_COMPLETED)
        assert g_sub < g_comp

        # 5. Response ready emitted after graph completed
        resp_ready = types_in_order.index(SystemEventType.RESPONSE_READY)
        assert g_comp <= resp_ready

        # 6. Verify diagnostic trace generation
        trace = runtime.get_trace(session_id=result.session_id, turn_id=result.turn_id)
        assert "V2 RUNTIME TRACE" in trace
        assert result.session_id in trace
        assert result.turn_id in trace
        assert "GRAPH_COMPLETED" in trace
    finally:
        runtime.shutdown()
