"""
Tests for Sam V2 Planner and PlanValidator.
"""

import pytest
from unittest.mock import MagicMock

from core.planner.schemas import PlannedTask, PlannerOutput
from core.planner.validator import PlanValidator, PlanValidationError
from core.planner.planner import Planner
from core.session.context import SessionContext, TurnContext
from tools.contracts.registry import ToolRegistry
from tools.contracts.tool import BaseTool
from core.results.action_result import ActionResult
from tools.contracts.schemas import ToolSchema
from models.resource_manager.interfaces import IModelResourceManager
from models.resource_manager.requests import ModelRequest, ModelRole
from models.resource_manager.results import ModelResult


class DummyTool(BaseTool):
    def __init__(self, name: str):
        super().__init__(
            name=name,
            description=f"Dummy {name}",
            input_schema=ToolSchema(name=name, description=f"Schema for {name}", parameters={}),
        )
    def execute(self, **kwargs) -> ActionResult:
        return ActionResult.execution_success(action=self.name, output="done")


@pytest.fixture
def dummy_registry():
    reg = ToolRegistry()
    reg.register(DummyTool("spotify_play"))
    reg.register(DummyTool("whatsapp_send"))
    reg.register(DummyTool("browser_open"))
    return reg


def test_valid_planner_output_creates_task_graph(dummy_registry):
    validator = PlanValidator(tool_registry=dummy_registry)

    plan = PlannerOutput(
        plan_id="plan_001",
        goal="play music and send message",
        tasks=[
            PlannedTask(task_id="t1", goal="Play music", tool_name="spotify_play", tool_args={"query": "jazz"}),
            PlannedTask(task_id="t2", goal="Send message", tool_name="whatsapp_send", tool_args={"msg": "hi"}),
        ]
    )

    graph = validator.validate(plan)
    assert len(graph) == 2
    assert graph.contains_task("t1")
    assert graph.contains_task("t2")
    # Independent tasks have no dependencies
    assert len(graph.get_dependencies("t1")) == 0
    assert len(graph.get_dependencies("t2")) == 0


def test_dependent_tasks_create_dag(dummy_registry):
    validator = PlanValidator(tool_registry=dummy_registry)

    plan = PlannerOutput(
        plan_id="plan_002",
        goal="open browser then send message",
        tasks=[
            PlannedTask(task_id="t1", goal="Open browser", tool_name="browser_open"),
            PlannedTask(task_id="t2", goal="Send message", tool_name="whatsapp_send", dependencies=["t1"]),
        ]
    )

    graph = validator.validate(plan)
    assert len(graph) == 2
    deps = graph.get_dependencies("t2")
    assert len(deps) == 1
    assert deps[0].task_id == "t1"


def test_unknown_tool_rejected(dummy_registry):
    validator = PlanValidator(tool_registry=dummy_registry)

    plan = PlannerOutput(
        plan_id="plan_bad_tool",
        goal="invent a tool",
        tasks=[
            PlannedTask(task_id="t1", goal="Unknown", tool_name="non_existent_tool_123")
        ]
    )

    with pytest.raises(PlanValidationError) as exc:
        validator.validate(plan)
    assert "references unknown tool" in str(exc.value)


def test_invalid_dependency_rejected(dummy_registry):
    validator = PlanValidator(tool_registry=dummy_registry)

    plan = PlannerOutput(
        plan_id="plan_bad_dep",
        goal="do something with missing dep",
        tasks=[
            PlannedTask(task_id="t1", goal="Goal", tool_name="spotify_play", dependencies=["ghost_task"])
        ]
    )

    with pytest.raises(PlanValidationError) as exc:
        validator.validate(plan)
    assert "references non-existent dependency" in str(exc.value)


def test_cyclic_plan_rejected(dummy_registry):
    validator = PlanValidator(tool_registry=dummy_registry)

    plan = PlannerOutput(
        plan_id="plan_cycle",
        goal="circular dependency",
        tasks=[
            PlannedTask(task_id="t1", goal="Step 1", tool_name="spotify_play", dependencies=["t2"]),
            PlannedTask(task_id="t2", goal="Step 2", tool_name="browser_open", dependencies=["t1"]),
        ]
    )

    with pytest.raises(PlanValidationError) as exc:
        validator.validate(plan)
    assert "Cyclic dependency" in str(exc.value) or "Cycle detected" in str(exc.value)


