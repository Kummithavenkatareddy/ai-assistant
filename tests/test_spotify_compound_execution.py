"""
Regression tests for compound Spotify execution and Activity Console user-facing stream.

Verifies:
1. FastRouter preserves compound Spotify commands ("open spotify and play dude songs")
   and does NOT reduce them to a single open_app("spotify") step.
2. RuleEngine routes Spotify search and play to spotify_* actions, never hijacking to Google search.
3. WorkflowPlanner builds static dependency graph for Spotify steps.
4. ActionExecutor enforces atomic failure: if search or play fails, entire sequence fails.
5. ConversationManager explicitly reports failure and never falsely claims "Opened Spotify".
6. ActivityLogWidget & UIEventBridge filter out low-level diagnostics and format clean conversation.
"""

import os
import sys
import pytest
from unittest.mock import MagicMock, patch

from core.fast_router import fast_classify_intent
from brain.rule_engine import RuleEngine
from core.workflow_planner import build_workflow
from services.action_executor import ActionExecutor
from core.conversation_manager import ConversationManager
from ui.widgets.activity_log import ActivityLogWidget


# ---------------------------------------------------------------------------
# Part 1: FastRouter Spotify Tests
# ---------------------------------------------------------------------------

def test_fast_router_single_open_spotify():
    """Verify single app launch command only returns open_app."""
    res = fast_classify_intent("open spotify")
    assert res["classification"] == "ACTION"
    assert res["intent_type"] == "open_app"
    assert len(res["plan"]) == 1
    assert res["plan"][0]["action"] == "open_app"
    assert res["plan"][0]["target"] == "spotify"


def test_fast_router_compound_open_and_play():
    """
    Verify 'open spotify and play dude songs' is NOT reduced to single open_app,
    but instead produces a 3-step compound plan (open -> search -> play).
    """
    res = fast_classify_intent("open spotify and play dude songs")
    assert res["classification"] == "ACTION"
    assert res["intent_type"] == "spotify_compound_play"
    assert len(res["plan"]) == 3
    assert res["plan"][0]["action"] == "open_app"
    assert res["plan"][0]["target"] == "spotify"
    assert res["plan"][1]["action"] == "spotify_search"
    assert res["plan"][1]["query"] == "dude songs"
    assert res["plan"][2]["action"] == "spotify_play"
    assert res["plan"][2]["query"] == "dude songs"


def test_fast_router_play_dude_songs_on_spotify():
    """Verify 'play dude songs on spotify' routes to 3-step Spotify plan."""
    res = fast_classify_intent("play dude songs on spotify")
    assert res["classification"] == "ACTION"
    assert res["intent_type"] == "spotify_compound_play"
    assert len(res["plan"]) == 3
    assert res["plan"][1]["query"] == "dude songs"


def test_fast_router_play_dude_songs():
    """Verify general music playback 'play dude songs' routes to Spotify."""
    res = fast_classify_intent("play dude songs")
    assert res["classification"] == "ACTION"
    assert res["intent_type"] == "spotify_compound_play"
    assert len(res["plan"]) == 3
    assert res["plan"][1]["query"] == "dude songs"


def test_fast_router_play_first_result():
    """Verify 'play the first result' routes to spotify_play."""
    res = fast_classify_intent("play the first result")
    assert res["classification"] == "ACTION"
    assert res["intent_type"] == "spotify_play"
    assert res["plan"][0]["action"] == "spotify_play"


# ---------------------------------------------------------------------------
# Part 2: RuleEngine Routing Tests
# ---------------------------------------------------------------------------

def test_rule_engine_spotify_search_not_hijacked_by_google():
    """Verify 'search for dude songs on spotify' routes to spotify_search, NOT Google."""
    engine = RuleEngine()
    result = engine.match("search for dude songs on spotify")
    assert result is not None
    assert result.action == "spotify_search"
    assert "dude songs" in result.parameters.get("query", "")
    assert result.parameters.get("engine") != "google"


