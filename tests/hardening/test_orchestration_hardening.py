"""
Dedicated test suite for SAM Orchestration Hardening:
1. WhatsApp ambiguity (ambiguous contact detection, no message sent, asks user)
2. WhatsApp contact selection (expected_slot = CONTACT, input "suhas naik" fills CONTACT not MESSAGE_TEXT)
3. WhatsApp message slot (expected_slot = MESSAGE_TEXT, input "good night" fills message)
4. WhatsApp successful late callback (foreground timeout -> detached callback -> message verified -> COMPLETED, no stale failure)
5. Duplicate callback (duplicate callback -> 1 terminal transition, 1 response)
6. Late failure after completion (COMPLETED -> stale failure rejected -> remains COMPLETED)
7. Late success after failure (FAILED -> stale success rejected -> remains FAILED without explicit recovery)
8. Spotify generic ("play songs" -> NOT literal search for "songs")
9. Spotify specific ("play bagundu po" -> specific search preserved)
10. Spotify verification failure (playback None -> task not successful)
11. Episodic memory malformed output (malformed/empty LLM JSON -> graceful failure, primary task unaffected)
"""

import pytest
import time
from unittest.mock import patch, MagicMock

from core.goal import Goal, GoalStatus
from core.task_state_store import get_task_state_store
from core.executive_agent import ExecutiveAgent, get_executive_agent
from core.slot_types import SlotType, parse_contact
from core.pending_interaction import PendingInteraction
from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
from execution.adapters.whatsapp import WhatsAppSendMessageTool
from execution.drivers.spotify.matcher import classify_spotify_query, SpotifyQueryType, compute_match_score, parse_query_intent
from execution.verification.spotify import verify_spotify_playback
from memory.episodic_memory import safe_parse_json_dict, EpisodicMemoryManager
from contracts.action_result import ActionResult


# ===========================================================================
# TEST 1 — WhatsApp Ambiguity
# ===========================================================================
def test_whatsapp_ambiguity():
    """
    Input: "send message to suhas saying good night"
    Expected:
      - 2 matching contacts detected
      - No message sent yet
      - System asks which contact (AMBIGUOUS_CONTACT status / question)
    """
    tool = WhatsAppSendMessageTool()
    
    # Mock resolve_recipient to return AMBIGUOUS_CONTACT
    mock_resolved = MagicMock()
    mock_resolved.status = "AMBIGUOUS_CONTACT"
    mock_resolved.candidates = ["Suhas Naik", "Suhas 🧑‍🎓"]
    mock_resolved.clarification_question = "I found 2 contacts matching 'suhas': 1. Suhas Naik, 2. Suhas 🧑‍🎓. Which one?"

    with patch.object(tool._automation, "resolve_recipient", return_value=mock_resolved), \
         patch.object(tool._automation, "send_message") as mock_send:
        
        result = tool.execute({
            "contact_name": "suhas",
            "message": "good night",
        })

        assert result.success is False
        assert result.error_type == "AMBIGUOUS_CONTACT" or result.status == "AMBIGUOUS_CONTACT"
        assert len(result.data.get("candidates", [])) == 2
        assert "Which one" in result.message or "Suhas" in result.message
        # Verify no message was actually sent
        mock_send.assert_not_called()


# ===========================================================================
# TEST 2 — WhatsApp Contact Selection
# ===========================================================================
def test_whatsapp_contact_selection():
    """
    Previous pending state: expected_slot = CONTACT
    Input: "suhas naik"
    Expected:
      - contact = Suhas Naik
      - NOT: message = "suhas naik"
    """
    pi = PendingInteraction(
        goal_id="goal_contact_sel",
        task_id="task_contact_sel",
        question="Who should I send the good night message to?",
        prompt_question="Who should I send the good night message to?",
        missing_slots=["contact"],
        known_entities={"message": "good night"},
        workflow_type="whatsapp",
        action="whatsapp_send",
        current_state="WAITING_FOR_CONTACT",
        waiting_for="contact",
        status="WAITING_FOR_USER",
        session_id="default_session",
        question_type="CLARIFICATION",
        candidates=[],
    )
    resolver = get_task_ownership_resolver()

    with patch("execution.drivers.whatsapp.contacts_db.get_db") as mock_get_db:
        mock_db = MagicMock()
        mock_cand = MagicMock()
        mock_cand.name = "Suhas Naik"
        mock_cand.recipient_type = "PERSON"
        mock_db.get_by_name.return_value = mock_cand
        mock_db.find_candidates.return_value = [mock_cand]
        mock_get_db.return_value = mock_db

        result = resolver.resolve_ownership("suhas naik", [pi])
        assert result.decision == OwnershipDecision.CONTINUE_TASK
        assert result.filled_slots.get("contact") == "Suhas Naik"
        assert result.filled_slots.get("message") is None or result.filled_slots.get("message") != "suhas naik"


