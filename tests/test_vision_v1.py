import pytest
from unittest.mock import patch, MagicMock, PropertyMock
from PIL import Image
import numpy as np
import time

from vision.models import BoundingBox, DetectedElement, VisualScene, CaptureResult
from vision.object_cache import ObjectCache
from vision.providers.base_provider import VisionProviderBase
from vision.providers.gemini_provider import GeminiVisionProvider
from vision.providers.ollama_provider import OllamaVisionProvider
from core.vision_manager import VisionManager, get_vision_manager


# ── Fixtures ───────────────────────────────────────────────────────────────

@pytest.fixture
def mock_image():
    return Image.new("RGB", (100, 100), color="blue")


@pytest.fixture
def mock_capture_result(mock_image):
    return CaptureResult(
        image=mock_image,
        numpy_array=np.array(mock_image),
        timestamp="2026-07-18T12:00:00Z",
        resolution=(100, 100),
    )


class DummyVisionProvider(VisionProviderBase):
    def __init__(self):
        self.analyze_calls = []
        self.answer_calls = []
        self.find_element_calls = []

    def analyze(self, image: Image.Image, prompt: str) -> str:
        self.analyze_calls.append((image, prompt))
        return """{
            "application": "Chrome",
            "screen_type": "web_browser",
            "summary": "Google Search page displaying AI assistant info",
            "visible_elements": [
                {"type": "button", "label": "Search", "confidence": 0.9, "bounding_box": {"x": 10, "y": 10, "width": 50, "height": 20}, "text": "Search"},
                {"type": "text", "label": "Result Title", "confidence": 0.95, "bounding_box": {"x": 10, "y": 40, "width": 80, "height": 15}, "text": "Buddy Neural Vision"}
            ],
            "important_text": ["Buddy Neural Vision"],
            "errors": [],
            "ocr_text": "Buddy Neural Vision Google Search"
        }"""

    def answer(self, question: str, image: Image.Image) -> str:
        self.answer_calls.append((question, image))
        return f"Answer for: {question}"

    def find_element(self, image: Image.Image, query: str) -> list:
        self.find_element_calls.append((image, query))
        return [
            DetectedElement(
                type="button",
                label="Submit",
                confidence=0.85,
                bounding_box=BoundingBox(5, 5, 40, 20),
                text="Submit",
            )
        ]


# ── Models tests ───────────────────────────────────────────────────────────

def test_models_serialization():
    bbox = BoundingBox(10, 20, 30, 40)
    assert bbox.center == (25, 40)
    assert bbox.area == 1200
    assert bbox.to_dict() == {"x": 10, "y": 20, "width": 30, "height": 40}

    bbox_from = BoundingBox.from_dict({"x": 5, "y": 5, "width": 5, "height": 5})
    assert bbox_from.x == 5
    assert bbox_from.width == 5

    elem = DetectedElement(
        type="button",
        label="Click Me",
        confidence=0.98,
        bounding_box=bbox,
        text="Click Me",
        attributes={"color": "blue"},
    )
    d = elem.to_dict()
    assert d["label"] == "Click Me"
    assert d["bounding_box"] == {"x": 10, "y": 20, "width": 30, "height": 40}
    assert d["attributes"]["color"] == "blue"

    elem_from = DetectedElement.from_dict(d)
    assert elem_from.type == "button"
    assert elem_from.bounding_box.width == 30

    scene = VisualScene(
        elements=[elem],
        summary="A test screen",
        ocr_text="Hello World",
        resolution=(800, 600),
        timestamp="2026-07-18 12:00:00",
        provider="dummy",
    )
    sd = scene.to_dict()
    assert sd["summary"] == "A test screen"
    assert len(sd["elements"]) == 1
    assert sd["elements"][0]["label"] == "Click Me"

    scene_from = VisualScene.from_dict(sd)
    assert scene_from.summary == "A test screen"
    assert len(scene_from.elements) == 1
    assert scene_from.elements[0].label == "Click Me"
    assert scene_from.resolution == (800, 600)
    assert scene_from.provider == "dummy"

    # Filter/find methods on VisualScene
    assert len(scene_from.get_elements_by_type("button")) == 1
    assert len(scene_from.get_elements_by_type("text")) == 0
    assert scene_from.get_element_by_label("Click Me") is not None
    assert scene_from.get_element_by_label("click me") is not None
    assert scene_from.get_element_by_label("nonexistent") is None


# ── Cache tests ───────────────────────────────────────────────────────────

def test_object_cache():
    cache = ObjectCache(ttl_seconds=1.0)
    assert not cache.is_valid
    assert cache.cached_scene is None

    scene = VisualScene(summary="Test scene")
    key = cache.make_context_key("app", "title", "url")
    cache.put(key, scene)

    assert cache.is_valid
    assert cache.cached_scene is not None
    assert cache.cached_scene.summary == "Test scene"

    # Context key match
    assert cache.get(key) is not None
    assert cache.get(cache.make_context_key("app", "title", "url")) is not None
    assert cache.get(cache.make_context_key("app", "title2", "url")) is None  # context change

    # TTL expiry
    time.sleep(1.1)
    assert not cache.is_valid
    assert cache.get(key) is None

    # Invalidation
    cache.put(key, scene)
    assert cache.is_valid
    cache.invalidate()
    assert not cache.is_valid
    assert cache.get(key) is None


