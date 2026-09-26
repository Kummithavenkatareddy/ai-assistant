"""
Regression Test Suite for Phase 4: Task Lifecycle, Interruption and Resumption.

Validates:
1. wait -> valid continuation -> resume
2. wait -> unrelated command -> new task
3. wait -> cancel -> cancellation
4. wait -> timeout -> ownership released
5. wait -> completion -> ownership released
6. wait -> failure -> ownership released
7. session end -> ownership released
8. new command cannot accidentally fill stale slots
9. multiple sequential tasks do not steal ownership
10. existing Harness behavior remains intact
11. repeated commands ("Open Spotify", "Open browser", "Open Word") while task is waiting.
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from core.goal import Goal, GoalStatus
from core.executive_agent import ExecutiveAgent, get_executive_agent
from core.orchestrator import get_orchestrator, OrchestrationDecisionType, ExecutionRoute
from core.pending_interaction import get_pending_interaction_manager, PendingInteraction
from core.unified_input_pipeline import UnifiedInputPipeline, get_unified_pipeline
from core.harness import get_harness


@pytest.fixture(autouse=True)
def clean_state():
    """Cleans pending interactions and mocks speech/assistant to avoid TTS overhead."""
    pim = get_pending_interaction_manager()
    pim.clear()
    mock_assistant = MagicMock()
    mock_assistant.speech = MagicMock()
    with patch("services.assistant_manager.assistant", mock_assistant):
        yield
    pim.clear()


# ---------------------------------------------------------------------------
# Test 1: wait -> valid continuation -> resume
# ---------------------------------------------------------------------------
def test_wait_valid_continuation_resumes_task():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_wait_resume_1",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        known_entities={"platform": "whatsapp"},
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Rahul", source="VOICE")
    assert dec.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert dec.execution_route == ExecutionRoute.WORKFLOW
    assert dec.target_goal_id == "goal_wait_resume_1"
    assert dec.filled_slots.get("contact") == "Rahul"


# ---------------------------------------------------------------------------
# Test 2: wait -> unrelated command -> new task (pending task preserved)
# ---------------------------------------------------------------------------
def test_wait_unrelated_command_routes_as_new_task():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_wait_unrelated_2",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        known_entities={"platform": "whatsapp"},
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Open Spotify", source="VOICE")
    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert dec.target_goal_id != "goal_wait_unrelated_2"
    assert "contact" not in dec.filled_slots

    # Task is not destroyed or corrupted; remains in background
    assert pim.get_active() is not None
    assert pim.get_active().goal_id == "goal_wait_unrelated_2"


# ---------------------------------------------------------------------------
# Test 3: wait -> cancel -> cancellation
# ---------------------------------------------------------------------------
def test_wait_cancel_releases_ownership():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_wait_cancel_3",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Cancel", source="VOICE")
    assert dec.decision_type == OrchestrationDecisionType.CANCEL_TASK
    assert dec.execution_route == ExecutionRoute.TASK_CONTROL
    assert dec.target_goal_id == "goal_wait_cancel_3"

    # Cancel explicitly clears pending interaction
    pim.cancel(pi.goal_id)
    assert pim.get_active() is None


# ---------------------------------------------------------------------------
# Test 4: wait -> timeout / expiry -> ownership released
# ---------------------------------------------------------------------------
def test_wait_timeout_releases_ownership():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_wait_timeout_4",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact"],
        created_at=time.time() - 400.0,
        expires_at=time.time() - 100.0,
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # Must not be active
    assert pim.get_active() is None

    belongs, filled, reason = orchestrator.evaluate_task_ownership("Rahul", pi)
    assert belongs is False
    assert "EXPIRED" in reason


# ---------------------------------------------------------------------------
# Test 5: wait -> completion -> ownership released
# ---------------------------------------------------------------------------
def test_wait_completion_releases_ownership():
    with patch("threading.Thread"):
        agent = ExecutiveAgent()
    pim = get_pending_interaction_manager()

    goal = Goal(goal_text="send whatsapp message", status=GoalStatus.WAITING_FOR_USER)
    agent.goals[goal.goal_id] = goal

    pi = PendingInteraction(
        goal_id=goal.goal_id,
        original_request=goal.goal_text,
        question="What is the message?",
        missing_slots=["message"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)
    assert pim.get_active() is not None

    # Complete goal
    agent._transition_goal_state(goal, GoalStatus.SUCCEEDED, reason="message sent successfully")
    assert pim.get_active() is None


# ---------------------------------------------------------------------------
# Test 6: wait -> failure -> ownership released
# ---------------------------------------------------------------------------
def test_wait_failure_releases_ownership():
    with patch("threading.Thread"):
        agent = ExecutiveAgent()
    pim = get_pending_interaction_manager()

    goal = Goal(goal_text="send whatsapp message", status=GoalStatus.WAITING_FOR_USER)
    agent.goals[goal.goal_id] = goal

    pi = PendingInteraction(
        goal_id=goal.goal_id,
        original_request=goal.goal_text,
        question="Who to send to?",
        missing_slots=["contact"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)
    assert pim.get_active() is not None

    # Fail goal
    agent._transition_goal_state(goal, GoalStatus.FAILED, reason="contact lookup failed")
    assert pim.get_active() is None


# ---------------------------------------------------------------------------
# Test 7: session end -> ownership released
# ---------------------------------------------------------------------------
def test_session_end_releases_ownership():
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_session_end_7",
        session_id="session_123",
        original_request="send message",
        question="Who?",
        missing_slots=["contact"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)
    assert pim.get_active() is not None

    # Session ends
    pim.on_session_end("session_123")
    assert pim.get_active() is None


# ---------------------------------------------------------------------------
# Test 8: New command cannot accidentally fill stale slots
# ---------------------------------------------------------------------------
def test_new_command_cannot_fill_stale_slots():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_stale_slots_8",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact"],
        known_entities={"platform": "whatsapp"},
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # User says a command with a person-like word
    dec = orchestrator.process_turn("Open Word", source="VOICE")
    assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert "contact" not in dec.filled_slots


# ---------------------------------------------------------------------------
# Test 9: Multiple sequential tasks do not steal ownership
# ---------------------------------------------------------------------------
def test_multiple_sequential_tasks_do_not_steal_ownership():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    # 1. Start WhatsApp task
    pi = PendingInteraction(
        goal_id="goal_seq_9",
        original_request="send message",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # 2. Run task 1: "Open browser"
    dec1 = orchestrator.process_turn("Open browser", source="VOICE")
    assert dec1.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec1.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert pim.get_active().goal_id == "goal_seq_9"

    # 3. Run task 2: "Open Spotify"
    dec2 = orchestrator.process_turn("Open Spotify", source="VOICE")
    assert dec2.decision_type == OrchestrationDecisionType.NEW_TASK
    assert dec2.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert pim.get_active().goal_id == "goal_seq_9"

    # 4. Now user gives the contact slot
    dec3 = orchestrator.process_turn("Rahul", source="VOICE")
    assert dec3.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert dec3.target_goal_id == "goal_seq_9"
    assert dec3.filled_slots.get("contact") == "Rahul"


# ---------------------------------------------------------------------------
# Test 10: Existing Harness behavior remains intact
# ---------------------------------------------------------------------------
def test_existing_harness_behavior_remains_intact():
    harness = get_harness()
    assert harness.can_handle("Open Chrome") is True
    assert harness.can_handle("Open Word") is True
    assert harness.can_handle("Open Spotify") is True

    ctx = harness.context("Open Chrome", source="VOICE")
    intent = harness.intent(ctx)
    plan = harness.plan(intent)
    assert plan["deterministic_response"] == "Chrome opened."


# ---------------------------------------------------------------------------
# Test 11: Repeated Commands ("Open Spotify", "Open browser", "Open Word") While Waiting
# ---------------------------------------------------------------------------
def test_repeated_commands_while_waiting():
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()

    pi = PendingInteraction(
        goal_id="goal_repeated_11",
        original_request="send message",
        question="Who would you like to message?",
        missing_slots=["contact"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    commands = [
        ("Open Spotify", "Spotify opened."),
        ("Open browser", "Chrome opened."),
        ("Open Word", "Word opened."),
    ]

    for cmd, expected_resp in commands:
        dec = orchestrator.process_turn(cmd, source="VOICE")
        assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
        assert dec.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
        assert dec.delegate == "SamHarness"
        assert dec.deterministic_response == expected_resp
        assert "contact" not in dec.filled_slots
        assert pim.get_active().goal_id == "goal_repeated_11"
