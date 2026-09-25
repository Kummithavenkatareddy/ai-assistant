"""
Tests for Sam V2 Continuous Conversation, Interruption, and Context Continuity.
"""

import time
import pytest
from unittest.mock import MagicMock

from core.coordinator.coordinator import Coordinator
from core.planner.planner import Planner
from core.planner.schemas import PlannedTask, PlannerOutput
from core.session.manager import SessionManager
from core.session.context import SessionContext, TurnContext
from core.scheduler.scheduler import DeterministicScheduler
from tools.contracts.registry import ToolRegistry
from tools.contracts.tool import BaseTool
from tools.contracts.schemas import ToolSchema
from core.results.action_result import ActionResult
from models.resource_manager.interfaces import IModelResourceManager
from models.resource_manager.requests import ModelRequest, ModelRole
from models.resource_manager.results import ModelResult


class SlowTool(BaseTool):
    def __init__(self, name: str, sleep_s: float = 0.2):
        super().__init__(
            name=name,
            description=f"Slow {name}",
            input_schema=ToolSchema(name=name, description=f"Schema for {name}", parameters={}),
        )
        self.sleep_s = sleep_s
        self.call_count = 0
        self.cancelled = False

    def execute(self, cancellation_token=None, **kwargs) -> ActionResult:
        self.call_count += 1
        t_start = time.time()
        while time.time() - t_start < self.sleep_s:
            if cancellation_token and cancellation_token.is_cancelled:
                self.cancelled = True
                return ActionResult.execution_failure(action=self.name, error="Cancelled during run", error_type="CancelledError")
            time.sleep(0.01)
        return ActionResult.execution_success(action=self.name, output=f"{self.name} finished")


@pytest.fixture
def continuous_setup():
    tool_reg = ToolRegistry()
    slow_music = SlowTool("slow_music", sleep_s=0.2)
    slow_proj = SlowTool("slow_proj", sleep_s=0.2)
    tool_reg.register(slow_music)
    tool_reg.register(slow_proj)

    scheduler = DeterministicScheduler(max_workers=4)
    scheduler.tool_calling_layer.registry.register(slow_music)
    scheduler.tool_calling_layer.registry.register(slow_proj)

    mock_model_mgr = MagicMock(spec=IModelResourceManager)
    session_mgr = SessionManager()
    planner = MagicMock(spec=Planner)

    coord = Coordinator(
        scheduler=scheduler,
        model_manager=mock_model_mgr,
        planner=planner,
        session_manager=session_mgr,
        tool_registry=tool_reg,
    )

    return {
        "coord": coord,
        "scheduler": scheduler,
        "model_mgr": mock_model_mgr,
        "session_mgr": session_mgr,
        "planner": planner,
        "slow_music": slow_music,
        "slow_proj": slow_proj,
    }


def test_continuous_conversation_submitting_turns_while_executing(continuous_setup):
    coord = continuous_setup["coord"]
    planner = continuous_setup["planner"]
    model_mgr = continuous_setup["model_mgr"]

    planner.plan.return_value = PlannerOutput(
        plan_id="plan_music",
        tasks=[PlannedTask(task_id="t_music", goal="Play music", tool_name="slow_music")]
    )

    # Turn 1: Start music execution asynchronously
    res1 = coord.handle_turn("Play music on spotify and relax", wait_for_completion=False)
    assert res1.status == "SUCCESS"
    assert res1.graph_id is not None

    # Verify Turn 1 is running in background
    session = continuous_setup["session_mgr"].get_session()
    assert res1.graph_id in session.active_graph_ids

    # Turn 2: User speaks while Turn 1 is executing
    model_mgr.execute_request.return_value = ModelResult.success_result(
        request_id="m_002",
        model_role="FAST_LOCAL",
        output="Sure, I can tell you about that.",
        duration_ms=20.0,
        queue_wait_ms=1.0,
        inference_duration_ms=19.0,
        provider="MOCK",
        model_identifier="Qwen3-1.7B-int4-ov",
    )

    res2 = coord.handle_turn("What is on my schedule today?")
    assert res2.status == "CHAT"
    assert res2.response_text == "Sure, I can tell you about that."

    # Turn 2 did NOT cancel Turn 1's graph
    assert res1.graph_id in session.active_graph_ids

    # Let Turn 1 complete
    time.sleep(0.3)
    assert continuous_setup["slow_music"].call_count == 1


def test_explicit_cancellation_cancels_active_task(continuous_setup):
    coord = continuous_setup["coord"]
    planner = continuous_setup["planner"]

    planner.plan.return_value = PlannerOutput(
        plan_id="plan_to_cancel",
        tasks=[PlannedTask(task_id="t_slow", goal="Long task", tool_name="slow_music")]
    )

    # Launch task
    res1 = coord.handle_turn("Start long music session and chill", wait_for_completion=False)
    assert res1.status == "SUCCESS"
    graph_id = res1.graph_id

    # User says: "cancel that"
    res2 = coord.handle_turn("cancel that")
    assert res2.status == "CANCELLED"
    assert "Cancelled the active task" in res2.response_text

    # Graph is no longer active in session
    session = continuous_setup["session_mgr"].get_session()
    assert graph_id not in session.active_graph_ids


def test_ambiguous_cancellation_requests_clarification(continuous_setup):
    coord = continuous_setup["coord"]
    planner = continuous_setup["planner"]

    # Register two active graphs simultaneously
    planner.plan.side_effect = [
        PlannerOutput(plan_id="plan_1", tasks=[PlannedTask(task_id="t1", goal="Task 1", tool_name="slow_music")]),
        PlannerOutput(plan_id="plan_2", tasks=[PlannedTask(task_id="t2", goal="Task 2", tool_name="slow_proj")]),
    ]

    coord.handle_turn("Run task 1 and wait", wait_for_completion=False)
    coord.handle_turn("Run task 2 and wait", wait_for_completion=False)

    session = continuous_setup["session_mgr"].get_session()
    assert len(session.active_graph_ids) == 2

    # Cancellation with multiple active graphs must ask for clarification
    res_cancel = coord.handle_turn("cancel that")
    assert res_cancel.status == "AMBIGUOUS"
    assert "Multiple tasks are currently executing" in res_cancel.response_text


def test_ambiguous_confirmation_requests_clarification(continuous_setup):
    coord = continuous_setup["coord"]
    session_mgr = continuous_setup["session_mgr"]
    sid = session_mgr.active_session_id

    # Add two pending confirmations
    session_mgr.add_pending_confirmation(sid, "t_a", "g_1", "action_a", {})
    session_mgr.add_pending_confirmation(sid, "t_b", "g_2", "action_b", {})

    # Saying "yes" when 2 confirmations are pending must return AMBIGUOUS
    res = coord.handle_turn("yes")
    assert res.status == "AMBIGUOUS"
    assert "Multiple actions are waiting for confirmation" in res.response_text


def test_cancellation_does_not_trigger_replanning(continuous_setup):
    coord = continuous_setup["coord"]
    planner = continuous_setup["planner"]

    # Cancel command must NEVER invoke planner.plan or planner.replan
    res = coord.handle_turn("stop the previous task")
    assert not planner.plan.called
    assert not planner.replan.called
