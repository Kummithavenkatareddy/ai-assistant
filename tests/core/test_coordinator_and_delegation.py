"""
Tests for Coordinator Modernization and Agent Delegation (Phase 4).
Verifies:
- Wiring between Coordinator, ExecutiveAgent, and DeterministicScheduler.
- Preservation of conversational fast-path for non-actionable queries.
- Cooperative cancellation propagation across DAG tasks.
- Cooperative timeout propagation and error reporting.
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from core.scheduler.scheduler import DeterministicScheduler
from core.executive_agent import ExecutiveAgent
from core.coordinator.coordinator import Coordinator
from core.coordinator.router import RoutingDecision
from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from core.task_graph.states import TaskStatus
from core.cancellation.token import CancellationToken, CancellationError
from contracts.action_result import ActionResult


@pytest.fixture
def test_setup():
    """Provides isolated Coordinator, ExecutiveAgent, and DeterministicScheduler."""
    scheduler = DeterministicScheduler(max_workers=2)
    executive_agent = ExecutiveAgent()
    mock_model_mgr = MagicMock()
    mock_model_res = MagicMock(success=True, output="I am Sam, your assistant.")
    mock_model_mgr.execute_request.return_value = mock_model_res

    mock_planner = MagicMock()

    coordinator = Coordinator(
        scheduler=scheduler,
        model_manager=mock_model_mgr,
        planner=mock_planner,
        executive_agent=executive_agent,
    )

    yield {
        "scheduler": scheduler,
        "executive_agent": executive_agent,
        "coordinator": coordinator,
        "model_mgr": mock_model_mgr,
        "planner": mock_planner,
    }

    scheduler.shutdown(wait=False)


class TestCoordinatorExecutiveAgentWiring:
    """Verifies that Coordinator properly injects and wires DeterministicScheduler into ExecutiveAgent."""

    def test_wiring_on_init(self, test_setup):
        coordinator = test_setup["coordinator"]
        exec_agent = test_setup["executive_agent"]
        scheduler = test_setup["scheduler"]

        assert coordinator.executive_agent is exec_agent
        assert exec_agent.get_scheduler() is scheduler

    def test_wiring_on_setter(self, test_setup):
        coordinator = test_setup["coordinator"]
        scheduler = test_setup["scheduler"]
        new_agent = ExecutiveAgent()

        coordinator.executive_agent = new_agent
        assert coordinator.executive_agent is new_agent
        assert new_agent.get_scheduler() is scheduler

    def test_executive_agent_executes_dag_via_scheduler(self, test_setup):
        exec_agent = test_setup["executive_agent"]
        scheduler = test_setup["scheduler"]

        graph = TaskGraph(graph_id="exec_dag_test")
        task = Task(task_id="t_exec_1", goal="read file", tool_name="system.test")
        graph.add_task(task)

        res = exec_agent.execute_dag(graph)
        assert res is not None
        assert "exec_dag_test" in scheduler._graphs

    def test_executive_agent_aborts_on_pre_cancelled_token(self, test_setup):
        exec_agent = test_setup["executive_agent"]
        token = CancellationToken(name="PreCancelled")
        token.cancel("User aborted")

        graph = TaskGraph(graph_id="exec_dag_cancelled")
        task = Task(task_id="t_exec_2", goal="read file", tool_name="system.test")
        graph.add_task(task)

        with pytest.raises(CancellationError):
            exec_agent.execute_dag(graph, cancellation_token=token)


class TestConversationFastPathPreservation:
    """Verifies non-actionable conversation strictly bypasses task planning and execution."""

    def test_conversational_queries_bypass_scheduler(self, test_setup):
        coordinator = test_setup["coordinator"]
        scheduler = test_setup["scheduler"]
        model_mgr = test_setup["model_mgr"]

        conversational_inputs = [
            "Hello there",
            "How are you today?",
            "What can you do?",
            "Tell me a short joke",
        ]

        for user_msg in conversational_inputs:
            model_mgr.reset_mock()
            model_mgr.execute_request.return_value = MagicMock(
                success=True, output=f"Response to {user_msg}"
            )

            result = coordinator.handle_turn(user_msg)
            assert result.status == "CHAT"
            assert "Response to" in result.response_text
            assert model_mgr.execute_request.called
            # Ensure zero tasks or graphs were created or submitted
            assert len(scheduler._graphs) == 0


class TestCancellationPropagation:
    """Verifies cooperative cancellation propagation across Coordinator, Scheduler, and DAGs."""

    def test_explicit_cancellation_cancels_active_graph(self, test_setup):
        coordinator = test_setup["coordinator"]
        scheduler = test_setup["scheduler"]

        # Submit a long-running graph
        graph = TaskGraph(graph_id="graph_to_cancel")
        task = Task(
            task_id="task_slow_1",
            goal="long computation",
            tool_name="system.slow",
            timeout=10.0,
        )
        graph.add_task(task)

        # Manually register graph in session and submit to scheduler
        sid = coordinator.session_manager.active_session_id
        coordinator.session_manager.register_graph(sid, "graph_to_cancel")
        scheduler.submit_graph(graph)

        # Cancel the graph through coordinator
        cancelled = coordinator.cancel(target="graph_to_cancel", session_id=sid)
        assert cancelled is True

        # Wait for cancellation to settle
        ev = scheduler._graph_events.get("graph_to_cancel")
        if ev:
            ev.wait(timeout=2.0)

        # Verify scheduler status reflects cancellation
        g_res = scheduler._graph_results.get("graph_to_cancel")
        assert g_res is not None
        assert g_res.is_cancelled is True

    def test_cancellation_router_path(self, test_setup):
        coordinator = test_setup["coordinator"]
        scheduler = test_setup["scheduler"]

        # Register active task
        sid = coordinator.session_manager.active_session_id
        graph = TaskGraph(graph_id="graph_user_cancel")
        task = Task(task_id="task_cancel_me", goal="action", tool_name="system.test")
        graph.add_task(task)

        coordinator.session_manager.register_graph(sid, "graph_user_cancel")
        scheduler.submit_graph(graph)

        # User says "stop"
        result = coordinator.handle_turn("stop", session_id=sid)
        assert result.status == "CANCELLED"
        assert "Cancelled" in result.response_text


class TestTimeoutPropagation:
    """Verifies cooperative timeout propagation across Coordinator and Scheduler."""

    def test_coordinator_timeout_triggers_graph_cancellation(self, test_setup):
        coordinator = test_setup["coordinator"]
        scheduler = test_setup["scheduler"]

        # Fast action that will take time
        graph = TaskGraph(graph_id="timeout_graph")
        task = Task(
            task_id="task_timeout_1",
            goal="sleeping",
            tool_name="system.sleep",
            timeout=5.0,
        )
        graph.add_task(task)

        sid = coordinator.session_manager.active_session_id
        coordinator.session_manager.register_graph(sid, "timeout_graph")
        scheduler.submit_graph(graph)

        # Wait with very tight timeout
        start = time.time()
        ev = scheduler._graph_events.get("timeout_graph")
        assert ev is not None

        # Simulate timeout trigger in coordinator loop
        scheduler.cancel_graph("timeout_graph", reason="Graph execution timed out after 0.1s.")
        ev.wait(timeout=2.0)

        g_res = scheduler._graph_results.get("timeout_graph")
        assert g_res is not None
        assert g_res.is_success is False
        assert g_res.status in ("FAILED", "CANCELLED")
        assert "timed out" in g_res.task_results["task_timeout_1"].error.lower()
        assert g_res.task_results["task_timeout_1"].error_type == "TimeoutError"
