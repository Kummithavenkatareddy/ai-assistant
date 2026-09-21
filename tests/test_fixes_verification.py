import time
import json
import pytest
from unittest.mock import patch, MagicMock
from core.local_model_engine import extract_json_from_vl, LocalModelEngine
from core.executive_agent import ExecutiveAgent, GoalStatus
from actions.app_actions import verify_active_app, open_app, ActionResult


# ──────────────────────────────────────────────────────────────────────────────
# 1. Test VL JSON Extraction Logic
# ──────────────────────────────────────────────────────────────────────────────

def test_extract_json_from_vl_direct():
    text = '{"elements": [{"label": "button", "box_2d": [10, 20, 30, 40]}]}'
    res = extract_json_from_vl(text)
    assert isinstance(res, dict)
    assert res["elements"][0]["label"] == "button"


def test_extract_json_from_vl_markdown():
    text = """Some conversational text...
```json
{"elements": [{"label": "input", "box_2d": [50, 60, 70, 80]}]}
```
More text..."""
    res = extract_json_from_vl(text)
    assert isinstance(res, dict)
    assert res["elements"][0]["label"] == "input"


def test_extract_json_from_vl_brackets():
    text = """Conversation prefix...
[
    {"label": "link", "box_2d": [100, 110, 120, 130]}
]
Conversation suffix..."""
    res = extract_json_from_vl(text)
    assert isinstance(res, list)
    assert res[0]["label"] == "link"


def test_extract_json_from_vl_coordinates_fallback():
    text = "Found matching box: <|box_start|>(10,20,30,40)<|box_end|>"
    res = extract_json_from_vl(text)
    assert isinstance(res, list)
    assert len(res) == 1
    assert res[0]["box_2d"] == [10, 20, 30, 40]


def test_extract_json_from_vl_invalid():
    text = "Not JSON at all, no coordinates."
    res = extract_json_from_vl(text)
    assert res is None


# ──────────────────────────────────────────────────────────────────────────────
# 2. Test Goal Queueing Sequential Execution & Locking
# ──────────────────────────────────────────────────────────────────────────────

