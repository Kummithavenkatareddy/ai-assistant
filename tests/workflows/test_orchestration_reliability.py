"""
Comprehensive test suite for Orchestration and Execution Reliability Phase:
1. Dependency Isolation (desktop.open_app without bs4).
2. Watchdog Separation (conversation watchdog does not kill executing tasks; scheduler handles task timeouts).
3. WhatsApp Message Collection (arbitrary sentences, typed MESSAGE_TEXT, speech gate acceptance, command supersession, same goal resumption).
4. Short Follow-up Interpretation ('No.' cancels active pending interaction instead of generic LLM task).
5. Spotify Deterministic Execution without Dependency Failures.
"""

import sys
import time
import pytest
from unittest.mock import patch, MagicMock

from contracts.action_result import ActionResult, ExecutionStatus
from contracts.task_graph import Goal, TaskNode, TaskStatus, WorkflowType
from core.orchestrator import get_orchestrator, reset_orchestrator, OrchestrationDecisionType
from core.task_scheduler import get_task_scheduler, reset_task_scheduler, Task, TaskPriority
from core.agent_pool import get_agent_pool, reset_agent_pool
from core.pending_interaction import get_pending_interaction_manager, PendingInteraction
from core.slot_types import SlotType, SlotValidator
from core.task_ownership_resolver import TaskOwnershipResolver, OwnershipDecision
from pipelines.voice.intentional_speech_gate import IntentionalSpeechGate, SpeechDecision
from services.voice.conversation_session import ConversationSession, ConversationSessionState


@pytest.fixture(autouse=True)
def clean_environment():
    reset_orchestrator()
    reset_task_scheduler()
    reset_agent_pool()
    get_pending_interaction_manager().clear()
    yield
    reset_orchestrator()
    reset_task_scheduler()
    reset_agent_pool()
    get_pending_interaction_manager().clear()


# ==============================================================================
# A. Dependency Isolation Tests
# ==============================================================================

def test_desktop_open_app_does_not_require_bs4():
    """Verify tool registry creation and desktop.open_app execution do not import bs4."""
    with patch.dict(sys.modules, {"bs4": None}):
        from execution.tools.builtins import create_default_tool_registry
        reg = create_default_tool_registry()
        open_tool = reg.get("desktop.open_app")
        assert open_tool is not None
        assert open_tool.name == "desktop.open_app"

        # Execute with mock
        with patch("execution.drivers.desktop.app_actions.open_app", return_value=ActionResult.execution_success(action="open_app", output="Spotify launched")):
            res = open_tool.execute({"target": "spotify"})
            assert res.is_success is True
            assert "spotify" in res.message.lower() or "spotify" in str(res.output).lower()


def test_spotify_open_without_browser_dependencies():
    """Verify Spotify open workflow executes when bs4 is absent."""
    with patch.dict(sys.modules, {"bs4": None}):
        orch = get_orchestrator()
        graph = orch.plan_task_graph("open Spotify")
        assert graph is not None
        assert len(graph.tasks) >= 1

        with patch("execution.drivers.desktop.app_actions.open_app", return_value=ActionResult.execution_success(action="open_app", output="Spotify ready")), \
             patch("execution.verification.spotify.verify_spotify_readiness", return_value=(True, "SPOTIFY_READY", 1234)):
            exec_res = orch.execute_task_graph(graph, timeout=5.0)
            assert exec_res["status"] in ("COMPLETED", "SUCCESS")


# ==============================================================================
# B. Watchdog Separation Tests
# ==============================================================================

def test_conversation_watchdog_does_not_cancel_executing_task():
    """Verify conversation watchdog timeout resets session state without killing background task."""
    scheduler = get_task_scheduler()

    task = Task(
        task_id="task_long_running_1",
        request_id="req_long_running_1",
        command="open Spotify and play songs",
        status=TaskStatus.EXECUTING,
        required_resources=["DESKTOP_INPUT"],
        session_id="test_session"
    )
    with scheduler._tasks_lock:
        scheduler._tasks[task.task_id] = task

    desktop_lock = scheduler.get_resource_lock("DESKTOP_INPUT")
    acquired = desktop_lock.acquire(blocking=True, timeout=1.0)
    assert acquired is True

    session = ConversationSession(session_id="test_session")
    session.state = ConversationSessionState.PROCESSING
    session._active_task_id = task.task_id
    session._active_request_id = task.request_id

    # Watchdog timeout fires in conversation session
    session._on_processing_watchdog_timeout()

    # Session resets to WAITING_FOR_USER, but Task is still EXECUTING
    assert session.state == ConversationSessionState.WAITING_FOR_USER
    assert task.status == TaskStatus.EXECUTING
    assert desktop_lock.locked() is True

    # When task scheduler explicitly cancels the task (e.g. task execution timeout)
    cancelled = scheduler.cancel_task(task.task_id, reason="Task execution timeout")
    assert cancelled is True
    assert task.status == TaskStatus.CANCELLED
    assert desktop_lock.locked() is False


# ==============================================================================
# C. WhatsApp Message Collection Tests
# ==============================================================================