# ── Screen capture tests ───────────────────────────────────────────────────

@patch("vision.screen_capture.ScreenCaptureService.capture_primary_monitor")
def test_screen_capture_wrapper(mock_capture, mock_image):
    mock_capture.return_value = {
        "image": mock_image,
        "metadata": {
            "resolution": [100, 100],
            "timestamp": "2026-07-18T12:00:00Z",
            "active_application": "Chrome",
            "monitor_count": 1,
        },
    }
    from vision.screen_capture import capture_entire_screen
    res = capture_entire_screen()
    assert isinstance(res, CaptureResult)
    assert res.resolution == (100, 100)
    assert res.timestamp == "2026-07-18T12:00:00Z"
    assert res.image == mock_image
    assert isinstance(res.numpy_array, np.ndarray)


# ── VisionManager tests ─────────────────────────────────────────────────────

@patch("core.vision_manager.capture_entire_screen")
@patch("core.vision_manager.get_vision_manager")
@patch("memory.memory_manager.get_memory")
def test_vision_manager_orchestration(mock_get_memory, mock_get_vm, mock_capture, mock_capture_result):
    mock_db = MagicMock()
    mock_get_memory.return_value = mock_db
    mock_capture.return_value = mock_capture_result

    mgr = VisionManager(provider_name="dummy")
    dummy = DummyVisionProvider()
    mgr.register_provider("dummy", dummy)
    mgr.set_provider("dummy")

    assert mgr.active_provider_name == "dummy"

    # describe_screen (not cached)
    scene = mgr.describe_screen("What is this?")
    assert scene.summary == "Google Search page displaying AI assistant info"
    assert scene.provider == "dummy"
    assert len(scene.elements) == 2
    assert scene.elements[0].label == "Search"
    assert scene.elements[0].bounding_box.width == 50
    assert scene.ocr_text == "Buddy Neural Vision Google Search"

    # describe_screen (cached)
    scene2 = mgr.describe_screen("What is this?")
    assert scene2 == scene  # Identical cached object
    assert len(dummy.analyze_calls) == 1  # Only 1 actual call to provider

    # find_element
    elems = mgr.find_element("Submit button")
    assert len(elems) == 1
    assert elems[0].label == "Submit"
    assert elems[0].bounding_box.x == 5

    # answer_visual_question
    ans = mgr.answer_visual_question("What is on screen?")
    assert ans == "Answer for: What is on screen?"

    # Context formatting helpers
    cached_ctx = mgr.get_cached_context()
    assert cached_ctx is not None
    assert cached_ctx["summary"] == "Google Search page displaying AI assistant info"
    assert len(cached_ctx["elements"]) == 2
    assert cached_ctx["ocr_text"] == "Buddy Neural Vision Google Search"

    planner_ctx = mgr.get_planner_context()
    assert "Visual Context" in planner_ctx
    assert "Summary: Google Search" in planner_ctx
    assert "[1] button: 'Search'" in planner_ctx
    assert "OCR Text" in planner_ctx


# ── Integration tests ──────────────────────────────────────────────────────

@patch("core.desktop_context_manager.get_desktop_context_manager")
def test_desktop_context_manager_integration(mock_dcm_func):
    dcm = MagicMock()
    dcm.get_desktop_context.return_value = {
        "foreground_app": "Chrome",
        "window_title": "Google Search",
        "browser_url": "https://google.com",
    }
    mock_dcm_func.return_value = dcm

    mgr = get_vision_manager()
    dummy = DummyVisionProvider()
    mgr.register_provider("dummy", dummy)
    mgr.set_provider("dummy")
    mgr.invalidate_cache()

    # Capture some visual scene
    with patch("core.vision_manager.capture_entire_screen") as mock_cap:
        mock_cap.return_value = CaptureResult(
            image=Image.new("RGB", (10, 10)),
            timestamp="2026-07-18T12:00:00Z",
            resolution=(10, 10),
        )
        scene = mgr.describe_screen()

    # Now verify context plugins in desktop context manager can access this
    from core.desktop_context_manager import DesktopContextManager
    dcm_instance = DesktopContextManager()

    # Use patch to mock the cached_scene directly since global singleton is used
    with patch.object(ObjectCache, "cached_scene", new_callable=PropertyMock) as mock_cached:
        mock_cached.return_value = scene
        assert dcm_instance.current_screen_summary == "Google Search page displaying AI assistant info"
        assert len(dcm_instance.visible_objects) == 2
        assert dcm_instance.visible_text == ["Buddy Neural Vision Google Search"]