@patch("services.proactive_suggestion_engine.ask_ai_general")
@patch("services.assistant_manager.assistant")
def test_goal_queueing_sequential(mock_assistant, mock_ask_ai):
    agent = ExecutiveAgent()
    
    # Mock conversational progress update directly to avoid extra LLM queries
    agent._generate_conversational_progress_update = MagicMock(return_value="Starting task")

    # Mock ConversationManager generate_execution_response to prevent completion LLM calls
    from core.conversation_manager import get_conversation_manager
    get_conversation_manager().generate_execution_response = MagicMock(return_value="Goal completed successfully.")

    # Mock _get_next_action to return goal_completed when task_queue is empty, avoiding visual planner calls
    original_get_next_action = agent._get_next_action
    def mock_get_next_action(goal, ui_state):
        if not goal.task_queue:
            return {"action": "goal_completed", "parameters": {}}, None
        return original_get_next_action(goal, ui_state)
    agent._get_next_action = mock_get_next_action

    # Mock planning responses for two goals
    plans = [
        # Goal 1 plan
        json.dumps({
            "reasoning_summary": "Task 1 preparation",
            "tasks": ["task 1"],
            "question": None
        }),
        # Goal 2 plan
        json.dumps({
            "reasoning_summary": "Task 2 preparation",
            "tasks": ["task 2"],
            "question": None
        })
    ]
    
    with open("debug_calls.txt", "w") as f:
        f.write("Starting test_goal_queueing_sequential\n")

    def ask_ai_side_effect(*args, **kwargs):
        prompt = str(args[0])
        with open("debug_calls.txt", "a") as f:
            f.write(f"\n--- ask_ai_general called. Prompt snippet: {prompt[:150]} ---\n")
            f.write(f"Remaining plans: {len(plans)}\n")
        if plans:
            ret = plans.pop(0)
            with open("debug_calls.txt", "a") as f:
                f.write(f"Returning plan: {ret}\n")
            return ret
        with open("debug_calls.txt", "a") as f:
            f.write("No more plans left! Raising StopIteration\n")
        raise StopIteration("No more plans left")
        
    mock_ask_ai.side_effect = ask_ai_side_effect
    
    # Mock speech and executor
    mock_speech = MagicMock()
    mock_speech.speak.side_effect = lambda t, e=None: e.set() if e else None
    mock_assistant.speech = mock_speech
    
    mock_executor = MagicMock()
    mock_assistant.executor = mock_executor

    # Simulate slow workflow execution for Goal 1
    g1_started = False
    g2_started_concurrently = False

    with patch("core.workflow_planner.build_workflow") as mock_build, \
         patch("core.workflow_engine.execute_workflow") as mock_exec:
         
         mock_build.return_value = [{"step_id": 1, "type": "DUMMY", "depends_on": []}]
         
         def mock_exec_impl(wf, executor, context):
             nonlocal g1_started, g2_started_concurrently
             g1_started = True
             
             # Check if Goal 2 is running while we are in Goal 1
             active_goals = [
                 g for g in agent.goals.values()
                 if g.status in ("PLANNING", "RUNNING")
             ]
             if len(active_goals) > 1:
                 g2_started_concurrently = True
                 
             time.sleep(0.5)
             context.set_status(1, "DONE")
             return {}
             
         mock_exec.side_effect = mock_exec_impl

         # Queue Goal 1
         g1 = agent.set_goal("First Goal")
         # Queue Goal 2 immediately while Goal 1 is starting
         g2 = agent.set_goal("Second Goal")

         # Let it execute
         timeout = time.time() + 5.0
         while g2.status in ("PENDING", "PLANNING", "RUNNING") and time.time() < timeout:
             time.sleep(0.1)

         with open("debug_calls.txt", "a") as f:
             f.write(f"\nFinal status check:\n")
             f.write(f"g1.status: {g1.status}\n")
             f.write(f"g2.status: {g2.status}\n")
             f.write(f"g2_started_concurrently: {g2_started_concurrently}\n")

         assert g1.status == "COMPLETED"
         assert g2.status == "COMPLETED"
         assert g2_started_concurrently is False


# ──────────────────────────────────────────────────────────────────────────────
# 3. Test Native App Launching & Focus Verification
# ──────────────────────────────────────────────────────────────────────────────

@patch("win32gui.GetForegroundWindow")
@patch("win32gui.GetWindowText")
@patch("win32process.GetWindowThreadProcessId")
@patch("win32api.OpenProcess")
@patch("win32process.GetModuleFileNameEx")
@patch("win32api.CloseHandle")
def test_verify_active_app(mock_close, mock_get_mod, mock_open_proc, mock_get_pid, mock_get_text, mock_get_fg):
    # Mock foreground window title and process name match
    mock_get_fg.return_value = 99999
    mock_get_text.return_value = "WhatsApp"
    mock_get_pid.return_value = (111, 222)
    mock_get_mod.return_value = "C:\\Windows\\System32\\WhatsApp.exe"
    
    assert verify_active_app("whatsapp") is True


@patch("actions.app_actions.focus_existing_window")
@patch("actions.app_actions.verify_active_app")
@patch("os.startfile")
def test_open_app_protocol_whatsapp(mock_startfile, mock_verify, mock_focus):
    # Case: Already open -> Focus exists
    mock_focus.return_value = True
    mock_verify.return_value = True
    
    res = open_app("whatsapp")
    assert res.success is True
    assert "Switched focus" in res.output

    # Case: Not open -> Launch via protocol
    mock_focus.return_value = False
    res = open_app("whatsapp")
    assert res.success is True
    mock_startfile.assert_called_with("whatsapp:")
