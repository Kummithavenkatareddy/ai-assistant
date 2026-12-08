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

from persistence.task_state_store import TaskStateStore
from core.slot_types import SlotType, parse_contact
from interaction.pending.pending_interaction import PendingInteraction
from interaction.routing.task_ownership import get_task_ownership_resolver, OwnershipDecision
from capabilities.whatsapp.tools import WhatsAppSendMessageTool
from capabilities.spotify.matcher import classify_spotify_query, SpotifyQueryType, compute_match_score, parse_query_intent
from capabilities.spotify.verification import verify_spotify_playback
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

    with patch("capabilities.whatsapp.contacts_db.get_db") as mock_get_db:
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
# TEST 4 — Canonical TaskStateStore Successful Late Callback Ownership
# ===========================================================================
def test_whatsapp_successful_late_callback(tmp_path):
    """
    Execution:
      foreground timeout -> detached tail callback ownership handoff -> verified completion
    Expected:
      - Final task status: COMPLETED
      - One winning atomic terminal transition
      - Late stale failure from foreground is rejected
    """
    store = TaskStateStore(db_path=str(tmp_path / "hardening_t4.db"))
    task_id = "task_wa_late_cb_1"
    store.record_task_created(task_id=task_id, workflow_id="whatsapp_send")
    store.start_execution("exec_fg_1", task_id, execution_owner="FOREGROUND")
    assert store.transition_execution_owner(task_id, "FOREGROUND", "DETACHED_TAIL_CALLBACK")

    won_complete, auth_status = store.try_atomic_terminal_transition(
        task_id,
        "COMPLETED",
        execution_owner="DETACHED_TAIL_CALLBACK",
        reason="Verified WhatsApp delivery via tail callback",
    )
    assert won_complete is True
    assert auth_status == "COMPLETED"

    won_stale_fail, auth_status_after = store.try_atomic_terminal_transition(
        task_id,
        "FAILED",
        reason="Stale foreground timeout failure",
    )
    assert won_stale_fail is False
    assert auth_status_after == "COMPLETED"


# ===========================================================================
# TEST 5 — Duplicate Callback
# ===========================================================================
def test_duplicate_callback(tmp_path):
    """
    Send the same completion transition twice.
    Expected:
      - Only one atomic terminal transition wins
    """
    store = TaskStateStore(db_path=str(tmp_path / "hardening_t5.db"))
    task_id = "task_wa_dup_cb_1"
    store.record_task_created(task_id=task_id, workflow_id="whatsapp_send")

    won1, status1 = store.try_atomic_terminal_transition(task_id, "COMPLETED", reason="Callback 1")
    won2, status2 = store.try_atomic_terminal_transition(task_id, "COMPLETED", reason="Callback 2")
    assert won1 is True
    assert status1 == "COMPLETED"
    assert won2 is False
    assert status2 == "COMPLETED"


# ===========================================================================
# TEST 6 — Late Failure After Completion
# ===========================================================================
def test_late_failure_after_completion(tmp_path):
    """
    Task already COMPLETED; stale failure transition is rejected.
    """
    store = TaskStateStore(db_path=str(tmp_path / "hardening_t6.db"))
    task_id = "task_wa_late_fail_1"
    store.record_task_created(task_id=task_id, workflow_id="whatsapp_send")

    won, _ = store.try_atomic_terminal_transition(task_id, "COMPLETED", reason="Initial success")
    assert won is True

    stale_fail_won, final_status = store.try_atomic_terminal_transition(task_id, "FAILED", reason="Stale timeout callback")
    assert stale_fail_won is False
    assert final_status == "COMPLETED"


# ===========================================================================
# TEST 7 — Late Success After Failure
# ===========================================================================
def test_late_success_after_failure(tmp_path):
    """
    Task already FAILED; stale success transition is rejected.
    """
    store = TaskStateStore(db_path=str(tmp_path / "hardening_t7.db"))
    task_id = "task_wa_late_succ_1"
    store.record_task_created(task_id=task_id, workflow_id="whatsapp_send")

    won, _ = store.try_atomic_terminal_transition(task_id, "FAILED", reason="Initial failure")
    assert won is True

    stale_succ_won, final_status = store.try_atomic_terminal_transition(task_id, "COMPLETED", reason="Stale success callback")
    assert stale_succ_won is False
    assert final_status == "FAILED"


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
    with patch("capabilities.spotify.verification.get_spotify_song", return_value="None"):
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
