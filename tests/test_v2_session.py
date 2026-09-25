"""
Tests for Sam V2 SessionManager and SessionContext.
"""

import pytest
from core.session.manager import SessionManager
from core.session.context import SessionContext, TurnContext


def test_session_creation():
    manager = SessionManager()
    assert manager.active_session_id is not None
    session = manager.get_session()
    assert session is not None
    assert session.session_id == manager.active_session_id


def test_session_persistence_across_turns():
    manager = SessionManager()
    sid = manager.active_session_id

    turn1 = manager.start_turn("Hello", session_id=sid)
    assert turn1.user_input == "Hello"
    assert turn1.turn_id is not None
    manager.complete_turn(turn1.turn_id, response_text="Hi there!", session_id=sid)

    turn2 = manager.start_turn("How are you?", session_id=sid)
    assert turn2.turn_id != turn1.turn_id
    manager.complete_turn(turn2.turn_id, response_text="I am doing well.", session_id=sid)

    session = manager.get_session(sid)
    assert len(session.recent_turns) == 2
    assert session.recent_turns[0].user_input == "Hello"
    assert session.recent_turns[0].response_text == "Hi there!"
    assert session.recent_turns[1].user_input == "How are you?"


def test_active_graph_tracking():
    manager = SessionManager()
    sid = manager.active_session_id

    manager.register_graph(sid, "dag_101")
    manager.register_graph(sid, "dag_102")

    session = manager.get_session(sid)
    assert session.active_graph_ids == ["dag_101", "dag_102"]

    manager.unregister_graph(sid, "dag_101")
    assert session.active_graph_ids == ["dag_102"]


def test_pending_confirmation_lifecycle():
    manager = SessionManager()
    sid = manager.active_session_id

    conf_id = manager.add_pending_confirmation(
        session_id=sid,
        task_id="task_delete_file",
        graph_id="dag_safe",
        action_name="delete_file",
        details={"path": "test.txt"},
    )
    assert conf_id is not None
    session = manager.get_session(sid)
    assert len(session.pending_confirmations) == 1

    active_conf = manager.get_active_confirmation(sid)
    assert active_conf is not None
    assert active_conf["task_id"] == "task_delete_file"

    resolved = manager.resolve_confirmation(sid, conf_id)
    assert resolved is not None
    assert resolved["task_id"] == "task_delete_file"
    assert len(session.pending_confirmations) == 0


def test_recent_entity_and_tool_result_tracking():
    manager = SessionManager()
    sid = manager.active_session_id

    manager.record_tool_result(sid, "open_app", {"app": "Spotify"}, status="success")
    manager.record_tool_result(sid, "browser_search", {"query": "AI news"}, status="success")

    session = manager.get_session(sid)
    assert len(session.recent_tool_results) == 2
    assert session.recent_tool_results[0]["tool"] == "open_app"

    # Verify context construction selects relevant recent items
    turn = manager.start_turn("play music", session_id=sid)
    ctx = session.build_reasoning_context(current_turn=turn, max_recent_turns=2)
    assert "recent_turns" in ctx
    assert "recent_tool_results" in ctx
    assert len(ctx["recent_tool_results"]) == 2