def test_self_cycle_rejected(dummy_registry):
    validator = PlanValidator(tool_registry=dummy_registry)

    plan = PlannerOutput(
        plan_id="plan_self_cycle",
        goal="self dependent",
        tasks=[
            PlannedTask(task_id="t1", goal="Step 1", tool_name="spotify_play", dependencies=["t1"]),
        ]
    )

    with pytest.raises(PlanValidationError) as exc:
        validator.validate(plan)
    assert "cannot depend on itself" in str(exc.value)


def test_duplicate_task_ids_rejected(dummy_registry):
    validator = PlanValidator(tool_registry=dummy_registry)

    plan = PlannerOutput(
        plan_id="plan_dup",
        goal="duplicate tasks",
        tasks=[
            PlannedTask(task_id="dup_id", goal="Step 1", tool_name="spotify_play"),
            PlannedTask(task_id="dup_id", goal="Step 2", tool_name="browser_open"),
        ]
    )

    with pytest.raises(PlanValidationError) as exc:
        validator.validate(plan)
    assert "Duplicate task_id detected" in str(exc.value)


def test_invalid_timeout_and_retry_rejected(dummy_registry):
    validator = PlanValidator(tool_registry=dummy_registry)

    # Bad timeout <= 0
    bad_timeout_plan = PlannerOutput(
        plan_id="plan_bad_time",
        tasks=[PlannedTask(task_id="t1", goal="Step 1", tool_name="spotify_play", timeout=-5.0)]
    )
    with pytest.raises(PlanValidationError) as exc:
        validator.validate(bad_timeout_plan)
    assert "timeout must be positive" in str(exc.value)

    # Bad retry policy
    bad_retry_plan = PlannerOutput(
        plan_id="plan_bad_retry",
        tasks=[PlannedTask(task_id="t1", goal="Step 1", tool_name="spotify_play", retry_policy={"max_retries": -1})]
    )
    with pytest.raises(PlanValidationError) as exc:
        validator.validate(bad_retry_plan)
    assert "max_retries cannot be negative" in str(exc.value)


def test_planner_model_resource_manager_request(dummy_registry):
    """Planner must call ModelResourceManager.execute_request and parse output."""
    mock_model_mgr = MagicMock(spec=IModelResourceManager)

    mock_json_response = """
    {
      "plan_id": "plan_test_42",
      "goal": "play music and send message",
      "explanation": "Two independent operations",
      "tasks": [
        {
          "task_id": "task_1",
          "goal": "Play music",
          "tool_name": "spotify_play",
          "tool_args": {"query": "chill"},
          "dependencies": []
        },
        {
          "task_id": "task_2",
          "goal": "Send whatsapp",
          "tool_name": "whatsapp_send",
          "tool_args": {"to": "Rahul", "body": "hello"},
          "dependencies": []
        }
      ]
    }
    """

    mock_model_mgr.execute_request.return_value = ModelResult.success_result(
        request_id="req_001",
        model_role="HEAVY_LOCAL",
        output=mock_json_response,
        duration_ms=120.0,
        queue_wait_ms=2.0,
        inference_duration_ms=118.0,
        provider="MOCK",
        model_identifier="Qwen2.5-VL-7B-int4",
    )

    planner = Planner(model_manager=mock_model_mgr, tool_registry=dummy_registry)

    session = SessionContext(session_id="sess_100")
    turn = TurnContext(turn_id="turn_1", session_id="sess_100", user_input="play music and send rahul a message")

    plan = planner.plan(session_context=session, turn=turn, goal=turn.user_input)

    assert plan.plan_id == "plan_test_42"
    assert len(plan.tasks) == 2
    assert plan.tasks[0].task_id == "task_1"
    assert plan.tasks[0].tool_name == "spotify_play"
    assert plan.tasks[1].task_id == "task_2"

    # Verify model manager was invoked with HEAVY_LOCAL
    assert mock_model_mgr.execute_request.called
    req = mock_model_mgr.execute_request.call_args[0][0]
    assert req.model_role == ModelRole.HEAVY_LOCAL