# ===========================================================================
# TEST 3 — WhatsApp Message Slot
# ===========================================================================
def test_whatsapp_message_slot():
    """
    Previous pending state: expected_slot = MESSAGE_TEXT
    Input: "good night"
    Expected:
      - message = "good night"
    """
    pi = PendingInteraction(
        goal_id="goal_msg_sel",
        task_id="task_msg_sel",
        question="What message should I send to Suhas Naik?",
        prompt_question="What message should I send to Suhas Naik?",
        missing_slots=["message"],
        known_entities={"contact": "Suhas Naik"},
        workflow_type="whatsapp",
        action="whatsapp_send",
        current_state="WAITING_FOR_MESSAGE",
        waiting_for="message",
        status="WAITING_FOR_USER",
        session_id="default_session",
        question_type="CLARIFICATION",
        candidates=[],
    )
    resolver = get_task_ownership_resolver()
    result = resolver.resolve_ownership("good night", [pi])
    assert result.decision == OwnershipDecision.CONTINUE_TASK
    assert result.filled_slots.get("message") == "good night"


# ===========================================================================
# TEST 4 — WhatsApp Successful Late Callback
# ===========================================================================
def test_whatsapp_successful_late_callback():
    """
    Execution:
      foreground timeout
          ↓
      detached callback
          ↓
      message verified
    Expected:
      - Final goal state: COMPLETED
      - One user-facing success result
      - NO stale failure response
    """
    agent = ExecutiveAgent()
    goal = Goal(goal_text="send message to Suhas Naik saying good night")
    agent.goals[goal.goal_id] = goal

    # Hand off to detached tail callback
    agent._transition_goal_state(goal, GoalStatus.ACTION_IN_PROGRESS, reason="Foreground timeout handoff")
    goal.execution_owner = "DETACHED_TAIL_CALLBACK"
    assert goal.execution_owner == "DETACHED_TAIL_CALLBACK"
    assert goal.status == "ACTION_IN_PROGRESS"

    # Simulate tail callback verifying delivery
    emitted_tts = []
    
    # Detached completion transition
    transitioned = agent._transition_goal_state(
        goal,
        GoalStatus.COMPLETED,
        reason="Verified WhatsApp delivery via tail callback"
    )
    assert transitioned is True
    assert goal.status == "COMPLETED"

    # Check atomic terminal report flag
    with goal.lock:
        if not goal.terminal_reported:
            goal.terminal_reported = True
            emitted_tts.append("I've sent your WhatsApp message to Suhas Naik.")

    assert len(emitted_tts) == 1
    assert "sent" in emitted_tts[0].lower()

    # Late stale failure attempt from old foreground path
    stale_trans = agent._transition_goal_state(
        goal,
        GoalStatus.FAILED,
        reason="Stale foreground timeout failure"
    )
    assert stale_trans is False  # Cannot transition COMPLETED -> FAILED
    assert goal.status == "COMPLETED"

    # Even if foreground attempts to speak, terminal_reported prevents it
    with goal.lock:
        if not goal.terminal_reported:
            emitted_tts.append("Sorry, the action failed: timed out.")

    # Emitted TTS must remain strictly 1 (no stale failure spoken)
    assert len(emitted_tts) == 1


# ===========================================================================
# TEST 5 — Duplicate Callback
# ===========================================================================
def test_duplicate_callback():
    """
    Send the same completion callback twice.
    Expected:
      - Only one terminal transition
      - Only one user-facing completion
    """
    agent = ExecutiveAgent()
    goal = Goal(goal_text="send message to Suhas Naik")
    agent.goals[goal.goal_id] = goal
    goal.status = "RUNNING"

    emitted_responses = []

    def handle_completion_callback():
        trans = agent._transition_goal_state(goal, GoalStatus.COMPLETED, reason="Callback")
        if trans:
            with goal.lock:
                if not goal.terminal_reported:
                    goal.terminal_reported = True
                    emitted_responses.append("Message delivered successfully.")

    # First callback
    handle_completion_callback()
    assert goal.status == "COMPLETED"
    assert len(emitted_responses) == 1

    # Second (duplicate) callback
    handle_completion_callback()
    assert goal.status == "COMPLETED"
    # Should still only be 1 user response
    assert len(emitted_responses) == 1


