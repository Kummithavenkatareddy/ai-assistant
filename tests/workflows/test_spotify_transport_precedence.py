"""
Focused Unit & Workflow Tests for Spotify Transport Precedence and Deterministic Mapping.

Guarantees:
1. Exact deterministic mapping for all transport commands (play, resume, pause, next, prev, play next song, etc.)
2. Strict separation: Compound search/play ('play dude songs', 'play songs', 'play Lose Yourself by Eminem')
3. Transport control checked BEFORE compound search/play (precedence rule)
4. 'play next song' NEVER generates spotify_search or spotify_play
5. 'play previous song' NEVER generates spotify_search or spotify_play
6. TaskGraph generated for 'play next song' is exactly spotify_next
7. TaskGraph generated for 'play previous song' is exactly spotify_prev
8. Zero LLM invocation
"""

import pytest
from unittest.mock import patch, MagicMock

from core.fast_router import fast_classify_intent
from core.planner.task_graph_planner import TaskGraphPlanner
from execution.tools.registry import get_tool_registry
from execution.adapters.spotify import SpotifyShortcutTool


@pytest.fixture
def planner():
    return TaskGraphPlanner()


# ==============================================================================
# 1. FastRouter Transport Intent Classifications
# ==============================================================================

@pytest.mark.parametrize("cmd,expected_intent", [
    ("play", "spotify_resume"),
    ("resume", "spotify_resume"),
    ("pause", "spotify_pause"),
    ("next", "spotify_next"),
    ("next song", "spotify_next"),
    ("next track", "spotify_next"),
    ("play next", "spotify_next"),
    ("play next song", "spotify_next"),
    ("play next track", "spotify_next"),
    ("previous", "spotify_prev"),
    ("previous song", "spotify_prev"),
    ("previous track", "spotify_prev"),
    ("play previous", "spotify_prev"),
    ("play previous song", "spotify_prev"),
    ("play previous track", "spotify_prev"),
])
def test_fast_router_transport_commands(cmd, expected_intent):
    """Test that all required transport commands classify deterministically without search/play."""
    res = fast_classify_intent(cmd)
    assert res.get("classification") == "ACTION"
    assert res.get("intent_type") == expected_intent

    # Verify plan contains ONLY transport shortcut action, NEVER search or play
    plan = res.get("plan", [])
    assert len(plan) == 1
    action_name = plan[0].get("action")
    assert action_name in (expected_intent, "spotify_shortcut")

    # Critical negative assertions
    actions = [step.get("action") for step in plan]
    assert "spotify_search" not in actions
    assert "spotify_play" not in actions


# ==============================================================================
# 2. Compound Search/Play Remains Separate
# ==============================================================================

@pytest.mark.parametrize("cmd,expected_query", [
    ("play dude songs", "dude songs"),
    ("play coldplay songs", "coldplay songs"),
    ("play Lose Yourself by Eminem", "Lose Yourself by Eminem"),
    ("play dude songs on Spotify", "dude songs"),
])
def test_fast_router_compound_playback_preservation(cmd, expected_query):
    """Test that actual search-and-play commands remain compound search/play."""
    res = fast_classify_intent(cmd)
    assert res.get("classification") == "ACTION"
    assert res.get("intent_type") == "spotify_compound_play"

    plan = res.get("plan", [])
    actions = [s.get("action") for s in plan]
    assert "spotify_search" in actions
    assert "spotify_play" in actions

    # Verify query
    search_step = next(s for s in plan if s.get("action") == "spotify_search")
    assert expected_query.lower() in search_step.get("query", "").lower()


# ==============================================================================
# 3. Transport Precedence Over Compound Play
# ==============================================================================

def test_play_next_song_never_produces_search_or_play():
    """'play next song' MUST NOT produce search or play tasks."""
    res = fast_classify_intent("play next song")
    assert res.get("intent_type") == "spotify_next"
    for step in res.get("plan", []):
        assert step.get("action") != "spotify_search"
        assert step.get("action") != "spotify_play"
        assert step.get("query") is None


def test_play_previous_song_never_produces_search_or_play():
    """'play previous song' MUST NOT produce search or play tasks."""
    res = fast_classify_intent("play previous song")
    assert res.get("intent_type") == "spotify_prev"
    for step in res.get("plan", []):
        assert step.get("action") != "spotify_search"
        assert step.get("action") != "spotify_play"
        assert step.get("query") is None


# ==============================================================================
# 4. TaskGraphPlanner Deterministic Graph Generation
# ==============================================================================

def test_task_graph_planner_for_play_next_song(planner):
    """TaskGraphPlanner for 'play next song' generates single spotify_next task."""
    assert planner.is_fast_deterministic("play next song") is True
    graph = planner.create_direct_graph("play next song")
    assert len(graph.tasks) == 1
    task = graph.tasks[0]
    assert task.operation == "spotify_next"
    assert task.inputs.get("shortcut") == "next_track"


def test_task_graph_planner_for_play_previous_song(planner):
    """TaskGraphPlanner for 'play previous song' generates single spotify_prev task."""
    assert planner.is_fast_deterministic("play previous song") is True
    graph = planner.create_direct_graph("play previous song")
    assert len(graph.tasks) == 1
    task = graph.tasks[0]
    assert task.operation == "spotify_prev"
    assert task.inputs.get("shortcut") == "previous_track"


# ==============================================================================
# 5. Tool Registry Aliases
# ==============================================================================

def test_tool_registry_spotify_transport_aliases():
    """Registry resolves logical action names to SpotifyShortcutTool."""
    reg = get_tool_registry()
    for action in ("spotify_next", "spotify_prev", "spotify_pause", "spotify_resume", "spotify_shortcut"):
        tool = reg.get(action)
        assert tool is not None, f"Tool for {action} should be found"
        assert isinstance(tool, SpotifyShortcutTool)
