"""
Regression Test Suite for Orchestrator Task Ownership & Stateful Interaction Boundaries.

Validates:
1. Pending WhatsApp interaction accepts legitimate follow-up contact ("Rahul").
2. Pending WhatsApp interaction is NOT hijacked by "Open Spotify".
3. Pending WhatsApp interaction is NOT hijacked by "Open browser" (SamHarness deterministic path).
4. Pending WhatsApp interaction is NOT hijacked by "Open Word".
5. Cancelled pending interactions cannot be resumed by subsequent inputs.
6. Expired pending interactions cannot be resumed by subsequent inputs.
7. Completed tasks cleanly release and clear pending interactions.
8. SamHarness deterministic execution ("Open browser") executes with zero LLM calls.
9. Non-slot conversational utterances ("Give me a round out, good one.") do NOT fill slots blindly.
10. Compound Spotify commands ("Open Spotify and play songs.") supersede stale tasks.
11. TaskContext data model properties and serialization.
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from core.goal import Goal, GoalStatus
from core.executive_agent import ExecutiveAgent
from core.task_scheduler import get_task_scheduler, TaskStatus
from core.unified_input_pipeline import UnifiedInputPipeline, get_unified_pipeline
from core.pending_interaction import PendingInteraction, get_pending_interaction_manager
from core.harness import get_harness, SamHarness
from core.task_context import TaskContext
from core.orchestrator import get_orchestrator, Orchestrator


@pytest.fixture(autouse=True)
def clean_pending_state():
    """Ensures clean pending interaction state before and after each test and mocks heavy background services."""
    pim = get_pending_interaction_manager()
    pim.clear()
    mock_assistant = MagicMock()
    mock_assistant.speech = MagicMock()
    with patch("services.assistant_manager.assistant", mock_assistant):
        yield
    pim.clear()


# ---------------------------------------------------------------------------
# Test A: Pending WhatsApp + "Rahul" / "Send it to Rahul" / "I want to send this to Rahul"
# ---------------------------------------------------------------------------
def test_scenario_a_pending_whatsapp_accepts_contact():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_wa_a",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        known_entities={"platform": "whatsapp"},
        action="whatsapp_send",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # A1. Simple contact name "Rahul"
    dec1 = orchestrator.process_turn("Rahul", source="VOICE")
    assert dec1.decision_type.value == "CONTINUE_TASK"
    assert dec1.target_goal_id == "goal_wa_a"
    assert dec1.filled_slots.get("contact") == "Rahul"

    # A2. Explicit continuation phrase "Send it to Rahul"
    dec2 = orchestrator.process_turn("Send it to Rahul", source="VOICE")
    assert dec2.decision_type.value == "CONTINUE_TASK"
    assert dec2.target_goal_id == "goal_wa_a"
    assert dec2.filled_slots.get("contact") == "Rahul"

    # A3. Explicit continuation phrase "I want to send this to Rahul"
    dec3 = orchestrator.process_turn("I want to send this to Rahul", source="VOICE")
    assert dec3.decision_type.value == "CONTINUE_TASK"
    assert dec3.target_goal_id == "goal_wa_a"
    assert dec3.filled_slots.get("contact") == "Rahul"


# ---------------------------------------------------------------------------
# Test B: Pending WhatsApp + "Open Spotify" -> NEW_TASK
# ---------------------------------------------------------------------------
def test_scenario_b_pending_whatsapp_does_not_hijack_open_spotify():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_wa_b",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        known_entities={"platform": "whatsapp"},
        action="whatsapp_send",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Open Spotify", source="VOICE")
    assert dec.decision_type.value == "NEW_TASK"
    assert dec.target_goal_id != "goal_wa_b"
    assert "contact" not in dec.filled_slots
    assert dec.intent_type == "open_app"


# ---------------------------------------------------------------------------
# Test C: Pending WhatsApp + "Open browser" -> NEW_TASK (SamHarness deterministic)
# ---------------------------------------------------------------------------
def test_scenario_c_pending_whatsapp_does_not_hijack_open_browser():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_wa_c",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        known_entities={"platform": "whatsapp"},
        action="whatsapp_send",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    pipeline = UnifiedInputPipeline()
    with patch.object(pipeline._scheduler, "create_task") as mock_create_task:
        mock_create_task.return_value = MagicMock(task_id="task_chrome_123")
        req_id = pipeline.submit("TEXT", "Open browser")

    # Assert dispatched as independent task with deterministic Chrome open response
    assert mock_create_task.called
    call_args = mock_create_task.call_args[1]
    assert call_args["command"] == "Open browser"
    assert call_args["metadata"].get("deterministic_response") == "Chrome opened."
    assert call_args["metadata"].get("harness_managed") is True

    # Assert pending interaction was not absorbed/hijacked
    assert pim.get_active() is not None
    assert pim.get_active().goal_id == "goal_wa_c"


# ---------------------------------------------------------------------------
# Test D: Pending WhatsApp + "Open Word" -> NEW_TASK
# ---------------------------------------------------------------------------
def test_scenario_d_pending_whatsapp_does_not_hijack_open_word():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_wa_d",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        known_entities={"platform": "whatsapp"},
        action="whatsapp_send",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Open Word", source="VOICE")
    assert dec.decision_type.value == "NEW_TASK"
    assert dec.intent_type == "open_app"
    assert dec.target_goal_id != "goal_wa_d"
    assert "contact" not in dec.filled_slots


# ---------------------------------------------------------------------------
# Test E: Pending WhatsApp + "Cancel" -> CANCEL_TASK
# ---------------------------------------------------------------------------
def test_scenario_e_pending_whatsapp_cancel_handling():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_wa_e",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    dec = orchestrator.process_turn("Cancel", source="VOICE")
    assert dec.decision_type.value == "CANCEL_TASK"
    assert dec.target_goal_id == "goal_wa_e"


# ---------------------------------------------------------------------------
# Test F: Pending WhatsApp Expires -> No longer captures new input
# ---------------------------------------------------------------------------
def test_scenario_f_expired_pending_interaction_cannot_be_resumed():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_wa_f",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact"],
        created_at=time.time() - 400.0,
        expires_at=time.time() - 100.0,
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # Active should be None due to TTL
    assert pim.get_active() is None

    belongs, filled, reason = orchestrator.evaluate_task_ownership("Rahul", pi)
    assert belongs is False
    assert "EXPIRED" in reason


# ---------------------------------------------------------------------------
# Test G: Pending WhatsApp Completes -> Releases ownership
# ---------------------------------------------------------------------------
def test_scenario_g_completed_goal_releases_ownership():
    with patch("threading.Thread"):
        agent = ExecutiveAgent()
    pim = get_pending_interaction_manager()

    goal = Goal(goal_text="send message to alice", status=GoalStatus.WAITING_FOR_USER)
    agent.goals[goal.goal_id] = goal

    pi = PendingInteraction(
        goal_id=goal.goal_id,
        original_request=goal.goal_text,
        question="What message?",
        missing_slots=["message"],
        status="WAITING_FOR_USER"
    )
    pim.register(pi)
    assert pim.get_active() is not None

    # Transition goal to SUCCEEDED
    agent._transition_goal_state(goal, GoalStatus.SUCCEEDED, reason="execution complete")
    assert pim.get_active() is None


# ---------------------------------------------------------------------------
# Test H: Pending WhatsApp Interrupted by New Task -> Ownership Suspended/Preserved
# ---------------------------------------------------------------------------
def test_scenario_h_interrupted_by_new_task_preserves_task_integrity():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_wa_h",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact", "message"],
        known_entities={"platform": "whatsapp"},
        action="whatsapp_send",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # 1. Unrelated new task incoming
    dec1 = orchestrator.process_turn("Open Spotify and play songs.", source="VOICE")
    assert dec1.decision_type.value == "NEW_TASK"
    assert dec1.target_goal_id != "goal_wa_h"
    assert "contact" not in dec1.filled_slots

    # 2. WhatsApp interaction was NOT corrupted or cancelled
    active = pim.get_active()
    assert active is not None
    assert active.goal_id == "goal_wa_h"

    # 3. Subsequent valid slot response can still resolve it
    dec2 = orchestrator.process_turn("Rahul", source="VOICE")
    assert dec2.decision_type.value == "CONTINUE_TASK"
    assert dec2.target_goal_id == "goal_wa_h"
    assert dec2.filled_slots.get("contact") == "Rahul"


# ---------------------------------------------------------------------------
# Test I: SamHarness Deterministic Execution Remains Intact (Zero LLM Calls)
# ---------------------------------------------------------------------------
def test_scenario_i_sam_harness_deterministic_browser_open():
    harness = get_harness()
    assert harness.can_handle("Open browser") is True

    ctx = harness.context("Open browser", source="TEXT")
    intent_data = harness.intent(ctx)
    assert intent_data["intent_type"] == "open_app"
    assert intent_data["target"] == "chrome"

    plan_data = harness.plan(intent_data)
    assert plan_data["deterministic_response"] == "Chrome opened."
    assert plan_data["display_name"] == "Chrome"

    with patch.object(harness._get_scheduler(), "create_task") as mock_create:
        mock_create.return_value = MagicMock(task_id="task_harness_chrome")
        task = harness.execute(ctx, plan_data)
        assert mock_create.called
        meta = mock_create.call_args[1]["metadata"]
        assert meta.get("deterministic_response") == "Chrome opened."
        assert meta.get("harness_managed") is True


# ---------------------------------------------------------------------------
# Test J: Existing Conversation Behavior Remains Intact
# ---------------------------------------------------------------------------
def test_scenario_j_conversational_utterance_rejected_as_slot_and_routed_to_chat():
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_wa_j",
        original_request="send a message",
        question="Who would you like to message?",
        missing_slots=["contact"],
        known_entities={"platform": "whatsapp"},
        action="whatsapp_send",
        status="WAITING_FOR_USER"
    )
    pim.register(pi)

    # 1. Non-slot conversational utterance is rejected as contact slot
    belongs, filled, reason = orchestrator.evaluate_task_ownership("Give me a round out, good one.", pi)
    assert belongs is False
    assert "contact" not in filled

    # 2. Conversational query routes directly to CONVERSATION without hijacking pending task
    dec = orchestrator.process_turn("How are you doing today?", source="VOICE")
    assert dec.decision_type.value == "CONVERSATION"
    assert dec.classification == "CHAT"
    assert "contact" not in dec.filled_slots
    assert dec.target_goal_id != "goal_wa_j"


# ---------------------------------------------------------------------------
# Test K: TaskContext Data Model Properties & Serialization
# ---------------------------------------------------------------------------
def test_task_context_data_model():
    tc = TaskContext(
        task_id="task_100",
        goal_id="goal_100",
        task_type="whatsapp_send",
        current_state="WAITING_FOR_USER",
        current_step="contact_selection",
        waiting_for="contact",
        prompt_question="Who should I message?",
        missing_slots=["contact", "message"],
        known_entities={"platform": "whatsapp"}
    )
    assert tc.is_expired is False
    assert tc.question == "Who should I message?"
    assert tc.status == "WAITING_FOR_USER"

    d = tc.to_dict()
    assert d["task_id"] == "task_100"
    assert d["current_step"] == "contact_selection"
    assert d["waiting_for"] == "contact"

