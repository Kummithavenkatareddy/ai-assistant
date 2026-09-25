"""
Tests for Sam V2 Coordinator runtime.
"""

import time
import pytest
from unittest.mock import MagicMock

from core.coordinator.coordinator import Coordinator
from core.coordinator.router import FastRouter, RoutingDecision
from core.coordinator.results import CoordinatorTurnResult
from core.planner.planner import Planner
from core.planner.schemas import PlannedTask, PlannerOutput
from core.session.manager import SessionManager
from core.session.context import SessionContext, TurnContext
from core.scheduler.scheduler import DeterministicScheduler
from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from tools.contracts.registry import ToolRegistry
from tools.contracts.tool import BaseTool
from tools.contracts.schemas import ToolSchema
from core.results.action_result import ActionResult
from core.system_events.event_types import SystemEventType
from models.resource_manager.interfaces import IModelResourceManager
from models.resource_manager.requests import ModelRequest, ModelRole
from models.resource_manager.results import ModelResult


class MockTool(BaseTool):
    def __init__(self, name: str, will_fail: bool = False):
        super().__init__(
            name=name,
            description=f"Mock {name}",
            input_schema=ToolSchema(name=name, description=f"Schema for {name}", parameters={}),
        )
        self.will_fail = will_fail
        self.call_count = 0

    def execute(self, **kwargs) -> ActionResult:
        self.call_count += 1
        time.sleep(0.01)
        if self.will_fail:
            return ActionResult.execution_failure(action=self.name, error=f"Intentional failure in {self.name}")
        return ActionResult.execution_success(action=self.name, output=f"Success from {self.name}")


@pytest.fixture
def coordinator_setup():
    tool_reg = ToolRegistry()
    spotify_tool = MockTool("spotify_play")
    whatsapp_tool = MockTool("whatsapp_send")
    failing_tool = MockTool("failing_op", will_fail=True)
    tool_reg.register(spotify_tool)
    tool_reg.register(whatsapp_tool)
    tool_reg.register(failing_tool)

    scheduler = DeterministicScheduler(max_workers=4)
    # Register tools directly in scheduler's calling layer registry as well
    scheduler.tool_calling_layer.registry.register(spotify_tool)
    scheduler.tool_calling_layer.registry.register(whatsapp_tool)
    scheduler.tool_calling_layer.registry.register(failing_tool)

    mock_model_mgr = MagicMock(spec=IModelResourceManager)
    session_mgr = SessionManager()
    planner = MagicMock(spec=Planner)

    events_received = []
    def event_sink(event):
        events_received.append(event)

    coord = Coordinator(
        scheduler=scheduler,
        model_manager=mock_model_mgr,
        planner=planner,
        session_manager=session_mgr,
        tool_registry=tool_reg,
        event_sink=event_sink,
    )

    return {
        "coord": coord,
        "scheduler": scheduler,
        "model_mgr": mock_model_mgr,
        "session_mgr": session_mgr,
        "planner": planner,
        "events": events_received,
        "spotify_tool": spotify_tool,
        "whatsapp_tool": whatsapp_tool,
        "failing_tool": failing_tool,
    }


def test_simple_request_routes_to_fast_path(coordinator_setup):
    coord = coordinator_setup["coord"]
    model_mgr = coordinator_setup["model_mgr"]

    model_mgr.execute_request.return_value = ModelResult.success_result(
        request_id="m_001",
        model_role="FAST_LOCAL",
        output="Hello! I am ready to help.",
        duration_ms=50.0,
        queue_wait_ms=1.0,
        inference_duration_ms=49.0,
        provider="MOCK",
        model_identifier="Qwen3-1.7B-int4-ov",
    )

    res = coord.handle_turn("Hello, how are you?")
    assert res.status == "CHAT"
    assert res.response_text == "Hello! I am ready to help."

    # Verify FAST_LOCAL was used
    assert model_mgr.execute_request.called
    req = model_mgr.execute_request.call_args[0][0]
    assert req.model_role == ModelRole.FAST_LOCAL
    # Planner was not invoked for simple chat
    assert not coordinator_setup["planner"].plan.called


