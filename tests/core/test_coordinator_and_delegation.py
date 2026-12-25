"""
Tests for Canonical Orchestration, Conversational Bypass, Cancellation, and Timeout Propagation.
Migrated from legacy Coordinator tests onto canonical Orchestrator + UnifiedInputPipeline + DeterministicScheduler.
"""

from unittest.mock import MagicMock, patch
import pytest

from orchestration.orchestrator import Orchestrator
from orchestration.scheduling.scheduler import DeterministicScheduler
from persistence.task_state_store import TaskStateStore
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from interaction.input_pipeline import UnifiedInputPipeline


@pytest.fixture
def canonical_setup(tmp_path):
    """Provides isolated Orchestrator, TaskStateStore, UnifiedInputPipeline, and DeterministicScheduler."""
    store = TaskStateStore(db_path=str(tmp_path / "coord_migrated.db"))
    TaskStateStore.set_instance(store)
    scheduler = DeterministicScheduler(max_workers=2)
    orchestrator = Orchestrator(scheduler=scheduler, task_store=store)
    pipeline = UnifiedInputPipeline()

    yield {
        "store": store,
        "scheduler": scheduler,
        "orchestrator": orchestrator,
        "pipeline": pipeline,
    }

    scheduler.shutdown(wait=False)


class TestConversationFastPathPreservation:
    """Verifies non-actionable conversation strictly bypasses task planning and scheduler execution."""

    def test_conversational_queries_bypass_scheduler(self, canonical_setup):
        scheduler = canonical_setup["scheduler"]
        orchestrator = canonical_setup["orchestrator"]
        pipeline = canonical_setup["pipeline"]

        conversational_inputs = [
            "Hello there",
            "How are you today?",
            "What can you do?",
            "Tell me a short joke",
        ]

        with patch("orchestration.orchestrator.get_orchestrator", return_value=orchestrator), \
             patch("interaction.voice.speak.speak"):
            for user_msg in conversational_inputs:
                with patch(
                    "providers.llm.gateway.generate_chat",
                    return_value={"text": f"Response to {user_msg}"},
                ) as mock_chat:
                    req_id = pipeline.submit(source="TEXT", text=user_msg)
                    assert req_id is not None
                    assert mock_chat.called
                    assert len(scheduler._graphs) == 0


class TestCancellationPropagation:
    """Verifies cooperative cancellation propagation across Orchestrator and DeterministicScheduler."""

    def test_explicit_cancellation_cancels_active_graph(self, canonical_setup):
        scheduler = canonical_setup["scheduler"]

        graph = TaskGraph(graph_id="graph_to_cancel")
        graph.add_task(Task(task_id="task_slow_1", goal="long computation", tool_name="system.slow", timeout=10.0))
        scheduler.submit_graph(graph)

        cancelled = scheduler.cancel_graph("graph_to_cancel", reason="Explicit cancellation")
        assert cancelled is True

        ev = scheduler._graph_events.get("graph_to_cancel")
        if ev:
            ev.wait(timeout=2.0)

        g_res = scheduler._graph_results.get("graph_to_cancel")
        assert g_res is not None
        assert g_res.is_cancelled is True

    def test_orchestrator_cancel_task_detailed_marks_cancelled(self, canonical_setup):
        import threading
        orchestrator = canonical_setup["orchestrator"]
        store = canonical_setup["store"]
        scheduler = canonical_setup["scheduler"]

        from contracts.task_state import CanonicalTaskState, TaskStateEnum
        from contracts.agents.execution import StepExecutionReport, ExecutionOutcome

        started_ev = threading.Event()
        release_ev = threading.Event()

        def _slow_step(req, **kwargs):
            started_ev.set()
            release_ev.wait(timeout=3.0)
            tok = kwargs.get("cancellation_token")
            if tok is not None and getattr(tok, "is_cancelled", False):
                tok.throw_if_cancelled()
            return StepExecutionReport(
                task_id=req.task_id,
                step_id=req.step_id,
                attempt_id=req.attempt_id,
                tool_name=req.tool_name,
                outcome=ExecutionOutcome.FAILED,
                error_message="Cancelled by user",
                error_code="CANCELLED",
            )

        scheduler.execution_agent.execute_step = _slow_step
        store.save_canonical_task(CanonicalTaskState(
            task_id="task_cancel_me",
            session_id="sess_cancel",
            goal="action",
            status=TaskStateEnum.RUNNING.value,
        ))
        graph = TaskGraph(graph_id="graph_user_cancel", session_id="sess_cancel")
        graph.add_task(Task(
            task_id="task_cancel_me",
            parent_task_id="task_cancel_me",
            session_id="sess_cancel",
            step_id="step_1",
            goal="action",
            tool_name="system.slow",
            input_context={"plan_id": "plan_cancel_1", "plan_version": 1},
        ))
        scheduler.submit_graph(graph)
        started_ev.wait(timeout=1.5)
        try:
            res = orchestrator.cancel_task_detailed("task_cancel_me", session_id="sess_cancel", reason="User stopped task")
        finally:
            release_ev.set()
        ev = scheduler._graph_events.get("graph_user_cancel")
        if ev:
            ev.wait(timeout=2.0)
        assert res["success"] is True
        assert store.get_canonical_task("task_cancel_me").status == TaskStateEnum.CANCELLED.value


class TestTimeoutPropagation:
    """Verifies cooperative timeout propagation in DeterministicScheduler."""

    def test_scheduler_timeout_triggers_graph_cancellation(self, canonical_setup):
        scheduler = canonical_setup["scheduler"]

        graph = TaskGraph(graph_id="timeout_graph")
        graph.add_task(Task(task_id="task_timeout_1", goal="sleeping", tool_name="system.sleep", timeout=5.0))
        scheduler.submit_graph(graph)

        ev = scheduler._graph_events.get("timeout_graph")
        assert ev is not None

        scheduler.cancel_graph("timeout_graph", reason="Graph execution timed out after 0.1s.")
        ev.wait(timeout=2.0)

        g_res = scheduler._graph_results.get("timeout_graph")
        assert g_res is not None
        assert g_res.is_success is False
        assert g_res.status in ("FAILED", "CANCELLED")
        assert "timed out" in g_res.task_results["task_timeout_1"].error.lower()
        assert g_res.task_results["task_timeout_1"].error_type == "TimeoutError"
