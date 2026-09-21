import time
import json
import pytest
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock

from memory.memory_manager import get_memory
from core.executive_agent import get_executive_agent, ExecutiveAgent

def mock_speak(text, completed_event=None):
    if completed_event:
        completed_event.set()

@pytest.fixture(autouse=True)
def clean_db():
    db = get_memory()
    with db._db.conn() as c:
        c.execute("DELETE FROM episodic_memories")
        c.execute("DELETE FROM daily_summaries")
    yield

@patch("services.proactive_suggestion_engine.ask_ai_general")
@patch("services.assistant_manager.assistant")
def test_goal_planning_and_execution_success(mock_assistant, mock_ask_ai):
    agent = ExecutiveAgent()
    
    # Mock LLM planning response
    mock_ask_ai.side_effect = [
        # Goal planning response
        json.dumps({
            "reasoning_summary": "Preparing workspace by opening VS Code.",
            "tasks": ["open VS Code"],
            "question": None
        }),
        # Conversational progress update response
        "I'm opening VS Code."
    ]
    
    # Mock assistant.speech and executor
    mock_speech = MagicMock()
    mock_speech.speak.side_effect = mock_speak
    mock_assistant.speech = mock_speech
    
    mock_executor = MagicMock()
    mock_assistant.executor = mock_executor
    
    # Mock workflow compilation and execution to succeed
    with patch("core.workflow_planner.build_workflow") as mock_build_wf, \
         patch("core.workflow_engine.execute_workflow") as mock_exec_wf:
         
         step = {"step_id": 1, "type": "OPEN_APP", "depends_on": []}
         mock_build_wf.return_value = [step]
         
         # Mock context setup for success
         def mock_exec(wf, executor, context):
             context.set_status(1, "DONE")
             return {"total_steps": 1}
         mock_exec_wf.side_effect = mock_exec
         
         agent.set_goal("Prepare my coding workspace")
         
         # Allow background thread to process
         timeout = time.time() + 5.0
         while agent.goal_status in ("PLANNING", "RUNNING") and time.time() < timeout:
             time.sleep(0.1)
             
         state = agent.get_state()
         assert state["goal_status"] == "COMPLETED"
         assert state["estimated_progress"] == 100.0
         assert state["completed_tasks"] == ["open VS Code"]
         assert state["last_task"] == "open VS Code"

@patch("services.proactive_suggestion_engine.ask_ai_general")
@patch("services.assistant_manager.assistant")
def test_goal_controls_pause_resume_cancel(mock_assistant, mock_ask_ai):
    agent = ExecutiveAgent()
    
    # Mock planning response
    mock_ask_ai.return_value = json.dumps({
        "reasoning_summary": "Long goal list",
        "tasks": ["task 1", "task 2", "task 3"],
        "question": None
    })
    
    mock_speech = MagicMock()
    mock_speech.speak.side_effect = mock_speak
    mock_assistant.speech = mock_speech
    
    with patch("core.workflow_planner.build_workflow") as mock_build, \
         patch("core.workflow_engine.execute_workflow") as mock_exec:
         
         mock_build.return_value = [{"step_id": 1, "type": "DUMMY", "depends_on": []}]
         
         # Simulate slow execution or pause check
         def slow_exec(wf, executor, context):
             time.sleep(0.4)
             context.set_status(1, "DONE")
             return {}
         mock_exec.side_effect = slow_exec
         
         # 1. Start execution
         agent.set_goal("Long goal")
         time.sleep(0.1)
         
         # 2. Pause
         agent.pause_goal()
         assert agent.goal_status == "PAUSED"
         
         # 3. Resume
         agent.resume_goal()
         assert agent.goal_status in ("RUNNING", "COMPLETED")
         
         # 4. Cancel
         agent.cancel_goal()
         assert agent.goal_status == "CANCELLED"
         assert len(agent.task_queue) == 0
         time.sleep(0.5)  # Allow background worker thread to finish cleanly

@patch("services.proactive_suggestion_engine.ask_ai_general")
@patch("services.assistant_manager.assistant")
def test_goal_replanning_on_failure(mock_assistant, mock_ask_ai):
    agent = ExecutiveAgent()
    
    # Mock planning and replanning responses
    mock_ask_ai.side_effect = [
        # Initial plan
        json.dumps({
            "reasoning_summary": "Run command",
            "tasks": ["run server"],
            "question": None
        }),
        # Conversational update
        "I'm running the server.",
        # Replanning on failure response
        json.dumps({
            "recoverable": True,
            "reasoning": "Attempting recovery by opening log file.",
            "new_tasks": ["open logs"]
        }),
        # Conversational update for recovery task
        "I'm opening the log file."
    ]
    
    mock_speech = MagicMock()
    mock_speech.speak.side_effect = mock_speak
    mock_assistant.speech = mock_speech
    
    with patch("core.workflow_planner.build_workflow") as mock_build, \
         patch("core.workflow_engine.execute_workflow") as mock_exec:
         
         mock_build.return_value = [{"step_id": 1, "type": "TERMINAL_RUN", "depends_on": []}]
         
         # Fail the first execution, succeed the recovery execution
         exec_count = 0
         def mock_exec_impl(wf, executor, context):
             nonlocal exec_count
             exec_count += 1
             if exec_count == 1:
                 context.set_status(1, "FAILED")
             else:
                 context.set_status(1, "DONE")
             return {}
         mock_exec.side_effect = mock_exec_impl
         
         agent.set_goal("Run development server")
         
         timeout = time.time() + 5.0
         while agent.goal_status in ("PLANNING", "RUNNING") and time.time() < timeout:
             time.sleep(0.1)
             
         state = agent.get_state()
         assert state["goal_status"] == "COMPLETED"
         assert "run server" in state["failed_tasks"]
         assert "open logs" in state["completed_tasks"]
         assert state["retry_count"] == 1

@patch("services.proactive_suggestion_engine.ask_ai_general")
@patch("services.assistant_manager.assistant")
def test_workspace_continuation_question(mock_assistant, mock_ask_ai):
    agent = ExecutiveAgent()
    db = get_memory()
    
    # Store mock episodic memory for yesterday
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    with db._db.conn() as c:
        c.execute(
            "INSERT INTO episodic_memories (timestamp, summary, people, applications, project, websites, topic, duration, importance, emotion, follow_up, embedding) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (f"{yesterday} 16:00:00", "Worked on Visual Studio Code memory subsystem", "[]", json.dumps(["Code.exe"]), "sam_project", "[]", "memory", 300.0, 8, "neutral", "", "[]")
        )
        
    mock_ask_ai.return_value = json.dumps({
        "reasoning_summary": "Continue work",
        "tasks": ["open VS Code", "open sam project"],
        "question": "Should we continue from the sam_project memory subsystem?"
    })
    
    mock_speech = MagicMock()
    mock_speech.speak.side_effect = mock_speak
    mock_assistant.speech = mock_speech
    
    agent.set_goal("Continue yesterday's work")
    
    timeout = time.time() + 5.0
    while agent.goal_status in ("PLANNING", "PENDING") and time.time() < timeout:
        time.sleep(0.1)
        
    state = agent.get_state()
    assert state["goal_status"] in ("PAUSED", "WAITING_FOR_USER")
    assert state["pending_question"] == "Should we continue from the sam_project memory subsystem?"