def test_whatsapp_missing_message_creates_typed_pending_interaction():
    """Verify 'Send message to Lingesa' creates a typed pending interaction waiting for MESSAGE_TEXT."""
    orch = get_orchestrator()
    decision = orch.process_turn("Send message to Lingesa")

    assert decision.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED
    assert "Lingesa" in decision.deterministic_response or "message" in decision.deterministic_response.lower()

    pim = get_pending_interaction_manager()
    active = pim.get_active()
    assert active is not None
    assert active.workflow_type == "whatsapp_send"
    assert "message" in active.missing_slots
    assert active.expected_input_types.get("message") == "MESSAGE_TEXT"
    assert active.known_entities.get("contact") == "Lingesa"


def test_speech_gate_accepts_conversational_message_when_pending():
    """Verify IntentionalSpeechGate accepts arbitrary conversational user utterances when collecting message slot."""
    pim = get_pending_interaction_manager()
    pi = PendingInteraction(
        goal_id="goal_wa_1",
        task_id="task_wa_1",
        question="What message should I send to Lingesa?",
        missing_slots=["message"],
        missing_inputs=["message"],
        expected_input_types={"message": "MESSAGE_TEXT"},
        known_entities={"contact": "Lingesa"},
        workflow_type="whatsapp_send",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    gate = IntentionalSpeechGate()

    # Arbitrary / slang utterance
    res = gate.evaluate(
        transcript="Telling he is gay.",
        conversation_state="WAITING_FOR_USER",
    )
    assert res.accepted is True
    assert res.decision == SpeechDecision.ACCEPT

    # Conversational sentence
    res2 = gate.evaluate(
        transcript="I'll reach home in ten minutes.",
        conversation_state="WAITING_FOR_USER",
    )
    assert res2.accepted is True
    assert res2.decision == SpeechDecision.ACCEPT


def test_arbitrary_message_fills_message_slot_and_resumes_same_goal():
    """Verify arbitrary message text fills the MESSAGE_TEXT slot and resumes the same goal."""
    orch = get_orchestrator()

    # Step 1: Initial utterance missing message
    dec1 = orch.process_turn("Send message to Lingesa")
    assert dec1.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED
    goal_id = dec1.target_goal_id
    assert goal_id is not None

    # Step 2: User provides conversational message
    dec2 = orch.process_turn("Telling he is gay.")
    assert dec2.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert dec2.target_goal_id == goal_id
    assert dec2.filled_slots.get("message") == "he is gay." or "he is gay" in dec2.filled_slots.get("message", "")


def test_conversational_prefix_stripped_from_message_text():
    """Verify 'Tell him I will be late' extracts 'I will be late' into message slot."""
    orch = get_orchestrator()
    dec1 = orch.process_turn("Send message to Rahul")
    goal_id = dec1.target_goal_id

    dec2 = orch.process_turn("Tell him I will be late by 15 minutes")
    assert dec2.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert dec2.target_goal_id == goal_id
    assert dec2.filled_slots.get("message") == "I will be late by 15 minutes"


def test_explicit_new_command_supersedes_pending_whatsapp():
    """Verify explicit new command ('Open Spotify and play songs') supersedes pending WhatsApp slot."""
    orch = get_orchestrator()
    dec1 = orch.process_turn("Send message to Rahul")
    assert dec1.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED

    dec2 = orch.process_turn("Open Spotify and play songs")
    assert dec2.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec2.target_goal_id != dec1.target_goal_id
    assert "spotify" in dec2.command.lower()


# ==============================================================================
# D. Short Follow-up & Cancellation Tests
# ==============================================================================

def test_no_response_cancels_pending_interaction_safely():
    """Verify saying 'No.' while waiting for message cancels the pending interaction."""
    orch = get_orchestrator()
    dec1 = orch.process_turn("Send message to Rahul")
    assert dec1.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED
    goal_id = dec1.target_goal_id

    dec2 = orch.process_turn("No.")
    assert dec2.decision_type == OrchestrationDecisionType.CANCEL_TASK
    assert dec2.target_goal_id == goal_id

    pim = get_pending_interaction_manager()
    assert pim.get_active() is None


def test_cancel_word_cancels_pending_interaction_safely():
    """Verify saying 'cancel' / 'never mind' cancels pending interaction."""
    orch = get_orchestrator()
    dec1 = orch.process_turn("Send message to Rahul")
    assert dec1.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED

    dec2 = orch.process_turn("never mind")
    assert dec2.decision_type == OrchestrationDecisionType.CANCEL_TASK


# ==============================================================================
# E. Deterministic Failure Classification Tests
# ==============================================================================

def test_dependency_failure_is_not_routed_to_llm_replan():
    """Verify ModuleNotFoundError / dependency failure is categorized as DEPENDENCY_FAILURE without LLM replan loop."""
    from core.executive_agent import ExecutiveAgent, GoalStatus
    from core.goal import Goal as CoreGoal
    agent = ExecutiveAgent()

    goal = CoreGoal(goal_id="goal_dep_test", goal_text="open Spotify and play dude songs")
    goal.status = GoalStatus.RUNNING

    summary = {
        "error_type": "ModuleNotFoundError: No module named 'bs4'",
        "failure_reason": "No module named 'bs4'",
        "recoverable": False
    }

    # Verify _replan_on_failure rejects or classifies as non-replan without calling LLM
    with patch("core.executive_agent._query_ai_gateway") as mock_ai:
        res = agent._replan_on_failure(goal, summary, {})
        assert res is False
        mock_ai.assert_not_called()
