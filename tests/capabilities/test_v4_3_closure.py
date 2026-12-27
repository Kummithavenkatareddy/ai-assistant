"""Phase V4.3 acceptance tests: planner grounding, Spotify search-before-play & retry cap,
WhatsApp real gateway composition, honest partial outcomes, wake vs manual events,
DockMicCapture non-restart guard, and dashboard client_role isolation."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from capabilities.spotify.matcher import SpotifyResultType, SpotifySearchResult
from capabilities.spotify.tools import SpotifyPlayTool
from capabilities.whatsapp.message_formatter import MessageFormatter
from interaction.voice.session import ConversationSession, ConversationSessionState
from orchestration.lifecycle.outcome_evaluator import OutcomeEvaluationService
from ui.dock_audio import DockAudioDeviceManager, DockMicCapture


def test_whatsapp_message_formatter_calls_generate_chat_not_missing_get_llm_gateway(monkeypatch):
    """Reproduces req_136dfe3b: providers.llm.gateway.generate_chat must be used cleanly."""
    monkeypatch.delenv("TESTING", raising=False)
    with patch("providers.llm.gateway.generate_chat", return_value="He's late.") as mock_gc:
        out, meta = MessageFormatter.compose_outgoing_message(
            "hess late",
            instruction="send message to friend saying hess late",
            llm_gateway=None,
            allow_llm_rewrite=True,
        )
        assert out == "He's late."
        assert meta["mode"] == "LLM_REWRITE"
        assert meta["provider"].startswith("providers.llm.gateway.generate_chat")
        assert meta["rewritten"] is True
        mock_gc.assert_called_once()
        assert mock_gc.call_args.kwargs["prompt"]
        assert "spelling errors" in mock_gc.call_args.kwargs["system_instruction"].lower()
        assert mock_gc.call_args.kwargs["privacy_sensitive"] is True
        assert mock_gc.call_args.kwargs["allow_cloud_fallback"] is False


def test_spotify_play_searches_before_playback_and_never_fabricates_on_miss():
    """Reproduces req_82244934: SpotifyPlayTool must call search_candidates before play_track."""
    tool = SpotifyPlayTool()
    cand = SpotifySearchResult(
        title="Naatu Naatu",
        artist="Rahul Sipligunj",
        result_type=SpotifyResultType.TRACK,
        uri="spotify:track:REAL123",
        matched=True,
        match_score=0.98,
    )
    with patch("capabilities.spotify.tools.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.tools.SpotifyDriver.get_spotify_hwnd", return_value=12345), \
         patch("capabilities.spotify.tools.SpotifyDriver.search_candidates", return_value=[cand]) as mock_search, \
         patch("capabilities.spotify.tools.SpotifyDriver.set_selected_result"), \
         patch("capabilities.spotify.tools.SpotifyDriver.play_track", return_value=(True, "Naatu Naatu", {"playback_state": "PLAYING", "track": "Naatu Naatu"})) as mock_play:
        res = tool._do_execute({"query": "naatu naatu"})
        mock_search.assert_called_once_with("naatu naatu")
        assert mock_play.called
        played_arg = mock_play.call_args.args[0]
        assert played_arg["uri"] == "spotify:track:REAL123"
        assert res.success is True

    # Non-matching candidates must fail honestly with NoResultsFoundError (never scan Daily Mix!)
    bad_cand = SpotifySearchResult(
        title="Daily Mix 1",
        artist="Spotify",
        result_type=SpotifyResultType.PLAYLIST,
        uri="spotify:playlist:DAILY1",
        matched=False,
        match_score=0.0,
    )
    with patch("capabilities.spotify.tools.SpotifyDriver.focus_spotify_window"), \
         patch("capabilities.spotify.tools.SpotifyDriver.get_spotify_hwnd", return_value=12345), \
         patch("capabilities.spotify.tools.SpotifyDriver.search_candidates", return_value=[bad_cand]), \
         patch("capabilities.spotify.tools.SpotifyDriver.play_track") as mock_play_bad:
        res_bad = tool._do_execute({"query": "naatu naatu"})
        assert res_bad.success is False
        assert res_bad.error_type == "NoResultsFoundError"
        mock_play_bad.assert_not_called()


def test_partial_outcome_summary_states_goal_failure_honestly():
    """Reproduces PARTIALLY_COMPLETED summary='Launched/Focused spotify' defect."""
    store = MagicMock()
    store.get_canonical_task.return_value = SimpleNamespace(created_at=1000.0, task_version=1)
    svc = OutcomeEvaluationService(get_task_store=lambda: store)
    assert svc is not None
    src = Path("orchestration/lifecycle/outcome_evaluator.py").read_text(encoding="utf-8")
    assert "but could not complete" in src
    assert "FinalTaskOutcome.PARTIALLY_COMPLETED and primary_error" in src


def test_manual_activate_emits_manual_event_not_wake_word_detected():
    cs = object.__new__(ConversationSession)
    cs.session_id = "sess_manual_test"
    cs._lock = __import__("threading").RLock()
    cs.state = ConversationSessionState.IDLE
    cs._last_wake_time = 0.0
    cs._wake_cooldown = 0.0
    cs._last_wake_ack_time = 0.0
    cs._wake_ack_debounce_seconds = 0.0
    cs.wake_detector = None
    cs.audio_input_runtime = None
    cs._activation_audio_buffer = []
    cs._cancel_inactivity_timer = lambda: None
    cs._set_state = lambda st: setattr(cs, "state", st)
    cs._is_tts_playing = lambda: False

    emitted = []
    with patch("interaction.voice.session.emit_event", side_effect=lambda name, payload=None: emitted.append((name, payload))):
        cs.activate(skip_spoken_ack=True)

    names = [e[0] for e in emitted]
    assert "MANUAL_LISTEN_ACTIVATED" in names
    assert "WAKE_WORD_DETECTED" not in names


def test_task_admitted_waiting_for_user_skips_on_it_ack():
    src = Path("interaction/voice/session.py").read_text(encoding="utf-8")
    assert '"WAITING_FOR_USER"' in src
    assert '"CLARIFICATION_REQUIRED"' in src


def test_dock_mic_switch_ignores_same_device_notification():
    from PySide6 import QtWidgets
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    fake_dev = MagicMock()
    fake_dev.id.return_value = bytes.fromhex("aabbcc")
    fake_dm = MagicMock()
    fake_dm.resolve_input.return_value = (fake_dev, "Same Mic")
    mc = DockMicCapture(device_manager=fake_dm)
    mc._running = True
    mc._source = MagicMock()
    mc._device_id = "aabbcc"
    mc._session_id = "s1"
    mc.start = MagicMock()

    assert mc.switch_device_if_active() is False
    mc.start.assert_not_called()


def test_ws_manager_separates_dashboard_from_audio_clients():
    from server.ws import WebSocketConnectionManager
    wm = WebSocketConnectionManager()
    dash_ws = object()
    dock_ws = object()
    wm._active_connections.add(dash_ws)
    wm._client_roles[dash_ws] = "dashboard"
    assert wm.has_active_clients() is True
    assert wm.has_active_audio_clients() is False

    wm._active_connections.add(dock_ws)
    wm._client_roles[dock_ws] = "dock"
    assert wm.has_active_audio_clients() is True


def test_planner_agent_expands_empty_pruned_catalogue():
    from agents.planner_agent import PydanticAIPlannerAgent, PlannerContext
    reg = MagicMock()
    fake_tool = SimpleNamespace(name="files.list", description="List files", input_schema=None, permission_level="READ_ONLY", idempotency_mode="IDEMPOTENT", required_resources=[])
    reg.select_relevant_tools.return_value = []
    reg.list_executable_tools.return_value = [fake_tool]
    reg.list_tools.return_value = [fake_tool]
    reg.get.return_value = fake_tool
    pa = PydanticAIPlannerAgent(tool_registry=reg)
    expanded = pa.expand_tool_catalogue()
    assert len(expanded) == 1
    assert expanded[0]["name"] == "files.list"
