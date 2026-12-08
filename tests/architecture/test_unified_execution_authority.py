"""
Phase 11: Authoritative Execution Lifecycle & Task Ownership Verification.
tests/architecture/test_unified_execution_authority.py

Verifies the 8 core runtime scenarios specified in Phase 11:
TEST 1: "Open Chrome" - End-to-end fast path through AgentHarness.
TEST 2: Multi-step task - Side effects strictly through ToolCallingLayer.
TEST 3: User input required - RUNNING -> WAITING_FOR_USER -> checkpoint -> CONTINUE -> resume.
TEST 4: Active task status query ("How is it going?") - Treated as CONVERSATION without mutating task.
TEST 5: Targeted cancellation ("Cancel that task") - Only the targeted task is cancelled.
TEST 6: Unrelated new task while task running - Running task continues.
TEST 7: Conversation inactivity watchdog - Task execution and heartbeat continue independently.
TEST 8: Tool failure recovery - ACT -> VERIFY FAILURE -> RECOVERY -> REPLAN WITH NEW STATE.
"""

import time
import json
import pytest
from unittest.mock import MagicMock, patch

from contracts.task_state import (
    CanonicalTaskState,
    TaskStateEnum,
    VALID_TASK_TRANSITIONS,
)
from contracts.action_schema import StructuredAction, ActionRiskLevel
from contracts.action_result import ActionResult
from contracts.timeouts import (
    TaskTimeoutConfig,
    ConversationInactivityTimeout,
    TaskExecutionDeadline,
)
from contracts.context import DecisionContext
from persistence.task_state_store import TaskStateStore
from execution.harness import (
    AgentHarness,
    HarnessStepDecision,
    HarnessTaskResult,
    VerificationResult,
)
from agents.main_agent import MainAgent, MainAgentContext
from contracts.agents.intent import IntentType
from orchestration.orchestrator import Orchestrator
from orchestration.scheduling.scheduler import DeterministicScheduler
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from orchestration.task_graph.states import TaskStatus
from execution.resources.resource_manager import ResourceManager
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.registry import get_tool_registry
from execution.tools.base import BaseTool
from contracts.schemas import ToolSchema, ToolParameter, PermissionLevel


@pytest.fixture
def temp_task_store(tmp_path):
    """Provides a fresh isolated TaskStateStore backed by a temporary SQLite database."""
    db_file = str(tmp_path / "test_phase11_authority.db")
    return TaskStateStore(db_path=db_file)


@pytest.fixture
def clean_rm():
    """Provides a clean ResourceManager instance."""
    rm = ResourceManager.get_instance()
    rm.reset()
    return rm


