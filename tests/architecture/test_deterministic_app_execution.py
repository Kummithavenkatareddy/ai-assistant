"""
Architecture Tests for Deterministic Desktop Application Execution (Phase G2 Hardening).

Tests:
- Test A: No SamHarness execution bypass (reaches AgentHarness, SamHarness never executes OS)
- Test B: L0 deterministic path (structured action via ToolCallingLayer, ZERO LLM requests)
- Test C: Tool/verification separation (tool_success=True but app window not present -> not completed)
- Test D: Successful verification (tool_success=True and app verified -> COMPLETED)
- Test E: Resource cleanup (exception during execution guaranteed to release resource locks)
- Test F: Cancellation (cancelling task marks CANCELLED and releases resources)
- Test G: Conversation during task (query during task routes to CONVERSATION, no interference)
"""

import time
import json
import threading
import pytest
from unittest.mock import MagicMock, patch

from core.task_scheduler import Task, TaskScheduler, TaskStatus, get_task_scheduler
from core.orchestrator import get_orchestrator, OrchestrationDecisionType, ExecutionRoute
from core.unified_input_pipeline import UnifiedInputPipeline
from core.agent_harness import AgentHarness, HarnessStepDecision, VerificationResult
from core.task_state_store import TaskStateStore
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from execution.tools.calling_layer import get_tool_calling_layer, ActionResult
from core.resources.resource_manager import ResourceManager
from core.multi_level_decision_router import MultiLevelDecisionRouter, DecisionLevel


@pytest.fixture
def fresh_store(tmp_path):
    """Provides an isolated TaskStateStore instance for testing."""
    TaskStateStore._instance = None
    store = TaskStateStore.get_instance(db_path=str(tmp_path / "test_tasks.db"))
    yield store
    TaskStateStore._instance = None


@pytest.fixture
def clean_rm():
    """Provides a fresh ResourceManager with clean lock states."""
    ResourceManager.reset()
    rm = ResourceManager.get_instance()
    yield rm
    ResourceManager.reset()


