"""
Comprehensive Focused Tests for Spotify Deterministic Workflow.
Tests cover:
1. open Spotify
2. verify readiness
3. query preservation
4. search argument preservation
5. result normalization
6. exact track matching
7. artist/album/playlist distinction
8. selected result propagation
9. play selected URI/result
10. verify current track
11. verify playing state
12. no-result handling
13. ambiguous-result handling
14. shortcut execution + verification
15. Spotify workflow without unnecessary LLM call
16. Critical regression test: 'play dude songs on spotify' -> planned_query == tool_query == driver_query == 'dude songs' != 'spotify'
"""

import pytest
from unittest.mock import patch, MagicMock

from core.fast_router import fast_classify_intent
from core.orchestrator import get_orchestrator, OrchestrationDecisionType, ExecutionRoute
from core.executive_agent import get_executive_agent, Goal
from core.planner.task_graph_planner import TaskGraphPlanner
from execution.drivers.spotify.shortcuts import SpotifyShortcut, SpotifyShortcutsManager
from execution.drivers.spotify.matcher import (
    SpotifyResultType,
    SpotifySearchResult,
    parse_query_intent,
    compute_match_score,
    analyze_and_rank_results,
    normalize_query,
)
from execution.verification.spotify import verify_spotify_readiness, verify_spotify_playback
from execution.adapters.spotify import (
    SpotifySearchTool,
    SpotifySelectResultTool,
    SpotifyPlayTool,
    SpotifyShortcutTool,
)
from execution.tools.registry import get_tool_registry
from contracts.action_result import ActionResult


# ==============================================================================
# 1. Open Spotify & 2. Verify Readiness
# ==============================================================================

def test_open_spotify_workflow_planning():
    """Verify 'open spotify' produces deterministic open_app and verify_ready tasks."""
    planner = TaskGraphPlanner()
    assert planner.is_fast_deterministic("open spotify") is True
    graph = planner.build_fast_deterministic_graph("open spotify")
    assert len(graph.tasks) == 2
    assert graph.tasks[0].operation == "open_app"
    assert graph.tasks[0].inputs.get("target") == "spotify"
    assert graph.tasks[1].operation == "verify_ready"


def test_verify_spotify_readiness():
    """Verify readiness verification returns true when process and responsive window exist."""
    with patch("psutil.process_iter", return_value=[MagicMock(info={"pid": 1234, "name": "spotify.exe"})]), \
         patch("win32process.GetWindowThreadProcessId", return_value=(1, 1234)), \
         patch("win32gui.GetClassName", return_value="SpotifyMainWindow"), \
         patch("win32gui.GetWindowText", return_value="Spotify Free"), \
         patch("win32gui.IsWindowVisible", return_value=True), \
         patch("win32gui.IsIconic", return_value=False), \
         patch("win32gui.GetWindowRect", return_value=(0, 0, 800, 600)), \
         patch("win32gui.GetForegroundWindow", return_value=12345), \
         patch("win32gui.EnumWindows", side_effect=lambda cb, ctx: cb(12345, ctx)):
        ready, status, hwnd = verify_spotify_readiness(timeout=0.5)
        assert ready is True
        assert status == "READY"
        assert hwnd == 12345


# ==============================================================================
# 3. Query Preservation & 4. Search Argument Preservation
# ==============================================================================

def test_spotify_query_preservation():
    """Verify query 'Bohemian Rhapsody' is preserved exactly without being altered to 'spotify'."""
    cmd = "play Bohemian Rhapsody on spotify"
    decision = fast_classify_intent(cmd)
    assert decision.get("intent_type") == "spotify_compound_play"
    search_task = next(t for t in decision.get("plan", []) if t.get("action") == "spotify_search")
    assert search_task.get("query").lower() == "bohemian rhapsody"
    assert search_task.get("target") == "spotify"


def test_spotify_search_argument_preservation_in_planner():
    """Verify planner preserves query across all task graph nodes."""
    planner = TaskGraphPlanner()
    graph = planner.build_fast_deterministic_graph("play Bohemian Rhapsody on spotify")
    search_node = next(t for t in graph.tasks if t.operation == "search")
    select_node = next(t for t in graph.tasks if t.operation == "select_result")
    play_node = next(t for t in graph.tasks if t.operation == "play")
    verify_node = next(t for t in graph.tasks if t.operation == "verify_playback")

    assert search_node.inputs["query"].lower() == "bohemian rhapsody"
    assert select_node.inputs["query"].lower() == "bohemian rhapsody"
    assert play_node.inputs["query"].lower() == "bohemian rhapsody"
    assert verify_node.inputs["query"].lower() == "bohemian rhapsody"


# ==============================================================================
# 5. Result Normalization & 6. Exact Track Matching
# ==============================================================================

