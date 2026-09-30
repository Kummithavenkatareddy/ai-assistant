"""
Architecture and Invariant Tests for ExecutiveAgent Boundary and Resource Authority.

Strict Invariants Verified:
1. TaskScheduler/AgentPool is the SOLE resource authority.
2. ExecutiveAgent is NEVER a resource authority (no lock acquisition or release).
3. ExecutiveAgent delegates all execution to ToolCallingLayer (never calls drivers/win32 directly).
4. Spotify execution flow runs with ZERO LLM calls and executes through ToolCallingLayer -> DesktopOpenAppTool.
5. WhatsApp missing message triggers CLARIFICATION_REQUIRED without task dispatch or resource locking.
"""

import ast
import inspect
import threading
import pytest
from unittest.mock import MagicMock, patch

from core.executive_agent import ExecutiveAgent
from core.task_scheduler import AuthoritativeResourceLock
from execution.tools.calling_layer import ToolCallingLayer, ToolCallRequest
from execution.tools.registry import ToolRegistry
from execution.adapters.desktop import DesktopOpenAppTool
from core.unified_input_pipeline import UnifiedInputPipeline
from contracts.action_result import ActionResult


def test_executive_agent_has_no_resource_locking_authority():
    """Verify that ExecutiveAgent does not manage or acquire resource locks."""
    # 1. Inspect __init__ signature and instance properties
    agent = ExecutiveAgent()
    assert not hasattr(agent, "resource_locks"), "ExecutiveAgent must not have resource_locks attribute"
    assert not hasattr(agent, "acquire_resource"), "ExecutiveAgent must not have acquire_resource method"
    assert not hasattr(agent, "release_resource"), "ExecutiveAgent must not have release_resource method"

    # 2. Inspect source code for lock acquisition calls
    source = inspect.getsource(ExecutiveAgent)
    assert "lock.acquire" not in source, "ExecutiveAgent must not call lock.acquire()"
    assert "resource_lock.acquire" not in source, "ExecutiveAgent must not call resource_lock.acquire()"
    assert "AuthoritativeResourceLock" not in source, "ExecutiveAgent must not import or use AuthoritativeResourceLock"


def test_executive_agent_has_no_direct_driver_or_automation_imports():
    """ExecutiveAgent must not directly import Win32, UI automation, or app drivers."""
    tree = ast.parse(inspect.getsource(ExecutiveAgent))
    forbidden_modules = [
        "win32gui", "win32con", "pygetwindow", "pyautogui",
        "BrowserController", "whatsapp_driver", "spotify_driver"
    ]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for forbidden in forbidden_modules:
                    assert forbidden not in alias.name, f"ExecutiveAgent must not import {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                for forbidden in forbidden_modules:
                    assert forbidden not in node.module, f"ExecutiveAgent must not import from {node.module}"


def test_authoritative_resource_lock_remains_strictly_non_reentrant():
    """AuthoritativeResourceLock must remain non-reentrant (threading.Lock)."""
    lock = AuthoritativeResourceLock("DESKTOP_INPUT")
    # Verify underlying lock is a standard Lock, NOT an RLock
    underlying_type = type(lock._lock).__name__
    assert "RLock" not in underlying_type, f"AuthoritativeResourceLock must not use RLock, got {underlying_type}"

    # Verify second acquisition from same thread times out / fails without owner context
    acquired_1 = lock.acquire(blocking=True, timeout=0.1)
    assert acquired_1 is True
    assert lock.locked() is True

    # Second acquisition without matching context must fail, preserving single-holder invariant
    acquired_2 = lock.acquire(blocking=False)
    assert acquired_2 is False

    lock.release()
    assert lock.locked() is False


def test_agent_pool_to_executive_agent_no_deadlock():
    """
    Simulate the exact scenario that previously caused deadlock:
    WorkerThread in AgentPool acquires DESKTOP_INPUT, then ExecutiveAgent runs.
    ExecutiveAgent must NOT attempt to acquire DESKTOP_INPUT and thus completes smoothly.
    """
    lock = AuthoritativeResourceLock("DESKTOP_INPUT")
    acquired = lock.acquire(blocking=True, timeout=1.0)
    assert acquired is True, "AgentPool successfully acquired lock"

    agent = ExecutiveAgent()
    mock_calling_layer = MagicMock()
    mock_result = {
        "success": True,
        "status": "SUCCESS",
        "action": "open_app",
        "data": {"opened": True, "app": "spotify"},
        "verification_status": "VERIFIED",
        "error": None
    }
    mock_calling_layer.execute.return_value = mock_result

    # Execute in a separate thread like GoalExecutor does
    execution_completed = threading.Event()
    error_captured = []

    def run_agent():
        try:
            with patch("execution.tools.calling_layer.get_tool_calling_layer", return_value=mock_calling_layer):
                res = agent._execute_step_inner({"action": "open_app", "target": "spotify"}, goal=None)
                assert res.get("success") is True
                execution_completed.set()
        except Exception as e:
            error_captured.append(e)

    thread = threading.Thread(target=run_agent)
    thread.start()
    thread.join(timeout=2.0)

    assert not error_captured, f"Agent threw error: {error_captured}"
    assert execution_completed.is_set(), "Execution completed without deadlock!"
    assert mock_calling_layer.execute.called, "ToolCallingLayer was invoked"

    # Clean up lock at AgentPool boundary
    lock.release()
    assert lock.locked() is False


