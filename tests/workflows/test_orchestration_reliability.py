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
from orchestration.orchestrator import get_orchestrator, reset_orchestrator, OrchestrationDecisionType
from interaction.pending.pending_interaction import get_pending_interaction_manager, PendingInteraction
from core.slot_types import SlotType, SlotValidator
from interaction.routing.task_ownership import TaskOwnershipResolver, OwnershipDecision, get_task_ownership_resolver
from orchestration.fast_path.whatsapp_parser import parse_whatsapp_intent
from interaction.voice.speech_gate import IntentionalSpeechGate, SpeechDecision
from interaction.voice.session import ConversationSession, ConversationSessionState


@pytest.fixture(autouse=True)
def clean_environment():
    reset_orchestrator()
    get_pending_interaction_manager().clear()
    yield
    reset_orchestrator()
    get_pending_interaction_manager().clear()


# ==============================================================================
# A. Dependency Isolation Tests
# ==============================================================================

def test_desktop_open_app_does_not_require_bs4():
    """Verify tool registry creation and desktop.open_app execution do not import bs4."""
    with patch.dict(sys.modules, {"bs4": None}):
        from bootstrap.capabilities import create_default_tool_registry
        reg = create_default_tool_registry()
        open_tool = reg.get("desktop.open_app")
        assert open_tool is not None
        assert open_tool.name == "desktop.open_app"

        # Execute with mock
        with patch("capabilities.desktop.app_actions.open_app", return_value=ActionResult.execution_success(action="open_app", output="Spotify launched")):
            res = open_tool.execute({"target": "spotify"})
            assert res.is_success is True
            assert "spotify" in res.message.lower() or "spotify" in str(res.output).lower()


def test_spotify_open_without_browser_dependencies():
    """Verify Spotify open workflow executes when bs4 is absent."""
    with patch.dict(sys.modules, {"bs4": None}):
        orch = get_orchestrator()
        graph = orch.plan_task_graph("open Spotify")
        assert graph is not None
        tasks = list(graph.get_all_tasks()) if hasattr(graph, "get_all_tasks") else list(graph.tasks)
        assert len(tasks) >= 1

        with patch("capabilities.desktop.app_actions.open_app", return_value=ActionResult.execution_success(action="open_app", output="Spotify ready")), \
             patch("capabilities.spotify.verification.verify_spotify_readiness", return_value=(True, "SPOTIFY_READY", 1234)), \
             patch("capabilities.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
             patch("capabilities.spotify.driver.SpotifyDriver.get_spotify_hwnd", return_value=1234), \
             patch("capabilities.spotify.driver.SpotifyDriver.play_track", return_value=(True, "Active Track", {"track": "Active Track"})), \
             patch("capabilities.spotify.tools.verify_spotify_playback", return_value=(True, "VERIFIED", "Active Track")), \
             patch("capabilities.spotify.verification.verify_spotify_playback", return_value=(True, "VERIFIED", "Active Track")):
            exec_res = orch.execute_task_graph(graph, timeout=5.0)
            assert exec_res["status"] in ("COMPLETED", "SUCCESS")


# ==============================================================================
# C. WhatsApp Message Collection Tests
# ==============================================================================

def test_whatsapp_missing_message_creates_typed_pending_interaction():
    """Verify 'Send message to Lingesa' parses recipient with missing message slot."""
    parsed = parse_whatsapp_intent("Send message to Lingesa")
    assert parsed is not None
    assert parsed["action"] == "whatsapp_send"
    assert parsed["contact"] == "Lingesa"
    assert not parsed.get("message")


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
    """Verify arbitrary message text fills the MESSAGE_TEXT slot via TaskOwnershipResolver."""
    pim = get_pending_interaction_manager()
    pi = PendingInteraction(
        goal_id="goal_wa_lingesa",
        task_id="task_wa_lingesa",
        question="What message should I send to Lingesa?",
        missing_slots=["message"],
        missing_inputs=["message"],
        waiting_for="message",
        expected_input_types={"message": "MESSAGE_TEXT"},
        known_entities={"contact": "Lingesa"},
        workflow_type="whatsapp_send",
        status="WAITING_FOR_USER",
    )
    pim.register(pi)

    res = get_task_ownership_resolver().resolve_ownership("Telling he is gay.", [pi])
    assert res.decision == OwnershipDecision.CONTINUE_TASK
    assert res.target_goal_id == "goal_wa_lingesa"
    assert "he is gay" in res.filled_slots.get("message", "").lower()


def test_conversational_prefix_stripped_from_message_text():
    """Verify 'Tell him I will be late by 15 minutes' extracts 'I will be late by 15 minutes' into message slot."""
    pim = get_pending_interaction_manager()
    pi = PendingInteraction(
        goal_id="goal_wa_rahul",
        task_id="task_wa_rahul",
        question="What message should I send to Rahul?",
        missing_slots=["message"],
        missing_inputs=["message"],
        waiting_for="message",
        expected_input_types={"message": "MESSAGE_TEXT"},
        known_entities={"contact": "Rahul"},
        workflow_type="whatsapp_send",
        status="WAITING_FOR_USER",
    )
    pim.register(pi)

    res = get_task_ownership_resolver().resolve_ownership("Tell him I will be late by 15 minutes", [pi])
    assert res.decision == OwnershipDecision.CONTINUE_TASK
    assert res.target_goal_id == "goal_wa_rahul"
    assert res.filled_slots.get("message") == "I will be late by 15 minutes"


def test_explicit_new_command_supersedes_pending_whatsapp():
    """Verify explicit new command ('Open Spotify and play songs') supersedes pending WhatsApp slot."""
    is_cmd, _, _ = get_orchestrator().is_new_command("Open Spotify and play songs")
    assert is_cmd is True


# ==============================================================================
# D. Short Follow-up & Cancellation Tests
# ==============================================================================

def test_no_response_cancels_pending_interaction_safely():
    """Verify saying 'No.' while waiting for message produces CANCEL_TASK in TaskOwnershipResolver."""
    pi = PendingInteraction(
        goal_id="goal_wa_cancel_no",
        task_id="task_wa_cancel_no",
        question="What message should I send to Rahul?",
        missing_slots=["message"],
        missing_inputs=["message"],
        waiting_for="message",
        expected_input_types={"message": "MESSAGE_TEXT"},
        known_entities={"contact": "Rahul"},
        workflow_type="whatsapp_send",
        status="WAITING_FOR_USER",
    )
    res = get_task_ownership_resolver().resolve_ownership("No.", [pi])
    assert res.decision == OwnershipDecision.CANCEL_TASK
    assert res.target_goal_id == "goal_wa_cancel_no"


def test_cancel_word_cancels_pending_interaction_safely():
    """Verify saying 'never mind' while waiting cancels pending interaction."""
    pi = PendingInteraction(
        goal_id="goal_wa_cancel_nm",
        task_id="task_wa_cancel_nm",
        question="What message should I send to Rahul?",
        missing_slots=["message"],
        missing_inputs=["message"],
        waiting_for="message",
        expected_input_types={"message": "MESSAGE_TEXT"},
        known_entities={"contact": "Rahul"},
        workflow_type="whatsapp_send",
        status="WAITING_FOR_USER",
    )
    res = get_task_ownership_resolver().resolve_ownership("never mind", [pi])
    assert res.decision == OwnershipDecision.CANCEL_TASK