def test_rule_engine_play_on_spotify():
    """Verify 'play dude songs on spotify' matches spotify_play rule."""
    engine = RuleEngine()
    result = engine.match("play dude songs on spotify")
    assert result is not None
    assert result.action == "spotify_play"
    assert result.parameters.get("query") == "dude songs"


def test_rule_engine_play_the_first_result():
    """Verify 'play the first result' matches spotify_play rule."""
    engine = RuleEngine()
    result = engine.match("play the first result")
    assert result is not None
    assert result.action == "spotify_play"


# ---------------------------------------------------------------------------
# Part 3: WorkflowPlanner Static Dependency Tests
# ---------------------------------------------------------------------------

def test_workflow_planner_spotify_dependencies():
    """
    Verify WorkflowPlanner produces static dependencies for compound Spotify steps.
    """
    workflow = build_workflow("open spotify and play dude songs")
    assert len(workflow) >= 2
    step1 = workflow[0]
    step2 = workflow[1]
    assert step1["type"] == "OPEN_APP"
    # Step 2 (SPOTIFY_PLAY) must depend on Step 1 (OPEN_APP:spotify)
    assert step1["step_id"] in step2["depends_on"]


# ---------------------------------------------------------------------------
# Part 4: ActionExecutor Atomic Failure & Sequential Execution Tests
# ---------------------------------------------------------------------------

def test_spotify_search_failure_fails_entire_task():
    """
    Verify that if Spotify search fails during sequential execution,
    the subsequent play step is aborted, and the overall result is failure.
    """
    mock_speech = MagicMock()
    executor = ActionExecutor(speech_service=mock_speech)

    plan = [
        {"action": "open_app", "target": "spotify"},
        {"action": "spotify_search", "query": "", "target": "spotify"},  # empty query triggers error
        {"action": "spotify_play", "query": "dude songs", "target": "spotify"}
    ]

    with patch.object(executor.app_intelligence, "resolve_and_launch", return_value=True):
        res = executor.execute(plan, raw_text="open spotify and play dude songs")
        assert res.success is False
        assert "Spotify search query was empty" in res.failure_reason


def test_spotify_playback_failure_fails_entire_task():
    """
    Verify that if search succeeds but playback raises exception,
    the overall result is marked as failure.
    """
    mock_speech = MagicMock()
    executor = ActionExecutor(speech_service=mock_speech)

    plan = [
        {"action": "open_app", "target": "spotify"},
        {"action": "spotify_search", "query": "dude songs", "target": "spotify"},
        {"action": "spotify_play", "query": "dude songs", "target": "spotify"}
    ]

    with patch.object(executor.app_intelligence, "resolve_and_launch", return_value=True), \
         patch.object(executor, "_execute_spotify_search", return_value="success"), \
         patch.object(executor, "_execute_spotify_play", side_effect=RuntimeError("Audio output busy")):
        res = executor.execute(plan, raw_text="open spotify and play dude songs")
        assert res.success is False
        assert "Audio output busy" in res.failure_reason


# ---------------------------------------------------------------------------
# Part 5: ConversationManager Outcome Reporting Tests
# ---------------------------------------------------------------------------

def test_conversation_manager_spotify_failure_response():
    """
    Verify that if Spotify playback fails, Sam never reports 'Opened Spotify'
    and instead reports playback failure.
    """
    cm = ConversationManager()
    exec_results = [
        {"action": "open_app", "success": True, "verification": "Opened Spotify."},
        {"action": "spotify_search", "success": False, "failure_reason": "Device offline"}
    ]

    spoken = cm.generate_execution_response(
        original_command="open spotify and play dude songs",
        execution_results=exec_results,
        goal_status="FAILED"
    )

    assert "Device offline" in spoken or "couldn't play" in spoken.lower()
    assert "opened spotify" not in spoken.lower()