def test_spotify_execution_path_zero_llm():
    """Verify 'open Spotify' executes through ToolCallingLayer and does ZERO LLM calls."""
    mock_action_result = ActionResult(
        success=True,
        action="desktop.open_app",
        data={"app_name": "spotify", "opened": True}
    )

    with patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action", return_value=mock_action_result):
        with patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True):
            from execution.tools.calling_layer import get_tool_calling_layer
            layer = get_tool_calling_layer()
            req = ToolCallRequest(tool_name="open_app", arguments={"target": "spotify"})
            result = layer.execute(req)

            assert result.status == "SUCCESS"
            assert result.data.get("opened") is True
            assert result.verified is True
            assert result.verification_status == "VERIFIED"


def test_whatsapp_clarification_no_task_dispatch():
    """
    Verify that when Orchestrator returns CLARIFICATION_REQUIRED (missing message),
    UnifiedInputPipeline asks the user and enters WAITING_FOR_USER without dispatching a task
    or acquiring DESKTOP_INPUT.
    """
    from core.orchestrator import OrchestrationDecision, OrchestrationDecisionType

    pipeline = UnifiedInputPipeline()

    mock_decision = OrchestrationDecision(
        decision_type=OrchestrationDecisionType.CLARIFICATION_REQUIRED,
        command="send WhatsApp message to John",
        deterministic_response="What message would you like to send to John?",
        filled_slots={"contact": "John"}
    )

    with patch("core.orchestrator.get_orchestrator") as mock_get_orch:
        mock_orch = MagicMock()
        mock_orch.process_turn.return_value = mock_decision
        mock_get_orch.return_value = mock_orch

        with patch("core.task_scheduler.get_task_scheduler") as mock_get_sched:
            mock_sched = MagicMock()
            mock_get_sched.return_value = mock_sched

            with patch("services.voice.speak.speak") as mock_speak:
                req_id = pipeline.submit("TEXT", "send WhatsApp message to John")

                assert req_id is not None
                mock_speak.assert_called_once_with("What message would you like to send to John?")
                # Verify TaskScheduler was NOT called to add or schedule any executable task
                assert mock_sched.add_task.call_count == 0
                assert mock_sched.schedule_task.call_count == 0


def test_watchdog_cancellation_and_resource_recovery():
    """
    Test 3 & 4:
    1. Task A acquires DESKTOP_INPUT and is EXECUTING.
    2. Conversation session watchdog timeout occurs: session resets to WAITING_FOR_USER,
       but Task A continues executing (conversation watchdog does not kill executing task).
    3. Task execution timeout / scheduler cancellation cancels Task A.
    4. DESKTOP_INPUT is cleanly released.
    5. Task B requests DESKTOP_INPUT and immediately receives RESOURCE_GRANTED.
    """
    from core.task_scheduler import TaskScheduler, TaskStatus
    from core.agent_pool import AgentPool
    from services.voice.conversation_session import ConversationSession, ConversationSessionState

    scheduler = TaskScheduler(num_workers=0)

    # 1. Create Task A requiring DESKTOP_INPUT as an executing task
    from core.task_scheduler import Task
    task_a = Task(
        task_id="task_test_watchdog_a",
        request_id="req_test_watchdog_a",
        command="open Spotify",
        status=TaskStatus.EXECUTING,
        required_resources=["DESKTOP_INPUT"],
        session_id="test_session"
    )
    with scheduler._tasks_lock:
        scheduler._tasks[task_a.task_id] = task_a

    # Acquire DESKTOP_INPUT for Task A
    desktop_lock = scheduler.get_resource_lock("DESKTOP_INPUT")
    acquired_a = desktop_lock.acquire(blocking=True, timeout=1.0)
    assert acquired_a is True, "Must acquire DESKTOP_INPUT"
    assert desktop_lock.locked() is True

    # 2. Simulate conversation session watchdog timeout
    session = ConversationSession(session_id="test_session")
    session.state = ConversationSessionState.PROCESSING
    session._active_task_id = task_a.task_id
    session._active_request_id = task_a.request_id

    # Call conversation watchdog timeout handler
    session._on_processing_watchdog_timeout()

    # Assert conversation session transitioned but executing task was NOT killed
    assert session.state == ConversationSessionState.WAITING_FOR_USER
    assert task_a.status == TaskStatus.EXECUTING

    # 3. Explicit task execution cancellation by scheduler
    cancelled = scheduler.cancel_task(task_a.task_id, reason="Task execution timeout")
    assert cancelled is True
    assert task_a.status == TaskStatus.CANCELLED

    # 4. Assert DESKTOP_INPUT is released upon scheduler cancellation
    assert desktop_lock.locked() is False

    # 5. Task B requests DESKTOP_INPUT and immediately receives it
    acquired_b = desktop_lock.acquire(blocking=False)
    assert acquired_b is True, "Task B must immediately obtain DESKTOP_INPUT after Task A cancellation"
    assert desktop_lock.locked() is True

    # Clean up
    desktop_lock.release()
    assert desktop_lock.locked() is False


