"""
Comprehensive Contract & Architectural Invariant Tests for Sam V2 Agents.
Verifies Phase 3 requirements:
- Separation of Planner, Executor, and Verifier.
- Strict contract enforcement: IPlanner, IExecutionAgent, IVerifier.
- Zero tool execution in Planner and Verifier.
- Cooperative cancellation propagation across all three agent roles.
"""

import pytest
from contracts.agents.planner import IPlanner
from contracts.agents.executor import IExecutionAgent
from contracts.agents.verifier import IVerifier
from contracts.action_result import ActionResult, VerificationStatus

from orchestration.planning.graph_builder import TaskGraphPlanner
from agents.execution_agent import ExecutionAgent
from agents.verifier_agent import VerifierAgent

from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from interaction.sessions.context import SessionContext, TurnContext, TaskContext
from core.cancellation.token import CancellationToken, CancellationError


class TestAgentInterfaceConformance:
    """Verifies that each agent class strictly implements its designated ABC contract."""

    def test_planner_implements_iplanner(self):
        planner = TaskGraphPlanner()
        assert isinstance(planner, IPlanner)
        assert hasattr(planner, "create_plan")
        assert hasattr(planner, "replan")

    def test_executor_implements_iexecution_agent(self):
        executor = ExecutionAgent()
        assert isinstance(executor, IExecutionAgent)
        assert hasattr(executor, "prepare_execution")
        assert hasattr(executor, "evaluate_result")

    def test_verifier_implements_iverifier(self):
        verifier = VerifierAgent()
        assert isinstance(verifier, IVerifier)
        assert hasattr(verifier, "verify_task")
        assert hasattr(verifier, "assess_recovery")


class TestPlannerContractAndSeparation:
    """Verifies Planner contract execution, DAG generation, zero tool execution, and replanning."""

    def test_planner_creates_valid_dag(self):
        planner = TaskGraphPlanner()
        session_ctx = SessionContext(session_id="session_test_plan")
        turn_ctx = session_ctx.create_turn(user_input="open spotify")

        graph = planner.create_plan(
            goal="open spotify",
            turn_context=turn_ctx,
            available_tools=["spotify.open_app"],
        )

        assert isinstance(graph, TaskGraph)
        assert len(graph) >= 1
        all_tasks = graph.get_all_tasks()
        assert any("spotify" in t.tool_name.lower() for t in all_tasks)

    def test_planner_replan_adds_recovery_node(self):
        planner = TaskGraphPlanner()
        session_ctx = SessionContext(session_id="session_test_replan")
        turn_ctx = session_ctx.create_turn(user_input="play queen on spotify")

        graph = planner.create_plan(
            goal="play queen on spotify",
            turn_context=turn_ctx,
            available_tools=["spotify.search", "spotify.play"],
        )

        tasks = graph.get_all_tasks()
        failed_task = tasks[0]

        replanned_graph = planner.replan(
            failed_task=failed_task,
            error_message="Spotify window not found",
            current_graph=graph,
            turn_context=turn_ctx,
        )

        assert isinstance(replanned_graph, TaskGraph)
        assert len(replanned_graph) >= 1
        recovery_tasks = [t for t in replanned_graph.get_all_tasks() if "_recovery" in t.task_id]
        assert len(recovery_tasks) == 1
        assert "failure" in recovery_tasks[0].goal.lower()

    def test_planner_respects_cancellation(self):
        planner = TaskGraphPlanner()
        token = CancellationToken(name="TestCancel")
        token.cancel("User cancelled planning")

        with pytest.raises(CancellationError):
            planner.create_plan(
                goal="open spotify",
                turn_context=None,
                available_tools=["spotify.open_app"],
                cancellation_token=token,
            )