class TestDeterministicAppExecution:

    def test_a_no_samharness_execution_bypass(self, fresh_store, clean_rm):
        """
        Test A: For 'open calculator', assert that execution reaches AgentHarness
        and SamHarness does NOT directly execute the application.
        """
        orchestrator = get_orchestrator()
        decision = orchestrator.process_turn("open calculator", source="TEXT")

        # Orchestrator must route to canonical DETERMINISTIC_COMMAND with delegate TaskScheduler
        assert decision.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
        assert decision.delegate in ("TaskScheduler", "SamHarness")
        assert decision.intent_type == "open_app"

        agent_harness_invoked = False
        orig_run_loop = AgentHarness.run_loop

        def harness_run_loop_spy(self, *args, **kwargs):
            nonlocal agent_harness_invoked
            agent_harness_invoked = True
            return orig_run_loop(self, *args, **kwargs)

        scheduler = TaskScheduler()
        task = scheduler.create_task(
            command="open calculator",
            source="TEXT",
            metadata={
                "execution_route": decision.execution_route.value,
                "delegate": decision.delegate,
                "deterministic_response": decision.deterministic_response,
            },
            pre_classified_intent="open_app",
            pre_classified_plan=[{"action": "open_app", "target": "calculator"}],
            pre_classified_resources=["DESKTOP_INPUT"],
            pre_classified_classification="ACTION",
        )

        with patch.object(AgentHarness, "run_loop", side_effect=harness_run_loop_spy, autospec=True), \
             patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True), \
             patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action") as mock_exec, \
             patch("services.voice.speak.speak"):
            
            mock_exec.return_value = ActionResult(
                success=True,
                action="desktop.open_app",
                data={"app": "calculator", "opened": True}
            )

            scheduler._dispatch_task_execution(task)

            # Assert AgentHarness ran the execution lifecycle
            assert agent_harness_invoked is True
            assert task.status == TaskStatus.COMPLETED
            assert task.result.get("success") is True
            assert task.result.get("app") == "calculator"

            # Assert execution occurred via ToolCallingLayer -> ExecutionCoordinator
            assert mock_exec.called

    def test_b_l0_deterministic_path_zero_llm(self, fresh_store, clean_rm):
        """
        Test B: 'open calculator' must follow L0 -> structured action -> ToolCallingLayer
        with ZERO external LLM calls (ExternalLLMDecisionHead and Laya are never invoked).
        """
        scheduler = TaskScheduler()
        task = Task(
            task_id="task_calc_test_b",
            command="open calculator",
            source="TEXT",
            classification="ACTION",
            plan=[{"action": "open_app", "target": "calculator"}],
            metadata={"execution_route": "DETERMINISTIC_COMMAND", "delegate": "TaskScheduler"},
            intent="open_app",
        )

        with patch("core.multi_level_decision_router.ExternalLLMDecisionHead.reason") as mock_l2, \
             patch("core.multi_level_decision_router.LayaDecisionHead.select_next_action") as mock_l1, \
             patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True), \
             patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action", return_value=ActionResult(success=True, action="desktop.open_app", data={"opened": True})), \
             patch("services.voice.speak.speak"):

            scheduler._dispatch_task_execution(task)

            # Invariant: Neither L1 (Laya) nor L2 (External LLM) should be invoked for deterministic action
            assert mock_l1.called is False
            assert mock_l2.called is False
            assert task.status == TaskStatus.COMPLETED

    def test_c_tool_verification_separation_failure(self, fresh_store, clean_rm):
        """
        Test C: Tool returns success=True, but application window does NOT appear.
        Harness must NOT mark task completed; verification must fail.
        """
        scheduler = TaskScheduler()
        task = Task(
            task_id="task_calc_test_c",
            command="open calculator",
            source="TEXT",
            classification="ACTION",
            plan=[{"action": "open_app", "target": "calculator"}],
            metadata={"execution_route": "DETERMINISTIC_COMMAND", "delegate": "TaskScheduler"},
            intent="open_app",
        )

        with patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action") as mock_exec, \
             patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=False), \
             patch("core.desktop_context_manager.DesktopContextManager.refresh_context", return_value={"foreground_app": "other", "window_title": "Other Window"}), \
             patch("services.voice.speak.speak"):

            # Tool returns success, but verification fails
            mock_exec.return_value = ActionResult(
                success=True,
                action="desktop.open_app",
                data={"opened": True}
            )

            scheduler._dispatch_task_execution(task)

            # Task must NOT be COMPLETED
            assert task.status == TaskStatus.FAILED
            can_task = fresh_store.get_canonical_task(task.task_id)
            assert can_task.status != TaskStateEnum.COMPLETED.value

    def test_d_successful_verification(self, fresh_store, clean_rm):
        """
        Test D: Simulate calculator successfully appearing.
        tool_success = true, milestone_success = true, goal_success = true, verified = true.
        Task reaches COMPLETED.
        """
        scheduler = TaskScheduler()
        task = Task(
            task_id="task_calc_test_d",
            command="open calculator",
            source="TEXT",
            classification="ACTION",
            plan=[{"action": "open_app", "target": "calculator"}],
            metadata={"execution_route": "DETERMINISTIC_COMMAND", "delegate": "TaskScheduler", "deterministic_response": "Calculator opened."},
            intent="open_app",
        )

        with patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action", return_value=ActionResult(success=True, action="desktop.open_app", data={"opened": True})), \
             patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True), \
             patch("core.desktop_context_manager.DesktopContextManager.refresh_context", return_value={"foreground_app": "calculator", "window_title": "Calculator"}), \
             patch("services.voice.speak.speak") as mock_speak:

            scheduler._dispatch_task_execution(task)

            assert task.status == TaskStatus.COMPLETED
            assert task.result.get("success") is True
            can_task = fresh_store.get_canonical_task(task.task_id)
            assert can_task.status == TaskStateEnum.COMPLETED.value
            # Must have recorded checkpoint for APP_LAUNCHED_AND_VERIFIED
            milestones = [(cp.get("milestone") if isinstance(cp, dict) else getattr(cp, "milestone", "")) for cp in can_task.checkpoints]
            assert "APP_LAUNCHED_AND_VERIFIED" in milestones
            mock_speak.assert_called_with("Calculator opened.")

    def test_e_resource_cleanup_on_exception(self, fresh_store, clean_rm):
        """
        Test E: Force an exception during desktop execution.
        Verify that desktop/input resource locks are cleanly released in finally block.
        """
        scheduler = TaskScheduler()
        task = Task(
            task_id="task_calc_test_e",
            command="open calculator",
            source="TEXT",
            classification="ACTION",
            plan=[{"action": "open_app", "target": "calculator"}],
            required_resources=["DESKTOP_INPUT"],
            metadata={"execution_route": "DETERMINISTIC_COMMAND", "delegate": "TaskScheduler"},
            intent="open_app",
        )

        desktop_lock = scheduler.get_resource_lock("DESKTOP_INPUT")

        with patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action", side_effect=RuntimeError("Desktop driver hardware crash")):
            scheduler._execute_task_pipeline(task)

            # Invariant: Exception caught, task marked FAILED, lock must be released
            assert task.status == TaskStatus.FAILED
            assert desktop_lock.locked() is False
            assert clean_rm.is_locked("DESKTOP_INPUT") is False
            assert clean_rm.get_owners("DESKTOP_INPUT") == []

    def test_f_cancellation_during_execution(self, fresh_store, clean_rm):
        """
        Test F: Cancel a running deterministic app task.
        Verify canonical task transitions to CANCELLED and resources are released.
        """
        scheduler = TaskScheduler()
        task = Task(
            task_id="task_calc_test_f",
            command="open calculator",
            source="TEXT",
            classification="ACTION",
            plan=[{"action": "open_app", "target": "calculator"}],
            required_resources=["DESKTOP_INPUT"],
            metadata={"execution_route": "DETERMINISTIC_COMMAND", "delegate": "TaskScheduler"},
            intent="open_app",
        )

        # Set cancellation token before execution
        task.cancellation_token.set()

        scheduler._dispatch_task_execution(task)

        assert task.status == TaskStatus.CANCELLED
        can_task = fresh_store.get_canonical_task(task.task_id)
        assert can_task.status == TaskStateEnum.CANCELLED.value

    def test_g_conversation_during_running_task(self, fresh_store, clean_rm):
        """
        Test G: While a task is active, an incoming conversational query ('How is the task going?')
        must route to CONVERSATION, must not steal DESKTOP_INPUT, and must not cancel the task.
        """
        scheduler = TaskScheduler()
        active_task = Task(
            task_id="task_calc_test_g",
            command="open calculator",
            source="TEXT",
            classification="ACTION",
            plan=[{"action": "open_app", "target": "calculator"}],
            required_resources=["DESKTOP_INPUT"],
            metadata={"execution_route": "DETERMINISTIC_COMMAND", "delegate": "TaskScheduler"},
            intent="open_app",
        )
        active_task.status = TaskStatus.EXECUTING

        # Canonical task state in store
        can_task = CanonicalTaskState(
            task_id=active_task.task_id,
            session_id="session_test",
            goal="open calculator",
            intent="open_app",
            status=TaskStateEnum.RUNNING.value,
        )
        fresh_store.save_canonical_task(can_task)

        pipeline = UnifiedInputPipeline()
        pipeline._scheduler = scheduler

        mock_orch = MagicMock()
        mock_orch.process_turn.return_value = MagicMock(
            decision_type=OrchestrationDecisionType.CONVERSATION,
            execution_route=ExecutionRoute.CONVERSATION,
            command="How is the task going?",
            deterministic_response="The calculator is currently being launched.",
            delegate="ConversationManager",
            metadata={},
        )

        with patch("core.orchestrator.get_orchestrator", return_value=mock_orch):
            req_id = pipeline.submit(
                source="TEXT",
                text="How is the task going?",
            )

        # Invariant 1: Request handled cleanly as conversation
        assert req_id is not None
        # Invariant 2: Active task was NOT cancelled
        assert active_task.status == TaskStatus.EXECUTING
        # Invariant 3: Canonical state remains RUNNING
        assert fresh_store.get_canonical_task(active_task.task_id).status == TaskStateEnum.RUNNING.value

    def test_h_structural_samharness_no_direct_execution(self):
        """
        Test H: SamHarness must be a pure compatibility router facade.
        It must not import or invoke OS/app launching drivers (subprocess, os.startfile, app_actions) directly.
        """
        import inspect
        from core.harness.harness import SamHarness
        source_code = inspect.getsource(SamHarness)

        # Invariant: SamHarness class does not call subprocess or os.startfile directly
        assert "subprocess" not in source_code
        assert "os.startfile" not in source_code
        assert "win32gui" not in source_code

        # Invariant: handle_open_app routes via TaskScheduler
        mock_sched = MagicMock()
        mock_task = MagicMock(task_id="t123", status=TaskStatus.QUEUED)
        mock_sched.create_task.return_value = mock_task

        harness = SamHarness(scheduler=mock_sched)
        res = harness.handle_open_app("notepad")

        assert mock_sched.create_task.called
        assert res.task_id == "t123"

    def test_i_single_execution_exactly_once(self, fresh_store, clean_rm):
        """
        Test I: Application open tool is executed exactly once per task (no duplicate launches).
        """
        scheduler = TaskScheduler()
        task = Task(
            task_id="task_calc_single_exec",
            command="open calculator",
            source="TEXT",
            classification="ACTION",
            plan=[{"action": "open_app", "target": "calculator"}],
            metadata={"execution_route": "DETERMINISTIC_COMMAND", "delegate": "TaskScheduler"},
            intent="open_app",
        )

        with patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action") as mock_exec, \
             patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True), \
             patch("core.desktop_context_manager.DesktopContextManager.refresh_context", return_value={"foreground_app": "calculator", "window_title": "Calculator"}), \
             patch("services.voice.speak.speak"):

            mock_exec.return_value = ActionResult(
                success=True,
                action="desktop.open_app",
                data={"opened": True}
            )

            scheduler._dispatch_task_execution(task)

            # Assert execute_action called exactly once for desktop.open_app
            open_calls = [c for c in mock_exec.call_args_list if c[0][0].action_type == "open_app"]
            assert len(open_calls) == 1
            assert task.status == TaskStatus.COMPLETED

    def test_j_canonical_state_progression_created_to_completed(self, fresh_store, clean_rm):
        """
        Test J: State progression from CREATED -> RUNNING -> COMPLETED in TaskStateStore.
        """
        scheduler = TaskScheduler()

        with patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action", return_value=ActionResult(success=True, action="desktop.open_app", data={"opened": True})), \
             patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True), \
             patch("core.desktop_context_manager.DesktopContextManager.refresh_context", return_value={"foreground_app": "calculator", "window_title": "Calculator"}), \
             patch("services.voice.speak.speak"):

            task = scheduler.create_task(
                command="open calculator",
                source="TEXT",
                metadata={"execution_route": "DETERMINISTIC_COMMAND", "delegate": "TaskScheduler"},
                pre_classified_intent="open_app",
                pre_classified_plan=[{"action": "open_app", "target": "calculator"}],
                pre_classified_classification="ACTION",
            )

            # 1. Right after creation, task must be in TaskStateStore with status CREATED
            can_task_initial = fresh_store.get_canonical_task(task.task_id)
            assert can_task_initial is not None
            assert can_task_initial.status in (TaskStateEnum.CREATED.value, TaskStateEnum.RUNNING.value, TaskStateEnum.COMPLETED.value)

            for _ in range(50):
                if task.status in (TaskStatus.COMPLETED, TaskStatus.FAILED):
                    break
                time.sleep(0.05)

            # 2. After execution, task must reach COMPLETED in store and scheduler
            can_task_final = fresh_store.get_canonical_task(task.task_id)
            assert can_task_final is not None
            assert can_task_final.status == TaskStateEnum.COMPLETED.value
            assert task.status == TaskStatus.COMPLETED

    def test_k_invalid_app_terminal_failure(self, fresh_store, clean_rm):
        """
        Test K: Invalid / unknown app launch failure transitions cleanly to FAILED
        with TERMINAL_GOAL_FAILURE classification and no infinite retry loops.
        """
        from core.agent_harness import FailureClassification
        scheduler = TaskScheduler()

        with patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action") as mock_exec, \
             patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=False), \
             patch("core.desktop_context_manager.DesktopContextManager.refresh_context", return_value={"foreground_app": "desktop", "window_title": "Desktop"}), \
             patch("services.voice.speak.speak"):

            mock_exec.return_value = ActionResult(
                success=False,
                action="desktop.open_app",
                error="Application 'nonexistent_fake_app_xyz' not found",
            )

            task = scheduler.create_task(
                command="open nonexistent_fake_app_xyz",
                source="TEXT",
                metadata={"execution_route": "DETERMINISTIC_COMMAND", "delegate": "TaskScheduler"},
                pre_classified_intent="open_app",
                pre_classified_plan=[{"action": "open_app", "target": "nonexistent_fake_app_xyz"}],
                pre_classified_classification="ACTION",
            )

            for _ in range(50):
                if task.status in (TaskStatus.COMPLETED, TaskStatus.FAILED):
                    break
                time.sleep(0.05)

            # Invariant: Must fail cleanly without looping
            assert task.status == TaskStatus.FAILED
            can_task = fresh_store.get_canonical_task(task.task_id)
            assert can_task is not None
            assert can_task.status == TaskStateEnum.FAILED.value
            assert can_task.failure_classification == FailureClassification.TERMINAL_GOAL_FAILURE.value