def test_conversation_manager_spotify_success_response():
    """
    Verify that successful Spotify playback results in explicit 'Playing {query} on Spotify.'
    """
    cm = ConversationManager()
    exec_results = [
        {"action": "open_app", "success": True},
        {"action": "spotify_search", "success": True, "query": "dude songs"},
        {"action": "spotify_play", "success": True, "query": "dude songs"}
    ]

    spoken = cm.generate_execution_response(
        original_command="open spotify and play dude songs",
        execution_results=exec_results,
        goal_status="COMPLETED"
    )

    assert spoken == "Playing dude songs on Spotify."


# ---------------------------------------------------------------------------
# Part 6: Activity Console User View & Diagnostic Filtering Tests
# ---------------------------------------------------------------------------

def test_activity_console_clean_view():
    """
    Verifies ActivityLogWidget displays clean user/sam messages and execution milestones,
    while completely filtering out low-level developer telemetry (AUDIO, VAD, STATE, TTS).
    """
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)

    widget = ActivityLogWidget()

    # 1. User and Sam conversational events must appear
    widget.handle_user_event({"type": "USER_MESSAGE", "content": "open spotify and play dude songs"})
    widget.handle_user_event({"type": "SAM_RESPONSE", "content": "Playing dude songs on Spotify."})

    # 2. Execution milestones must appear
    widget.handle_user_event({"type": "TASK_STARTED", "content": "spotify_play"})
    widget.handle_user_event({"type": "TASK_COMPLETED", "content": "spotify_play"})

    html = widget.console.toHtml()
    assert "YOU:" in html
    assert "open spotify and play dude songs" in html
    assert "SAM:" in html
    assert "Playing dude songs on Spotify." in html
    assert "Completed: spotify_play" in html

    # 3. Low-level developer logs must be SILENTLY DROPPED
    widget.append_log("[AUDIO] Audio frame received 48kHz", level="AUDIO")
    widget.append_log("[VAD] Speech frame 120ms detected", level="VAD")
    widget.append_log("[STATE] Transition to LISTENING", level="STATE")
    widget.append_log("[TTS] Drain buffer chunk 1024 bytes", level="TTS")
    widget.append_log("[LATENCY] Speech-to-text latency 234ms", level="LATENCY")

    updated_html = widget.console.toHtml()
    assert "48kHz" not in updated_html
    assert "Speech frame" not in updated_html
    assert "Transition to LISTENING" not in updated_html
    assert "Drain buffer" not in updated_html
    assert "Speech-to-text latency" not in updated_html