def test_spotify_result_normalization_and_intent():
    """Verify query intent parser correctly extracts target entity and normalized keywords."""
    intent = parse_query_intent("songs by The Weeknd")
    assert intent["preferred_type"] == SpotifyResultType.ARTIST
    assert intent["artist"] == "The Weeknd"

    intent2 = parse_query_intent("songs from Interstellar")
    assert intent2["preferred_type"] == SpotifyResultType.ALBUM
    assert intent2["album"] == "Interstellar"


def test_spotify_exact_track_matching():
    """Verify exact track query prioritizes the exact TRACK result with high match score."""
    candidates = [
        {"title": "Bohemian Rhapsody - Remastered 2011", "artist": "Queen", "type": "track", "uri": "spotify:track:123"},
        {"title": "Queen", "artist": "Queen", "type": "artist", "uri": "spotify:artist:456"},
        {"title": "This Is Queen", "artist": "Spotify", "type": "playlist", "uri": "spotify:playlist:789"},
    ]
    top, ranked = analyze_and_rank_results(candidates, "Bohemian Rhapsody")
    assert top is not None
    assert top.result_type == SpotifyResultType.TRACK
    assert top.title == "Bohemian Rhapsody - Remastered 2011"
    assert top.artist == "Queen"
    assert top.match_score >= 0.85
    assert top.matched is True


# ==============================================================================
# 7. Artist / Album / Playlist Distinction
# ==============================================================================

def test_spotify_artist_album_playlist_distinction():
    """Verify intent for 'songs by Queen' boosts Artist/Collection over random individual cover tracks."""
    candidates = [
        {"title": "Bohemian Rhapsody", "artist": "Cover Artist", "type": "track", "uri": "spotify:track:999"},
        {"title": "Queen", "artist": "Queen", "type": "artist", "uri": "spotify:artist:456"},
        {"title": "This Is Queen", "artist": "Spotify", "type": "playlist", "uri": "spotify:playlist:789"},
    ]
    top, ranked = analyze_and_rank_results(candidates, "songs by Queen")
    assert top is not None
    assert top.result_type in (SpotifyResultType.ARTIST, SpotifyResultType.PLAYLIST)


# ==============================================================================
# 8. Selected Result Propagation & 9. Play Selected URI / Result
# ==============================================================================

def test_spotify_select_result_tool_execution():
    """Verify SpotifySelectResultTool analyzes raw candidates and outputs structured selection."""
    tool = SpotifySelectResultTool()
    candidates = [
        {"title": "Dude (From 'Aavesham')", "artist": "Sushin Shyam", "type": "track", "uri": "spotify:track:dude123"},
        {"title": "Dude", "artist": "Other", "type": "album", "uri": "spotify:album:dude456"},
    ]
    res = tool.execute({"query": "dude songs", "candidates": candidates})
    assert res.is_success is True
    assert res.data.get("matched") is True
    assert res.data.get("selected_uri") == "spotify:track:dude123"
    assert res.data.get("selected_title") == "Dude (From 'Aavesham')"


def test_spotify_play_tool_with_selected_uri():
    """Verify SpotifyPlayTool accepts structured result/uri without blindly re-searching."""
    tool = SpotifyPlayTool()
    with patch("execution.drivers.spotify.driver.SpotifyDriver.focus_spotify_window", return_value=True), \
         patch("execution.drivers.spotify.driver.SpotifyDriver.launch_uri", return_value=True) as mock_launch, \
         patch("execution.drivers.spotify.driver.SpotifyDriver.get_playback_state", return_value="PLAYING"), \
         patch("execution.drivers.spotify.driver.SpotifyDriver.get_playing_track", return_value="Dude (From 'Aavesham')"), \
         patch("execution.adapters.spotify.verify_spotify_playback", return_value=(True, "VERIFIED", "Dude")):
        res = tool.execute({
            "query": "dude songs",
            "uri": "spotify:track:dude123",
            "track_title": "Dude (From 'Aavesham')",
        })
        assert res.is_success is True
        mock_launch.assert_called_once_with("spotify:track:dude123")


# ==============================================================================
# 10. Verify Current Track & 11. Verify Playing State
# ==============================================================================

def test_verify_spotify_playback_matching():
    """Verify playback verification passes only when playing == True and track matches."""
    with patch("execution.verification.spotify.get_spotify_song", return_value="Dude - Sushin Shyam"):
        ok, reason, playing_track = verify_spotify_playback("dude songs", timeout=0.5)
        assert ok is True
        assert "VERIFIED" in reason


def test_verify_spotify_playback_mismatch_rejected():
    """Verify playback verification fails when wrong track is playing."""
    with patch("execution.verification.spotify.get_spotify_song", return_value="Taylor Swift - Blank Space"):
        ok, reason, playing_track = verify_spotify_playback("dude songs", timeout=0.5)
        assert ok is False
        assert "VERIFICATION_FAILED" in reason