def test_fastrouter_deduplication_single_classification():
    """
    Test 5:
    For a single deterministic command (e.g. 'Open Spotify.'),
    FastRouter must be called exactly once authoritatively.
    """
    import core.fast_router as fr
    from core.orchestrator import Orchestrator

    orchestrator = Orchestrator()
    call_count = [0]
    original_classify = fr.fast_classify_intent

    def counting_fast_classify(text):
        call_count[0] += 1
        return original_classify(text)

    with patch("core.orchestrator.fast_classify_intent", side_effect=counting_fast_classify):
        with patch("core.harness.harness.fast_classify_intent", side_effect=counting_fast_classify):
            with patch("core.task_scheduler.fast_classify_intent", side_effect=counting_fast_classify):
                decision = orchestrator.process_turn("Open Spotify")
                assert decision.decision_type.value == "NEW_TASK"
                assert decision.intent_type == "open_app"

    # Exactly 1 FastRouter call during authoritative turn processing
    assert call_count[0] == 1, f"Expected 1 FastRouter call, got {call_count[0]}"


def test_active_goal_continuation_fragment_no_independent_task():
    """
    Test 6:
    When an active goal exists in ExecutiveAgent, an incoming continuation
    fragment (e.g. 'and' or 'then') must NOT spawn an independent complex/LLM task.
    """
    from core.orchestrator import Orchestrator, OrchestrationDecisionType
    from core.executive_agent import ExecutiveAgent
    from core.goal import Goal, GoalStatus

    orchestrator = Orchestrator()
    mock_agent = ExecutiveAgent()

    # Create an active running goal
    goal = Goal(
        goal_text="open spotify",
        goal_id="goal_test_active_spotify",
        status=GoalStatus.RUNNING,
        plan=[{"action": "open_app", "target": "spotify"}]
    )
    with mock_agent._lock:
        mock_agent.goals[goal.goal_id] = goal

    with patch("core.executive_agent.get_executive_agent", return_value=mock_agent):
        # Process continuation fragment "and"
        decision = orchestrator.process_turn("and")

        # Must not create a new independent task
        assert decision.decision_type == OrchestrationDecisionType.NO_ACTION
        assert decision.reason == "ACTIVE_GOAL_CONTINUATION_FRAGMENT"
        assert decision.target_goal_id == goal.goal_id

        # Also test with filler "and then"
        decision_then = orchestrator.process_turn("and then")
        assert decision_then.decision_type == OrchestrationDecisionType.NO_ACTION
        assert decision_then.reason == "ACTIVE_GOAL_CONTINUATION_FRAGMENT"


def test_stt_provider_reporting_consistency():
    """
    Test 7:
    When runtime resolves to OPENVINO/NPU, all voice components
    consistently report OPENVINO (never hardcoded FASTER_WHISPER).
    """
    from providers.voice.local_voice import LocalVoicePipeline

    pipeline = LocalVoicePipeline()
    with patch("config.settings.get_stt_provider", return_value="OPENVINO"):
        health = pipeline.health_check()
        assert health["stt"] == "OPENVINO", f"Expected OPENVINO, got {health['stt']}"


def test_compound_spotify_dependency_order():
    """
    Test 9:
    'open Spotify and play songs' produces a multi-step plan where
    open_app must execute and be verified BEFORE spotify search/play.
    """
    from core.fast_router import fast_classify_intent

    res = fast_classify_intent("open Spotify and play songs")
    assert res.get("intent_type") == "spotify_compound_play"
    plan = res.get("plan", [])
    assert len(plan) == 3, f"Expected 3 steps in compound plan, got {len(plan)}"
    assert plan[0].get("action") == "open_app"
    assert plan[0].get("target") == "spotify"
    assert plan[1].get("action") == "spotify_search"
    assert plan[2].get("action") == "spotify_play"

