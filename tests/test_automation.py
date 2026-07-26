import pytest
from unittest.mock import patch, MagicMock, PropertyMock
import time
from PIL import Image

from automation.mouse_controller import MouseController, calculate_bezier_points
from automation.keyboard_controller import KeyboardController
from automation.window_controller import WindowController
from automation.safety_guard import SafetyGuard
from automation.action_validator import ActionValidator
from automation.rollback_manager import RollbackManager
from automation.automation_queue import AutomationQueue
from automation.automation_engine import AutomationEngine, AutomationAction, get_automation_engine
from vision.models import BoundingBox, VisualScene
from vision.ui_grounding import GroundedElement


# ── Mouse Controller Tests ───────────────────────────────────────────────────

@patch("automation.mouse_controller.pyautogui")
def test_mouse_controller_bezier_and_clicks(mock_pyautogui):
    mock_pyautogui.position.return_value = (100, 100)
    
    # Calculate bezier curves points
    points = calculate_bezier_points((100, 100), (200, 200), steps=10)
    assert len(points) == 11
    assert points[0] == (100, 100)
    assert points[-1] == (200, 200)
    
    # Check move and click
    mouse = MouseController(speed_multiplier=5.0)
    mouse.click(150, 150)
    
    # Check that pyautogui.moveTo was called at least 1 time
    assert mock_pyautogui.moveTo.called
    assert mock_pyautogui.click.called


# ── Keyboard Controller Tests ────────────────────────────────────────────────

@patch("automation.keyboard_controller.pyautogui")
def test_keyboard_controller_typing_and_paste(mock_pyautogui):
    kb = KeyboardController(typing_speed_multiplier=5.0)
    
    # Text typing
    kb.type_text("Hello")
    assert mock_pyautogui.write.call_count == 5
    
    # Hotkeys
    kb.send_shortcut(["ctrl", "c"])
    mock_pyautogui.hotkey.assert_called_with("ctrl", "c")


# ── Window Controller win32 Enumerator Mock ──────────────────────────────────

def test_window_controller():
    with patch("automation.window_controller.HAS_WIN32", True), \
         patch("automation.window_controller.win32gui") as mock_win32gui, \
         patch("automation.window_controller.win32process") as mock_win32proc:
         
         # Enumerate window callback mock
         def fake_enum(callback, extra):
             callback(123, None) # Hwnd 123
             callback(456, None) # Hwnd 456
         mock_win32gui.EnumWindows.side_effect = fake_enum
         mock_win32gui.IsWindowVisible.return_value = True
         
         # Side effect lambda to return window titles dynamically on repeat calls
         def fake_get_text(hwnd):
             if hwnd == 123:
                 return "Chrome Web Browser"
             elif hwnd == 456:
                 return "Spotify Desktop"
             return ""
         mock_win32gui.GetWindowText.side_effect = fake_get_text
         mock_win32proc.GetWindowThreadProcessId.return_value = (0, 9999)
         
         windows = WindowController.get_visible_windows()
         assert len(windows) == 2
         assert windows[0]["title"] == "Chrome Web Browser"
         assert windows[0]["hwnd"] == 123
         
         hwnd = WindowController.find_window_by_title("Spotify")
         assert hwnd == 456


# ── Safety Guard Bounds Verification ─────────────────────────────────────────

def test_safety_guard():
    # Primary resolution bounds check (e.g. 1920x1080)
    with patch("vision.coordinate_mapper.CoordinateMapper.get_physical_screen_resolution", return_value=(1920, 1080)):
         guard = SafetyGuard(confidence_threshold=0.8)
         
         # Safe coordinate
         assert guard.is_coordinate_safe(100, 200) is True
         # Out of bounds coordinate
         assert guard.is_coordinate_safe(2000, 50) is False
         
         # Blocked action due to low confidence
         assert guard.is_action_safe("click_element", (100, 100), confidence=0.7) is False
         # Safe action
         assert guard.is_action_safe("click_element", (100, 100), confidence=0.9) is True


# ── Action Validator Grounding Checks ────────────────────────────────────────

@patch("core.vision_manager.VisionManager.ground_scene")
def test_action_validator(mock_ground):
    e1 = GroundedElement("btn_12", "Submit", "button", BoundingBox(10, 10, 100, 30), (60, 25), "", 0.9)
    mock_ground.return_value = [e1]
    
    # 1. Unchanged position
    status, pt = ActionValidator.validate_and_update("btn_12", "Submit", (60, 25))
    assert status == "valid"
    assert pt == (60, 25)
    
    # 2. Shifted position
    e1_shifted = GroundedElement("btn_12", "Submit", "button", BoundingBox(50, 10, 100, 30), (100, 25), "", 0.9)
    mock_ground.return_value = [e1_shifted]
    
    status, pt = ActionValidator.validate_and_update("btn_12", "Submit", (60, 25))
    assert status == "moved"
    assert pt == (100, 25)
    
    # 3. Disappeared
    mock_ground.return_value = []
    status, pt = ActionValidator.validate_and_update("btn_12", "Submit", (60, 25))
    assert status == "disappeared"


# ── Rollback Manager Tests ───────────────────────────────────────────────────

def test_rollback_manager():
    mock_kb = MagicMock()
    rb = RollbackManager(mock_kb)
    
    # Rollback input_text using Ctrl+A + Backspace shortcuts
    rb.log_action("input_text", {"text": "hello"})
    ok = rb.execute_rollback()
    assert ok is True
    mock_kb.send_shortcut.assert_called_with(["ctrl", "a"])
    mock_kb.press_key.assert_called_with("backspace")


# ── Automation Queue Priorities ──────────────────────────────────────────────

def test_automation_queue():
    q = AutomationQueue()
    q.enqueue("Task low", priority=10)
    q.enqueue("Task high", priority=1)
    
    t1 = q.next_task()
    assert t1 == "Task high"
    t2 = q.next_task()
    assert t2 == "Task low"
    
    # Queue size empty
    assert q.size == 0


# ── End-To-End Automation Pipeline ───────────────────────────────────────────

@patch("automation.automation_engine.yaml.safe_load")
@patch("automation.automation_engine.os.path.exists", return_value=True)
@patch("core.vision_manager.VisionManager.ground_scene")
@patch("automation.mouse_controller.pyautogui")
def test_automation_engine_pipeline(mock_pyautogui, mock_ground, mock_exists, mock_yaml):
    mock_yaml.return_value = {
        "mouse_speed_multiplier": 5.0,
        "typing_speed_multiplier": 5.0,
        "retry_count": 1,
        "safety_coordinate_threshold": 0.8
    }
    mock_pyautogui.position.return_value = (50, 50)
    
    e1 = GroundedElement("btn_12", "Submit Button", "button", BoundingBox(10, 10, 100, 30), (60, 25), "", 0.9)
    mock_ground.return_value = [e1]
    
    engine = AutomationEngine()
    
    # Dispatch click AutomationAction
    action = AutomationAction(
        action_id="1",
        action_type="click_element",
        parameters={"element_id": "btn_12", "target": "Submit Button", "x": 60, "y": 25}
    )
    
    res = engine.execute_action(action)
    assert res["success"] is True
    assert mock_pyautogui.click.called