def test_verify_spotify_playback_paused_rejected():
    """Verify playback verification fails when playback is stopped/none."""
    with patch("execution.verification.spotify.get_spotify_song", return_value="None"):
        ok, reason, playing_track = verify_spotify_playback("dude songs", timeout=0.5)
        assert ok is False
        assert "UNAVAILABLE" in reason


# ==============================================================================
# 12. No-Result Handling & 13. Ambiguous-Result Handling
# ==============================================================================

def test_spotify_no_result_handling():
    """Verify empty candidates returns NO_RESULTS_FOUND with matched=False."""
    tool = SpotifySelectResultTool()
    res = tool.execute({"query": "xyznonexistentquery123", "candidates": []})
    assert res.is_success is True
    assert res.data.get("matched") is False
    assert res.data.get("status") == "NO_RESULTS_FOUND"


def test_spotify_ambiguous_result_handling():
    """Verify candidate scoring below confidence threshold is flagged as ambiguous/low match."""
    score = compute_match_score("dude songs", "Unrelated Symphony In G Minor", "Mozart", SpotifyResultType.TRACK)
    assert score < 0.45


# ==============================================================================
# 14. Shortcut Execution + Verification
# ==============================================================================

def test_spotify_shortcut_tool_next_track():
    """Verify SpotifyShortcutTool executes 'next_track' and verifies playback state."""
    tool = SpotifyShortcutTool()
    with patch.object(SpotifyShortcutsManager, "execute_shortcut", return_value=(True, "Skipped to next track", {"current_track": "Next Song"})) as mock_exec:
        res = tool.execute({"shortcut": "next_track"})
        assert res.is_success is True
        mock_exec.assert_called_once_with("next_track")


def test_spotify_shortcuts_manager_all_actions():
    """Verify SpotifyShortcutsManager supports all required native actions."""
    assert SpotifyShortcutsManager.get_shortcut_keys(SpotifyShortcut.NEXT_TRACK) == ("ctrl", "right")
    assert SpotifyShortcutsManager.get_shortcut_keys(SpotifyShortcut.PREVIOUS_TRACK) == ("ctrl", "left")
    assert SpotifyShortcutsManager.get_shortcut_keys(SpotifyShortcut.PLAY_PAUSE) == ("space",)
    assert SpotifyShortcutsManager.get_shortcut_keys(SpotifyShortcut.VOLUME_UP) == ("ctrl", "up")
    assert SpotifyShortcutsManager.get_shortcut_keys(SpotifyShortcut.VOLUME_DOWN) == ("ctrl", "down")


# ==============================================================================
# 15. Spotify Workflow Without Unnecessary LLM Call
# ==============================================================================

def test_spotify_deterministic_workflow_zero_llm():
    """Verify full orchestrator direct graph planning for 'play dude songs on spotify' uses 0 LLM calls."""
    orch = get_orchestrator()
    with patch("providers.llm.generate_chat") as mock_llm:
        graph = orch.plan_task_graph("play dude songs on spotify", session_id="test_session")
        assert len(graph.tasks) > 0
        mock_llm.assert_not_called()


# ==============================================================================
# 16. CRITICAL REGRESSION TEST
# ==============================================================================

def test_critical_regression_dude_songs_query_preservation():
    """
    CRITICAL REGRESSION TEST:
    Input: 'play dude songs on spotify'
    Assert:
      planned query = 'dude songs'
      tool query = 'dude songs'
      driver query = 'dude songs'
    Never 'spotify'.
    """
    cmd = "play dude songs on spotify"

    # Step 1: FastRouter classification
    fast_dec = fast_classify_intent(cmd)
    search_step = next(s for s in fast_dec["plan"] if s["action"] == "spotify_search")
    assert search_step.get("query") == "dude songs"
    assert search_step.get("target") == "spotify"

    # Step 2: TaskGraphPlanner DAG creation
    planner = TaskGraphPlanner()
    graph = planner.build_fast_deterministic_graph(cmd)
    search_task = next(t for t in graph.tasks if t.operation == "search")
    assert search_task.inputs.get("query") == "dude songs"

    # Step 3: ExecutiveAgent tool mapping
    exec_agent = get_executive_agent()
    plan_item = {"action": "spotify_search", "query": "dude songs", "target": "spotify"}
    tool_name, tool_params = exec_agent._map_action_to_tool("spotify_search", "spotify", plan_item)
    assert tool_name in ("spotify.search", "spotify.play")
    assert tool_params.get("query") == "dude songs"
    assert tool_params.get("query") != "spotify"

    # Step 4: Spotify Search Tool invocation
    search_tool = SpotifySearchTool()
    with patch("execution.drivers.spotify.driver.SpotifyDriver.search_candidates", return_value=[{"title": "Dude", "artist": "Sushin Shyam", "type": "track", "uri": "spotify:track:dude123"}]) as mock_driver_search:
        tool_res = search_tool.execute(tool_params)
        assert tool_res.is_success is True
        mock_driver_search.assert_called_once_with("dude songs")
        assert tool_res.data.get("query") == "dude songs"