def test_activity_log_deduplication():
    """Verify rapid identical messages within 1s do not produce duplicates."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)

    widget = ActivityLogWidget()
    widget.append_user_message("hello sam")
    widget.append_user_message("hello sam")  # duplicate within 1s
    widget.append_sam_response("Hello!")
    widget.append_sam_response("Hello!")  # duplicate within 1s

    html = widget.console.toHtml()
    assert html.count("hello sam") == 1
    assert html.count("Hello!") == 1


def test_ui_controller_relays_user_events():
    """Verify UIController relays USER_EVENT through sig_user_event."""
    from ui.controllers.ui_controller import UIController
    from ui.events.event_bus import get_ui_event_bus

    ctrl = UIController()
    received_events = []
    ctrl.sig_user_event.connect(lambda d: received_events.append(d))

    bus = get_ui_event_bus()
    bus.publish("USER_EVENT", {"type": "SAM_RESPONSE", "content": "Hello Reddy!"})
    bus.publish("assistant_response", {"role": "sam", "content": "Direct reply"})

    assert len(received_events) == 2
    assert received_events[0]["content"] == "Hello Reddy!"
    assert received_events[1]["content"] == "Direct reply"


def test_speak_emits_sam_response_user_event():
    """Verify that speech.speak(text) emits SAM_RESPONSE to UserEventStream."""
    from speech.speak import speak
    from core.event_bus import get_event_bus

    captured = []
    def on_user_event(etype, data):
        if etype == "USER_EVENT" and data.get("type") == "SAM_RESPONSE":
            captured.append(data.get("content"))

    bus = get_event_bus()
    bus.subscribe("USER_EVENT", on_user_event)

    with patch("speech.speak.get_tts_service") as mock_tts_factory:
        mock_tts = MagicMock()
        mock_tts_factory.return_value = mock_tts

        speak("Defensive response test utterance")
        assert "Defensive response test utterance" in captured

    bus.unsubscribe("USER_EVENT", on_user_event)


def test_spotify_explicit_failure_states():
    """
    Verify all explicit failure states defined in the requirements:
    SPOTIFY_OPEN_FAILED, SPOTIFY_RESULTS_NOT_FOUND, SPOTIFY_SELECTION_FAILED, SPOTIFY_PLAYBACK_NOT_VERIFIED.
    """
    mock_speech = MagicMock()
    executor = ActionExecutor(speech_service=mock_speech)

    # 1. SPOTIFY_OPEN_FAILED when window cannot be found or opened
    with patch.object(executor, "_get_spotify_hwnd", return_value=None):
        params = {}
        res = executor._execute_spotify_play("dude songs", params)
        assert res == "failure"
        assert params.get("_error_type") == "SPOTIFY_OPEN_FAILED"
        assert params.get("_verified") is False

    # 2. SPOTIFY_RESULTS_NOT_FOUND when no play buttons are returned
    with patch.object(executor, "_get_spotify_hwnd", return_value=12345), \
         patch.object(executor, "_focus_spotify_window", return_value=True), \
         patch("comtypes.client.CreateObject") as mock_create_obj:
        mock_uia = MagicMock()
        mock_elem = MagicMock()
        mock_desc = MagicMock()
        mock_desc.Length = 0  # no descendants
        mock_elem.FindAll.return_value = mock_desc
        mock_uia.ElementFromHandle.return_value = mock_elem
        mock_create_obj.return_value = mock_uia

        params = {}
        res = executor._execute_spotify_play("dude songs", params)
        assert res == "failure"
        assert params.get("_error_type") == "SPOTIFY_RESULTS_NOT_FOUND"

    # 3. SPOTIFY_PLAYBACK_NOT_VERIFIED when playback fails to verify after invoke
    with patch.object(executor, "_get_spotify_hwnd", return_value=12345), \
         patch.object(executor, "_focus_spotify_window", return_value=True), \
         patch("core.desktop_context_manager.get_spotify_song", return_value="None"), \
         patch("comtypes.client.CreateObject") as mock_create_obj:
        mock_uia = MagicMock()
        mock_elem = MagicMock()
        mock_desc = MagicMock()
        mock_btn = MagicMock()
        mock_btn.CurrentName = "Play Dude Songs"
        mock_btn.CurrentLocalizedControlType = "button"
        mock_rect = MagicMock()
        mock_rect.left = 350
        mock_btn.CurrentBoundingRectangle = mock_rect
        mock_desc.Length = 1
        mock_desc.GetElement.return_value = mock_btn
        mock_elem.FindAll.return_value = mock_desc
        mock_uia.ElementFromHandle.return_value = mock_elem
        mock_create_obj.return_value = mock_uia

        params = {}
        res = executor._execute_spotify_play("dude songs", params)
        assert res == "failure"
        assert params.get("_error_type") == "SPOTIFY_PLAYBACK_NOT_VERIFIED"
        assert params.get("_verified") is False


def test_conversation_manager_verified_track_title():
    """Verify that when a verified track title is present in execution results, it is spoken."""
    cm = ConversationManager()
    exec_results = [
        {"action": "open_app", "success": True},
        {"action": "spotify_search", "success": True, "query": "dude songs"},
        {
            "action": "spotify_play",
            "success": True,
            "query": "dude songs",
            "_current_track": "Sai Abhyankkar - Nee Gunde Lona - From 'Dude'"
        }
    ]

    spoken = cm.generate_execution_response(
        original_command="open spotify and play dude songs",
        execution_results=exec_results,
        goal_status="COMPLETED"
    )

    assert "Nee Gunde Lona" in spoken
    assert spoken == "Playing Sai Abhyankkar - Nee Gunde Lona - From 'Dude' on Spotify."