def test_complex_multi_command_routes_to_planner(coordinator_setup):
    coord = coordinator_setup["coord"]
    planner = coordinator_setup["planner"]

    # Plan with two independent tasks
    planner.plan.return_value = PlannerOutput(
        plan_id="plan_multi",
        goal="open spotify and send whatsapp",
        tasks=[
            PlannedTask(task_id="t1", goal="Play music", tool_name="spotify_play"),
            PlannedTask(task_id="t2", goal="Send message", tool_name="whatsapp_send"),
        ]
    )

    res = coord.handle_turn("Open spotify and send a message on whatsapp")
    assert res.status == "SUCCESS"
    assert "spotify_play: completed successfully" in res.response_text
    assert "whatsapp_send: completed successfully" in res.response_text
    assert len(res.task_results) == 2
    assert res.task_results["t1"].is_success
    assert res.task_results["t2"].is_success

    # Verify both tools were executed via scheduler
    assert coordinator_setup["spotify_tool"].call_count == 1
    assert coordinator_setup["whatsapp_tool"].call_count == 1


def test_mixed_success_and_failure_preserved(coordinator_setup):
    coord = coordinator_setup["coord"]
    planner = coordinator_setup["planner"]

    planner.plan.return_value = PlannerOutput(
        plan_id="plan_mixed",
        goal="play spotify and do failing op",
        tasks=[
            PlannedTask(task_id="t1", goal="Play music", tool_name="spotify_play"),
            PlannedTask(task_id="t2", goal="Failing step", tool_name="failing_op"),
        ]
    )

    res = coord.handle_turn("Play spotify and do failing op")
    # Overall status reflects mixed execution failure
    assert res.status == "FAILED"
    assert res.task_results["t1"].is_success
    assert not res.task_results["t2"].is_success
    assert "spotify_play: completed successfully" in res.response_text
    assert "failing_op: failed" in res.response_text


def test_events_emitted_during_turn_lifecycle(coordinator_setup):
    coord = coordinator_setup["coord"]
    planner = coordinator_setup["planner"]
    events = coordinator_setup["events"]

    planner.plan.return_value = PlannerOutput(
        plan_id="plan_ev",
        tasks=[PlannedTask(task_id="t1", goal="Play music", tool_name="spotify_play")]
    )

    coord.handle_turn("Play music on spotify and relax")

    event_types = [e.event_type for e in events]
    assert SystemEventType.TURN_RECEIVED in event_types
    assert SystemEventType.ROUTING_STARTED in event_types
    assert SystemEventType.ROUTING_COMPLETED in event_types
    assert SystemEventType.PLAN_REQUESTED in event_types
    assert SystemEventType.PLAN_CREATED in event_types
    assert SystemEventType.GRAPH_SUBMITTED in event_types
    assert SystemEventType.GRAPH_COMPLETED in event_types
    assert SystemEventType.RESPONSE_READY in event_types


def test_coordinator_cannot_bypass_confirmation(coordinator_setup):
    coord = coordinator_setup["coord"]
    planner = coordinator_setup["planner"]

    # Plan with task requiring confirmation
    planner.plan.return_value = PlannerOutput(
        plan_id="plan_conf",
        tasks=[PlannedTask(task_id="t_danger", goal="Sensitive action", tool_name="whatsapp_send", confirmation_required=True)]
    )

    res = coord.handle_turn("Send urgent message to all and confirm")
    assert res.status == "CONFIRMATION_REQUIRED"
    assert "requires your confirmation" in res.response_text
    assert res.pending_confirmation is not None

    # Tool must NOT have executed yet
    assert coordinator_setup["whatsapp_tool"].call_count == 0

    # Next turn: user confirms
    res2 = coord.handle_turn("yes")
    assert res2.status == "SUCCESS"
    assert "Confirmed" in res2.response_text