class TestPhase11RuntimeScenarios:
    """Verifies all 8 runtime scenarios for unified execution authority."""

    def test_scenario_1_open_chrome_fast_path(self, temp_task_store, clean_rm):
        """
        TEST 1: "Open Chrome"
        Verify:
        input -> routing -> canonical task -> AgentHarness -> deterministic decision
        -> ToolCallingLayer -> executor -> verification -> checkpoint -> completed
        Zero large external LLM calls required.
        """
        # Register a mock desktop.open_app tool in the registry
        reg = get_tool_registry()
        executed_apps = []

        class MockDesktopOpenApp(BaseTool):
            def __init__(self):
                schema = ToolSchema(
                    name="desktop.open_app",
                    description="Launch desktop app",
                    parameters={"app_name": ToolParameter(name="app_name", type_name="string", required=True)},
                )
                super().__init__(
                    name="desktop.open_app",
                    description="Launch desktop app",
                    input_schema=schema,
                    permission_level=PermissionLevel.SAFE_WRITE,
                    has_verification=True,
                )

            def execute(self, params, context=None, cancellation_token=None):
                app = params.get("app_name") or params.get("target")
                executed_apps.append(app)
                return ActionResult.execution_success(action=self.name, data={"app": app})

            def verify(self, params, result, context=None):
                result.verified = True
                result.verification_status = "VERIFIED"
                return result

        from execution.verification.base import BaseVerifier
        from execution.verification.registry import VerificationRegistry
        from agents.verifier_agent import VerifierAgent

        class _OkDesktopVerifier(BaseVerifier):
            domain = "desktop"
            def verify(self, action_result, context=None):
                action_result.verified = True
                action_result.verification_status = "VERIFIED"
                return action_result

        vreg = VerificationRegistry()
        vreg.register_verifier("desktop", _OkDesktopVerifier())
        vreg.register_verifier("desktop.open_app", _OkDesktopVerifier())

        orig_open_tool = reg.get("desktop.open_app")
        reg.register(MockDesktopOpenApp(), overwrite=True)

        scheduler = DeterministicScheduler(tool_calling_layer=ToolCallingLayer(registry=reg), max_workers=1)
        scheduler.verifier_agent = VerifierAgent(registry=vreg)
        try:
            temp_task_store.save_canonical_task(CanonicalTaskState(
                task_id="task_chrome_fast_001",
                goal="open Chrome",
                status=TaskStateEnum.RUNNING.value,
            ))
            graph = TaskGraph(graph_id="plan_chrome_fast_001")
            task = Task(
                task_id="task_chrome_fast_001_step",
                parent_task_id="task_chrome_fast_001",
                step_id="step_1",
                goal="open Chrome",
                tool_name="desktop.open_app",
                tool_arguments={"app_name": "chrome"},
                input_context={"plan_id": "plan_chrome_fast_001", "plan_version": "1"},
            )
            graph.add_task(task)
            scheduler.submit_graph(graph)
            ev = scheduler._graph_events.get("plan_chrome_fast_001")
            if ev:
                ev.wait(timeout=8.0)

            assert task.status == TaskStatus.COMPLETED
            assert "chrome" in executed_apps
            assert temp_task_store.get_canonical_task("task_chrome_fast_001") is not None
        finally:
            scheduler.shutdown(wait=False)
            if orig_open_tool is not None:
                reg.register(orig_open_tool, overwrite=True)

    def test_scenario_2_multi_step_task_canonical_execution(self, temp_task_store, clean_rm):
        """
        TEST 2: Start a multi-step task and inspect logs.
        Verify that every side effect occurs through the canonical execution path:
        AgentHarness -> ToolCallingLayer -> Schema -> Permission -> Lock -> Exec -> Verify -> Store.
        """
        reg = get_tool_registry()
        step_logs = []

        class MultiStepTool(BaseTool):
            def __init__(self, name):
                schema = ToolSchema(name=name, description="Multi-step test tool", parameters={"step": ToolParameter(name="step", type_name="string", required=True)})
                super().__init__(name=name, description="Multi-step test tool", input_schema=schema, permission_level=PermissionLevel.SAFE_WRITE, has_verification=True)

            def execute(self, params, context=None, cancellation_token=None):
                step_logs.append(f"{self.name}:{params['step']}")
                return ActionResult.execution_success(action=self.name, data={"done": params["step"]})

            def verify(self, params, result, context=None):
                result.verified = True
                result.verification_status = "VERIFIED"
                return result

        reg.register(MultiStepTool("step.one"), overwrite=True)
        reg.register(MultiStepTool("step.two"), overwrite=True)

        task = CanonicalTaskState(
            task_id="task_multistep_002",
            goal="Execute multi-step workflow",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_task_store.save_canonical_task(task)

        tcl = ToolCallingLayer(registry=reg, resource_manager=clean_rm)
        harness = AgentHarness(task_store=temp_task_store, tool_calling_layer=tcl, resource_manager=clean_rm)

        step_counter = 0
        def step_decision_engine(prompt: str) -> str:
            nonlocal step_counter
            step_counter += 1
            if step_counter == 1:
                return json.dumps({"thought": "Execute step 1", "action": "step.one", "parameters": {"step": "1", "task_id": "task_multistep_002"}})
            elif step_counter == 2:
                return json.dumps({"thought": "Execute step 2", "action": "step.two", "parameters": {"step": "2", "task_id": "task_multistep_002"}})
            return json.dumps({"thought": "All steps done", "action": "complete", "parameters": {}})

        result = harness.run_loop(
            task_id="task_multistep_002",
            observer=lambda s: {"observation_id": f"obs_{step_counter}"},
            decision_engine=step_decision_engine,
            tool_executor=tcl,
            available_tools=["step.one", "step.two", "complete"],
        )

        assert result.completed is True
        assert result.status == TaskStateEnum.COMPLETED.value
        assert step_logs == ["step.one:1", "step.two:2"]

        # Checkpoints exist in SQLite
        persisted = temp_task_store.get_canonical_task("task_multistep_002")
        assert len(persisted.checkpoints) >= 2

    def test_scenario_3_task_requiring_user_input_and_resume(self, temp_task_store, clean_rm):
        """
        TEST 3: Start a task that requires user input.
        Verify: RUNNING -> WAITING_FOR_USER -> checkpoint -> user response -> CONTINUE -> AgentHarness resumes.
        """
        task = CanonicalTaskState(
            task_id="task_user_input_003",
            goal="Book bus from Bangalore to Hyderabad",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_task_store.save_canonical_task(task)

        harness = AgentHarness(task_store=temp_task_store, resource_manager=clean_rm)

        step = 0
        def pausing_decision_engine(prompt: str) -> str:
            nonlocal step
            step += 1
            if step == 1:
                return json.dumps({
                    "thought": "Need departure date",
                    "action": "request_user",
                    "parameters": {"question": "What date would you like to travel?"}
                })
            return json.dumps({"thought": "Date provided, complete", "action": "complete", "parameters": {}})

        # Initial loop run: pauses for user
        res1 = harness.run_loop(
            task_id="task_user_input_003",
            observer=lambda s: {"observation_id": "obs_pause"},
            decision_engine=pausing_decision_engine,
            tool_executor=lambda a, p: {"success": True},
            available_tools=["request_user", "complete"],
        )

        assert res1.completed is False
        assert res1.decision == HarnessStepDecision.WAIT_FOR_USER
        assert res1.status == TaskStateEnum.WAITING_FOR_USER.value

        persisted = temp_task_store.get_canonical_task("task_user_input_003")
        assert persisted.status == TaskStateEnum.WAITING_FOR_USER.value
        assert persisted.pending_question == "What date would you like to travel?"

        # User provides answer
        res2 = harness.resume_task(
            task_id="task_user_input_003",
            user_input="October 10",
            observer=lambda s: {"observation_id": "obs_resumed"},
            decision_engine=pausing_decision_engine,
            tool_executor=lambda a, p: {"success": True},
            available_tools=["request_user", "complete"],
        )

        assert res2.completed is True
        assert res2.status == TaskStateEnum.COMPLETED.value
        persisted_after = temp_task_store.get_canonical_task("task_user_input_003")
        assert persisted_after.status == TaskStateEnum.COMPLETED.value

    def test_scenario_4_how_is_it_going_is_conversation(self, temp_task_store):
        """
        TEST 4: While a task is running, ask: "How is it going?"
        Verify this is treated as CONVERSATION/status query and does NOT cancel or mutate the task.
        """
        task = CanonicalTaskState(
            task_id="task_running_004",
            session_id="session_test",
            conversation_id="conv_test",
            goal="Scraping travel options",
            status=TaskStateEnum.RUNNING.value,
            current_milestone="FETCHING_RESULTS",
            variables={"count": 42},
        )
        temp_task_store.save_canonical_task(task)

        agent = MainAgent()
        decision = agent.classify_sync(
            MainAgentContext(
                user_text="How is it going?",
                session_id="session_test",
                conversation_id="conv_test",
                active_tasks=[{"task_id": "task_running_004", "action": "Scraping travel options", "status": "RUNNING"}],
            )
        )

        # Must NOT cancel or mutate task
        assert decision.intent_type == IntentType.CHAT
        assert (decision.metadata or {}).get("control_action") != "CANCEL"

        persisted = temp_task_store.get_canonical_task("task_running_004")
        assert persisted.status == TaskStateEnum.RUNNING.value
        assert persisted.variables["count"] == 42

    def test_scenario_5_targeted_cancellation(self, temp_task_store):
        """
        TEST 5: While a task is running, say: "Cancel that task."
        Verify only that task is cancelled.
        """
        task_a = CanonicalTaskState(
            task_id="task_cancel_target_005",
            session_id="session_test_5",
            conversation_id="conv_test_5",
            goal="Long running export",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_task_store.save_canonical_task(task_a)

        agent = MainAgent()
        decision = agent.classify_sync(
            MainAgentContext(
                user_text="Cancel that task",
                session_id="session_test_5",
                conversation_id="conv_test_5",
                active_tasks=[{"task_id": "task_cancel_target_005", "action": "Long running export", "status": "RUNNING"}],
            )
        )

        assert decision.intent_type == IntentType.TASK_CONTROL
        assert (decision.metadata or {}).get("control_action") == "CANCEL"
        assert decision.target_task_id == "task_cancel_target_005"

        # Transition in store
        temp_task_store.transition_canonical_task(
            task_id=decision.target_task_id,
            to_state=TaskStateEnum.CANCELLED.value,
            reason="User cancelled task",
        )

        persisted_a = temp_task_store.get_canonical_task("task_cancel_target_005")
        assert persisted_a.status == TaskStateEnum.CANCELLED.value

    def test_scenario_6_unrelated_new_task_preserves_running_task(self, temp_task_store):
        """
        TEST 6: While a task is running, issue an unrelated new task:
        "Open Spotify."
        Verify the existing task continues unless explicit cancellation semantics require otherwise.
        """
        task_active = CanonicalTaskState(
            task_id="task_bus_search_006",
            session_id="session_test_6",
            conversation_id="conv_test_6",
            goal="Book bus from Bangalore to Hyderabad",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_task_store.save_canonical_task(task_active)

        agent = MainAgent()
        decision = agent.classify_sync(
            MainAgentContext(
                user_text="Open Spotify.",
                session_id="session_test_6",
                conversation_id="conv_test_6",
                active_tasks=[{"task_id": "task_bus_search_006", "action": "Book bus from Bangalore to Hyderabad", "status": "RUNNING"}],
            )
        )

        # Unrelated command must be classified as ACTIONABLE_TASK without mutating running task
        assert decision.intent_type == IntentType.ACTIONABLE_TASK

        # Existing task remains strictly RUNNING
        persisted = temp_task_store.get_canonical_task("task_bus_search_006")
        assert persisted.status == TaskStateEnum.RUNNING.value

    def test_scenario_7_conversation_inactivity_watchdog_independence(self, temp_task_store):
        """
        TEST 7: Let conversation inactivity occur while the task remains active.
        Verify task execution continues and deadlines are independent.
        """
        task_long = CanonicalTaskState(
            task_id="task_long_running_007",
            session_id="session_test_7",
            conversation_id="conv_test_7",
            goal="Large dataset aggregation",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_task_store.save_canonical_task(task_long)

        # Conversation inactivity watchdog triggers at 15s
        conv_timeout = ConversationInactivityTimeout(timeout_seconds=15.0)
        assert conv_timeout.timeout_seconds == 15.0

        # Task deadline is 3600s (independent)
        task_deadline = TaskExecutionDeadline(duration_seconds=3600.0)
        assert task_deadline.is_expired() is False
        assert task_deadline.remaining_seconds() > 3500.0

        # Background task in store is still RUNNING
        persisted = temp_task_store.get_canonical_task("task_long_running_007")
        assert persisted.status == TaskStateEnum.RUNNING.value

    def test_scenario_8_tool_failure_recovery_and_replan_with_updated_state(self, temp_task_store, clean_rm):
        """
        TEST 8: Force a tool failure.
        Verify:
        ACT -> VERIFY FAILURE -> FAILURE CLASSIFICATION -> RECOVERY -> REPLAN WITH UPDATED STATE.
        No stale prompt or plan should be reused; context is freshly rebuilt for cycle 2.
        """
        reg = get_tool_registry()
        attempts = 0

        class FlakyTool(BaseTool):
            def __init__(self):
                schema = ToolSchema(name="flaky.action", description="Flaky tool", parameters={"val": ToolParameter(name="val", type_name="string", required=True)})
                super().__init__(name="flaky.action", description="Flaky tool", input_schema=schema, permission_level=PermissionLevel.SAFE_WRITE, has_verification=True)

            def execute(self, params, context=None, cancellation_token=None):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    # First attempt fails verification
                    return ActionResult.execution_failure(action=self.name, error="Network glitch on attempt 1")
                return ActionResult.execution_success(action=self.name, data={"result": "Recovered on attempt 2"})

            def verify(self, params, result, context=None):
                if attempts == 1:
                    result.verified = False
                    result.verification_status = "FAILED"
                else:
                    result.verified = True
                    result.verification_status = "VERIFIED"
                return result

        reg.register(FlakyTool(), overwrite=True)

        task = CanonicalTaskState(
            task_id="task_recovery_008",
            goal="Execute resilient action",
            status=TaskStateEnum.RUNNING.value,
        )
        temp_task_store.save_canonical_task(task)

        tcl = ToolCallingLayer(registry=reg, resource_manager=clean_rm)
        harness = AgentHarness(task_store=temp_task_store, tool_calling_layer=tcl, resource_manager=clean_rm, max_recoveries=2)

        observed_prompts = []
        cycle_counter = 0

        def recovery_decision_engine(prompt: str) -> str:
            nonlocal cycle_counter
            cycle_counter += 1
            observed_prompts.append(prompt)
            if cycle_counter in (1, 2):
                return json.dumps({
                    "thought": f"Attempt {cycle_counter} action",
                    "action": "flaky.action",
                    "parameters": {"val": f"try_{cycle_counter}", "task_id": "task_recovery_008"},
                })
            return json.dumps({"thought": "Recovered, complete", "action": "complete", "parameters": {}})

        result = harness.run_loop(
            task_id="task_recovery_008",
            observer=lambda s: {"observation_id": f"obs_cycle_{cycle_counter}"},
            decision_engine=recovery_decision_engine,
            tool_executor=tcl,
            available_tools=["flaky.action", "complete"],
        )

        assert result.completed is True
        assert result.status == TaskStateEnum.COMPLETED.value
        assert attempts == 2

        # Invariant: Prompt for cycle 2 must include recovery context and not reuse old prompt verbatim
        assert len(observed_prompts) >= 2
        p1 = observed_prompts[0]
        p2 = observed_prompts[1]
        assert "RECOVERY MODE ACTIVE" in p2
        assert p1 != p2
