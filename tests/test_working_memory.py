import time
import pytest
from unittest.mock import patch, MagicMock
from memory.memory_manager import get_memory
from services.project_tracker import ProjectTracker
from services.session_summary_engine import SessionSummaryEngine
from services.assistant_manager import AssistantManager

@pytest.fixture(autouse=True)
def clean_db():
    """Ensures test database is booted clean and has standard testing tables."""
    db = get_memory()
    with db._db.conn() as c:
        # Clear existing entries in project-related tables for clean testing env
        c.execute("DELETE FROM project_tasks")
        c.execute("DELETE FROM working_memories")
        c.execute("DELETE FROM session_summaries")
        c.execute("DELETE FROM projects")
    yield

def test_database_schema_and_crud():
    db = get_memory()
    
    # 1. Verify schema bootstrap by checking projects table insert
    ok = db.add_project("test_project", "Complete persistent memory task")
    assert ok is True
    
    proj = db.get_project("test_project")
    assert proj is not None
    assert proj["name"] == "test_project"
    assert proj["objective"] == "Complete persistent memory task"
    
    # 2. Verify project tasks CRUD
    ok = db.add_project_task("test_project", "Verify database schema")
    assert ok is True
    
    tasks = db.get_project_tasks("test_project")
    assert len(tasks) == 1
    assert tasks[0]["task_text"] == "Verify database schema"
    assert tasks[0]["status"] == "pending"
    
    task_id = tasks[0]["id"]
    ok = db.toggle_project_task(task_id)
    assert ok is True
    
    tasks = db.get_project_tasks("test_project")
    assert tasks[0]["status"] == "completed"
    
    # 3. Verify working memories CRUD
    ok = db.add_working_memory("Reddy loves dark mode UI", "test_project", 9.0)
    assert ok is True
    
    mems = db.all_working_memories()
    assert len(mems) == 1
    assert mems[0]["content"] == "Reddy loves dark mode UI"
    assert mems[0]["project_name"] == "test_project"
    assert mems[0]["is_pinned"] == 0
    
    mem_id = mems[0]["id"]
    ok = db.pin_working_memory(mem_id, True)
    assert ok is True
    
    mems = db.all_working_memories()
    assert mems[0]["is_pinned"] == 1
    
    ok = db.edit_working_memory(mem_id, "Reddy loves deep violet UI themes")
    assert ok is True
    
    mems = db.all_working_memories()
    assert mems[0]["content"] == "Reddy loves deep violet UI themes"
    
    ok = db.delete_working_memory(mem_id)
    assert ok is True
    assert len(db.all_working_memories()) == 0

def test_memory_ranking_weighted_score():
    db = get_memory()
    
    # Insert multiple memories with different importances & project attachments
    db.add_working_memory("Normal priority memory", "global", 5.0)
    time.sleep(1) # wait slightly to distinguish timestamp recencies
    db.add_working_memory("High priority memory", "buddy_project", 9.5)
    time.sleep(1)
    db.add_working_memory("Low priority memory", "global", 2.0)
    
    # Ranked query matching active project "buddy_project"
    ranked = db.get_ranked_memories(query_text="priority", active_project="buddy_project", limit=5)
    
    # The high priority memory with project name matching should rank first
    assert len(ranked) == 3
    assert ranked[0]["content"] == "High priority memory"
    assert ranked[0]["project_name"] == "buddy_project"
    
    # Pinned memories should always rise to top
    all_mems = db.all_working_memories()
    # Find low priority memory id
    low_priority_id = [m["id"] for m in all_mems if m["content"] == "Low priority memory"][0]
    db.pin_working_memory(low_priority_id, True)
    
    ranked_with_pinned = db.get_ranked_memories(query_text="", active_project="buddy_project", limit=5)
    assert ranked_with_pinned[0]["content"] == "Low priority memory" # Low priority is pinned, so it wins

@patch("services.project_tracker.win32gui")
def test_project_tracker(mock_win32gui):
    mock_win32gui.GetForegroundWindow.return_value = 5555
    mock_win32gui.GetWindowText.return_value = "main.py - buddy_project_workspace - Visual Studio Code"
    
    tracker = ProjectTracker()
    active_name = tracker.resolve_active_project()
    assert active_name == "buddy_project_workspace"
    
    status = tracker.get_active_project_status()
    assert status["name"] == "buddy_project_workspace"
    assert status["objective"] == "No active objective set."

@patch("services.session_summary_engine.ask_ai_general")
@patch("services.session_summary_engine.get_memory")
def test_session_summary_generation(mock_get_memory, mock_ask_ai):
    mock_db = MagicMock()
    mock_get_memory.return_value = mock_db
    
    mock_db.history.recent.return_value = []
    # Mock history query return
    mock_conn = MagicMock()
    mock_db._db.conn.return_value.__enter__.return_value = mock_conn
    mock_conn.execute.return_value.fetchall.return_value = [
        {"command": "Implement timeline HUD", "action": "inject_text", "result": "success", "timestamp": "2026-06-24 12:00:00"}
    ]
    
    # Mock LLM return
    mock_ask_ai.return_value = '{"summary_text": "Session completed successfully.", "achievements": ["Built HUD Timeline UI"], "next_suggested_task": "Write documentation"}'
    
    SessionSummaryEngine.generate_summary(time.time() - 3600, "buddy_project")
    
    # Check that summary was written to database
    mock_db.add_session_summary.assert_called_once_with(
        "Session completed successfully.",
        ["Built HUD Timeline UI"],
        "Write documentation"
    )
    # Check achievements written as working memories
    mock_db.add_working_memory.assert_called_once_with(
        content="Achievement: Built HUD Timeline UI",
        project_name="buddy_project",
        importance=7.5
    )

@patch("services.assistant_manager.emit_event")
@patch("services.assistant_manager.get_memory")
@patch("services.greeting_engine.GreetingEngine.generate_greeting")
def test_startup_greeting_incorporates_previous_session(mock_generate, mock_get_memory, mock_emit):
    mock_db = MagicMock()
    mock_get_memory.return_value = mock_db
    
    # Mock latest summary
    mock_db.get_latest_session_summary.return_value = {
        "summary_text": "Completed proactive suggestions.",
        "achievements": ["Proactive alerts"],
        "next_suggested_task": "Working memory V2"
    }
    
    manager = AssistantManager()
    manager.lifecycle = MagicMock()
    manager.lifecycle.is_active = True
    manager.speech = MagicMock()
    
    def mock_speak(text, completed_event=None):
        if completed_event:
            completed_event.set()
    manager.speech.speak.side_effect = mock_speak
    
    mock_generate.return_value = ("Good evening Reddy. Welcome back.", "ollama", 0.5)
    
    # Trigger startup greeting workflow
    manager._run_startup_greeting()
    
    # Check that generate_greeting was called with context containing session_summary
    mock_generate.assert_called_once()
    context_passed = mock_generate.call_args[0][0]
    assert "session_summary" in context_passed
    assert context_passed["session_summary"]["next_suggested_task"] == "Working memory V2"
