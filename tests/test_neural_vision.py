import pytest
from unittest.mock import patch, MagicMock
from PIL import Image
import json
import base64
import io

from services.screen_capture_service import ScreenCaptureService
from services.vision_manager import VisionManager, _latest_analysis
from core.llm_router import _get_conversation_context

@pytest.fixture
def mock_image():
    return Image.new("RGB", (100, 100), color="blue")

@patch("services.screen_capture_service.ImageGrab.grab")
@patch("services.screen_capture_service.win32api", create=True)
@patch("services.screen_capture_service.win32gui", create=True)
def test_screen_capture_primary(mock_win32gui, mock_win32api, mock_grab, mock_image):
    # Setup mocks
    mock_grab.return_value = mock_image
    mock_win32api.EnumDisplayMonitors.return_value = [None, None]
    mock_win32gui.GetForegroundWindow.return_value = 123
    mock_win32gui.GetWindowText.return_value = "Chrome Web Browser"

    result = ScreenCaptureService.capture_primary_monitor()
    
    assert "image" in result
    assert "image_b64" in result
    assert "metadata" in result
    assert result["metadata"]["resolution"] == [100, 100]
    assert result["metadata"]["active_application"] == "Chrome Web Browser"
    assert result["metadata"]["monitor_count"] == 2
    assert result["image_b64"].startswith("data:image/jpeg;base64,")

@patch("services.screen_capture_service.ImageGrab.grab")
@patch("services.screen_capture_service.win32gui", create=True)
def test_screen_capture_active_window(mock_win32gui, mock_grab, mock_image):
    mock_grab.return_value = mock_image
    mock_win32gui.GetForegroundWindow.return_value = 555
    mock_win32gui.GetWindowRect.return_value = (10, 20, 110, 120)
    mock_win32gui.GetWindowText.return_value = "VS Code Editor"

    result = ScreenCaptureService.capture_active_window()
    
    # Assert bbox parameter was called correctly
    mock_grab.assert_called_with(bbox=(10, 20, 110, 120))
    assert result["metadata"]["active_application"] == "VS Code Editor"

def test_vision_provider_switching():
    manager = VisionManager()
    assert manager.active_provider_name == "gemini"
    
    manager.set_provider("openai")
    assert manager.active_provider_name == "openai"
    
    manager.set_provider("local")
    assert manager.active_provider_name == "local"
    
    # Check invalid fallback/silent preserve
    manager.set_provider("invalid_provider")
    assert manager.active_provider_name == "local"

def test_structured_output_parsing():
    raw_valid_json = """
    ```json
    {
      "application": "Notepad",
      "screen_type": "text_editor",
      "visible_elements": ["textarea", "scrollbar"],
      "important_text": ["Hello World!"],
      "errors": [],
      "recommended_actions": ["Save the file"]
    }
    ```
    """
    parsed = VisionManager._parse_and_validate_json(raw_valid_json)
    assert parsed["application"] == "Notepad"
    assert parsed["screen_type"] == "text_editor"
    assert parsed["visible_elements"] == ["textarea", "scrollbar"]
    assert "Save the file" in parsed["recommended_actions"]

    # Verify parser robustness for invalid/partial JSON
    raw_invalid_json = "This is not a JSON object at all."
    parsed_fallback = VisionManager._parse_and_validate_json(raw_invalid_json)
    assert parsed_fallback["application"] == "unknown"
    assert parsed_fallback["visible_elements"] == []

@patch("services.vision_manager.emit_chain_event")
@patch("services.vision_manager.get_memory")
@patch("services.vision_manager.ScreenCaptureService.capture_primary_monitor")
def test_vision_pipeline_orchestration(mock_capture, mock_get_memory, mock_emit, mock_image):
    # Setup mock capture return
    mock_capture.return_value = {
        "image": mock_image,
        "image_b64": "data:image/jpeg;base64,mockb64",
        "metadata": {
            "resolution": [100, 100],
            "timestamp": "2026-06-24T00:00:00Z",
            "active_application": "Test App",
            "monitor_count": 1
        }
    }
    
    # Mock SQLite Logger
    mock_db = MagicMock()
    mock_get_memory.return_value = mock_db
    
    manager = VisionManager()
    
    # Mock the active provider
    mock_provider = MagicMock()
    mock_provider.analyze.return_value = json.dumps({
        "application": "Test App",
        "screen_type": "dashboard",
        "visible_elements": ["button"],
        "important_text": [],
        "errors": ["FatalException"],
        "recommended_actions": ["Fix it"]
    })
    manager.providers["gemini"] = mock_provider
    
    result = manager.capture_and_analyze(question="Find errors")
    
    assert result["application"] == "Test App"
    assert result["errors"] == ["FatalException"]
    mock_provider.analyze.assert_called_once()
    mock_db.log_vision_analysis.assert_called_once()
    mock_emit.assert_any_call("SCREEN_CAPTURED", {"image_b64": "data:image/jpeg;base64,mockb64", "metadata": mock_capture.return_value["metadata"]})
    mock_emit.assert_any_call("VISION_ANALYSIS_COMPLETED", {"analysis": result, "metrics": {
        "capture_duration_sec": pytest.approx(0, abs=5),
        "analysis_duration_sec": pytest.approx(0, abs=5),
        "token_usage": -1,
        "confidence": 0.95
    }})

@patch("services.vision_manager.VisionManager.get_screen_context")
@patch("memory.memory_manager.get_memory")
def test_vision_context_prompt_injection(mock_get_memory, mock_screen_context):
    mock_screen_context.return_value = {
        "application": "VS Code",
        "screen_type": "code_editor",
        "summary": "No summary available",
        "errors": ["IndentationError: unexpected indent"],
        "timestamp": "2026-06-25 00:00:00"
    }
    
    # Mock history returns empty to check only vision context
    mock_db = MagicMock()
    mock_db.history.recent.return_value = []
    mock_get_memory.return_value = mock_db
    
    context_str = _get_conversation_context()
    
    assert "Current Screen Context" in context_str
    assert "Application: VS Code" in context_str
    assert "IndentationError: unexpected indent" in context_str