# ===========================================================================
# TEST 6 — Late Failure After Completion
# ===========================================================================
def test_late_failure_after_completion():
    """
    Task already COMPLETED.
    Send stale failure event.
    Expected:
      - Task remains COMPLETED
      - No failure response
    """
    agent = ExecutiveAgent()
    goal = Goal(goal_text="whatsapp message")
    agent.goals[goal.goal_id] = goal
    agent._transition_goal_state(goal, GoalStatus.COMPLETED, reason="Initial success")
    goal.terminal_reported = True

    # Send stale failure
    trans = agent._transition_goal_state(goal, GoalStatus.FAILED, reason="Stale timeout callback")
    assert trans is False
    assert goal.status == "COMPLETED"


# ===========================================================================
# TEST 7 — Late Success After Failure
# ===========================================================================
def test_late_success_after_failure():
    """
    Task already FAILED.
    Send stale success event.
    Expected:
      - Task remains FAILED (must not silently resurrect without explicit recovery)
    """
    agent = ExecutiveAgent()
    goal = Goal(goal_text="whatsapp message")
    agent.goals[goal.goal_id] = goal
    agent._transition_goal_state(goal, GoalStatus.FAILED, reason="Initial failure")

    # Send stale success without explicit recovery
    trans = agent._transition_goal_state(goal, GoalStatus.COMPLETED, reason="Stale success callback")
    assert trans is False
    assert goal.status == "FAILED"


# ===========================================================================
# TEST 8 — Spotify Generic
# ===========================================================================
def test_spotify_generic():
    """
    Input: "play songs"
    Expected:
      - NOT literal track search for "songs"
      - Query classified as GENERIC_MUSIC_REQUEST
      - Score for literal track titled "Songs" is penalized (0.1)
    """
    query = "play songs"
    q_type = classify_spotify_query(query)
    assert q_type == SpotifyQueryType.GENERIC_MUSIC_REQUEST

    intent = parse_query_intent("songs")
    assert intent["query_type"] == SpotifyQueryType.GENERIC_MUSIC_REQUEST.value

    # compute_match_score should reject / heavily penalize matching "Songs" as track title
    score = compute_match_score(candidate_title="Songs", query="songs")
    assert score <= 0.1


# ===========================================================================
# TEST 9 — Spotify Specific
# ===========================================================================
def test_spotify_specific():
    """
    Input: "play bagundu po"
    Expected:
      - Specific search/playback behavior remains functional (SPECIFIC_TRACK_QUERY)
      - Non-zero match score for the actual track
    """
    query = "play bagundu po"
    q_type = classify_spotify_query(query)
    assert q_type == SpotifyQueryType.SPECIFIC_TRACK_QUERY

    intent = parse_query_intent("bagundu po")
    assert intent["query_type"] == SpotifyQueryType.SPECIFIC_TRACK_QUERY.value

    score = compute_match_score(candidate_title="Bagundu Po", query="bagundu po")
    assert score > 0.8


# ===========================================================================
# TEST 10 — Spotify Verification Failure
# ===========================================================================
def test_spotify_verification_failure():
    """
    If playback state is None:
    Expected:
      - Verification fails (False)
      - Task does NOT become successful
    """
    with patch("execution.verification.spotify.get_spotify_song", return_value="None"):
        is_verified, status_reason, playing = verify_spotify_playback(expected_track="Songs", timeout=0.1)
        assert is_verified is False
        assert status_reason == "UNAVAILABLE"
        assert playing is None


# ===========================================================================
# TEST 11 — Episodic Memory Malformed Output
# ===========================================================================
def test_episodic_memory_malformed_output():
    """
    Provide invalid/empty model output.
    Expected:
      - Memory operation fails gracefully without crashing
      - safe_parse_json_dict returns None without throwing JSONDecodeError
      - Primary automation task remains unaffected
    """
    # 1. Empty string
    assert safe_parse_json_dict("") is None
    assert safe_parse_json_dict(None) is None

    # 2. Malformed JSON
    assert safe_parse_json_dict("This is not JSON at all: {foo: bar}") is None

    # 3. Markdown wrapped JSON
    valid_wrapped = "```json\n{\"summary\": \"Task finished\", \"outcome\": \"success\"}\n```"
    parsed = safe_parse_json_dict(valid_wrapped)
    assert isinstance(parsed, dict)
    assert parsed.get("summary") == "Task finished"
    assert parsed.get("outcome") == "success"

    # 4. EpisodicMemoryManager resilience to model error
    mgr = EpisodicMemoryManager()
    with patch("services.proactive_suggestion_engine.ask_ai_general", side_effect=Exception("Model unavailable / timeout")):
        # Explicit memory creation must fail gracefully without throwing
        msg = mgr.remember_explicitly("User requested songs on Spotify", conversation_history=[])
        assert isinstance(msg, str)

    with patch("services.proactive_suggestion_engine.ask_ai_general", return_value="Invalid non-json model response"):
        msg = mgr.remember_explicitly("User requested songs on Spotify", conversation_history=[])
        assert isinstance(msg, str)