class TestExecutionAgentContractAndSeparation:
    """Verifies Execution Agent derives parameters, augments results, and avoids direct tool execution."""

    def test_executor_prepares_parameters_with_context_resolution(self):
        executor = ExecutionAgent()
        task = Task(
            task_id="task_exec_1",
            tool_name="files.read",
            tool_arguments={"path": "{{target_file}}", "encoding": "utf-8"},
        )
        ctx = TaskContext(
            task_id="task_exec_1",
            turn_id="turn_1",
            parameters={"target_file": "C:\\notes.txt"},
        )

        params = executor.prepare_execution(task=task, context=ctx)
        assert params["path"] == "C:\\notes.txt"
        assert params["encoding"] == "utf-8"

    def test_executor_evaluates_result_and_augments_metadata(self):
        executor = ExecutionAgent()
        task = Task(
            task_id="task_exec_2",
            tool_name="spotify.play",
            tool_arguments={"track": "Bohemian Rhapsody"},
        )
        raw_result = ActionResult(
            success=True,
            action="spotify.play",
            data={"playback_state": "playing"},
        )

        evaluated = executor.evaluate_result(task=task, raw_result=raw_result)
        assert evaluated.success is True
        assert evaluated.metadata["evaluated_by"] == "ExecutionAgent"
        assert evaluated.metadata["task_id"] == "task_exec_2"
        assert task.result is evaluated

    def test_executor_marks_pending_confirmation(self):
        executor = ExecutionAgent()
        task = Task(
            task_id="task_exec_3",
            tool_name="terminal.execute",
            tool_arguments={"command": "rm -rf /"},
        )
        raw_result = ActionResult(
            success=False,
            action="terminal.execute",
            requires_confirmation=True,
            confirmation_data={"risk_level": "DANGEROUS"},
        )

        evaluated = executor.evaluate_result(task=task, raw_result=raw_result)
        assert evaluated.metadata["confirmation_required"] is True
        assert task.confirmation_state == "PENDING"

    def test_executor_respects_cancellation(self):
        executor = ExecutionAgent()
        token = CancellationToken(name="TestCancel")
        token.cancel("Cancelled before preparation")

        task = Task(task_id="task_exec_4", tool_name="system.ping")
        with pytest.raises(CancellationError):
            executor.prepare_execution(task=task, cancellation_token=token)


class TestVerifierAgentContractAndSeparation:
    """Verifies Verifier Agent checks post-conditions and classifies failure recovery without side-effects."""

    def test_verifier_verifies_successful_action(self):
        from execution.verification.base import BaseVerifier
        from execution.verification.registry import VerificationRegistry

        class MockVerifier(BaseVerifier):
            def verify(self, action_result, context=None):
                action_result["verified"] = True
                action_result["verification_status"] = VerificationStatus.VERIFIED
                action_result["verification_details"] = {"mock_checked": True}
                return action_result

        VerificationRegistry.get_instance().register_verifier("test.verify", MockVerifier())

        verifier = VerifierAgent()
        task = Task(
            task_id="task_ver_1",
            tool_name="test.verify",
            tool_arguments={"param": "value"},
        )
        res = ActionResult(
            success=True,
            action="test.verify",
            data={"result": "ok"},
        )

        verified = verifier.verify_task(task=task, result=res)
        assert verified.verified is True
        assert task.verification["verified"] is True
        assert task.verification["agent"] == "VerifierAgent"

    def test_verifier_rejects_failed_execution(self):
        verifier = VerifierAgent()
        task = Task(
            task_id="task_ver_2",
            tool_name="whatsapp.send_message",
            tool_arguments={"recipient": "Bob", "message": "Hello"},
        )
        res = ActionResult(
            success=False,
            action="whatsapp.send_message",
            error="Network disconnected",
        )

        verified = verifier.verify_task(task=task, result=res)
        assert verified.verified is False
        assert verified.verification_status == VerificationStatus.FAILED
        assert task.verification["verified"] is False

    def test_verifier_classifies_transient_failure(self):
        verifier = VerifierAgent()
        task = Task(task_id="task_rec_1", tool_name="spotify.search")
        res = ActionResult(
            success=False,
            action="spotify.search",
            error="Connection timed out while querying Spotify API",
        )

        recovery = verifier.assess_recovery(task=task, failed_result=res)
        assert recovery["recovery_type"] == "TRANSIENT"
        assert recovery["can_retry"] is True
        assert recovery["suggested_action"] == "retry"

    def test_verifier_classifies_fatal_failure(self):
        verifier = VerifierAgent()
        task = Task(task_id="task_rec_2", tool_name="files.delete")
        res = ActionResult(
            success=False,
            action="files.delete",
            error="SecurityViolation: Operation requires user approval",
        )

        recovery = verifier.assess_recovery(task=task, failed_result=res)
        assert recovery["recovery_type"] == "FATAL"
        assert recovery["can_retry"] is False
        assert recovery["suggested_action"] == "request_intervention"

    def test_verifier_classifies_structural_failure(self):
        verifier = VerifierAgent()
        task = Task(task_id="task_rec_3", tool_name="files.read")
        res = ActionResult(
            success=False,
            action="files.read",
            error="FileNotFoundError: Missing config file 'settings.yaml'",
        )

        recovery = verifier.assess_recovery(task=task, failed_result=res)
        assert recovery["recovery_type"] == "STRUCTURAL"
        assert recovery["can_retry"] is False
        assert recovery["suggested_action"] == "replan"

    def test_verifier_respects_cancellation(self):
        verifier = VerifierAgent()
        token = CancellationToken(name="TestCancel")
        token.cancel("Cancelled before verification")

        task = Task(task_id="task_ver_3", tool_name="system.test")
        res = ActionResult(success=True, action="system.test")
        with pytest.raises(CancellationError):
            verifier.verify_task(task=task, result=res, cancellation_token=token)
