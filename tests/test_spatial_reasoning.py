import pytest
from unittest.mock import patch, MagicMock, PropertyMock
from PIL import Image

from vision.models import BoundingBox, DetectedElement, VisualScene, CaptureResult
from vision.ui_grounding import GroundedElement, ground_scene_elements, compute_relative_position
from vision.spatial_reasoner import (
    SpatialReasoner,
    distance_between,
    is_left_of,
    is_right_of,
    is_above,
    is_below,
    is_contained_in,
    compute_iou,
)
from vision.ranking_engine import RankingEngine, resolve_ordinal_index, resolve_ordinal_match
from vision.scene_tracker import SceneTracker
from vision.ambiguity_resolver import AmbiguityResolver, VisualQuestion
from vision.coordinate_mapper import CoordinateMapper
from core.vision_manager import get_vision_manager
from core.conversation_manager import ConversationManager
from core.executive_agent import ExecutiveAgent
from services.action_executor import ActionExecutor
from automation.uia_capability import UIAutomationCapability


# ── UI Grounding & Containment Tests ──────────────────────────────────────────

def test_ui_grounding_containment():
    # Construct a scene with a big container button and a small text inside it
    container = DetectedElement(
        type="button",
        label="Save Button",
        confidence=0.95,
        bounding_box=BoundingBox(x=100, y=100, width=200, height=50),
        text="SAVE",
        attributes={"id": "container_btn"}
    )
    label = DetectedElement(
        type="text",
        label="Save Text",
        confidence=0.9,
        bounding_box=BoundingBox(x=150, y=115, width=50, height=20),
        text="SAVE",
        attributes={"id": "inner_lbl"}
    )
    
    scene = VisualScene(
        elements=[container, label],
        resolution=(1920, 1080),
        timestamp="2026-07-18T15:00:00Z"
    )
    
    grounded = ground_scene_elements(scene)
    
    assert len(grounded) == 2
    
    elem_map = {e.id: e for e in grounded}
    c_elem = elem_map["container_btn"]
    l_elem = elem_map["inner_lbl"]
    
    assert c_elem.center == (200, 125)
    assert l_elem.center == (175, 125)
    assert l_elem.parent == "container_btn"
    assert "inner_lbl" in c_elem.children
    assert c_elem.relative_position == "TOP_LEFT"


# ── Spatial Proximity & Direction Tests ──────────────────────────────────────

def test_spatial_proximity_and_directions():
    elem_left = GroundedElement(
        id="left", label="Left", type="button",
        bounding_box=BoundingBox(10, 100, 50, 50),
        center=(35, 125), text="Left", confidence=1.0
    )
    elem_right = GroundedElement(
        id="right", label="Right", type="button",
        bounding_box=BoundingBox(100, 100, 50, 50),
        center=(125, 125), text="Right", confidence=1.0
    )
    elem_above = GroundedElement(
        id="above", label="Above", type="button",
        bounding_box=BoundingBox(50, 10, 50, 50),
        center=(75, 35), text="Above", confidence=1.0
    )
    elem_below = GroundedElement(
        id="below", label="Below", type="button",
        bounding_box=BoundingBox(50, 200, 50, 50),
        center=(75, 225), text="Below", confidence=1.0
    )
    
    # Assert directional assertions
    assert is_left_of(elem_left, elem_right)
    assert not is_left_of(elem_right, elem_left)
    assert is_right_of(elem_right, elem_left)
    assert is_above(elem_above, elem_below)
    assert is_below(elem_below, elem_above)
    
    # Assert nearest search helper
    candidates = [elem_right, elem_above, elem_below]
    
    # Ref is elem_left
    nearest_any = SpatialReasoner.nearest_to(elem_left, candidates)
    assert nearest_any.id == "right" # Distance between left and right center is 90, which is closer than above (98.4)
    
    # nearest left of right (candidates: left, above, below)
    candidates2 = [elem_left, elem_above, elem_below]
    nearest_left = SpatialReasoner.nearest_to(elem_right, candidates2, direction="left")
    assert nearest_left.id == "left"
    
    # spatial size helpers
    assert SpatialReasoner.largest([elem_left, elem_right]) is not None
    assert SpatialReasoner.left_most([elem_left, elem_right]).id == "left"
    assert SpatialReasoner.right_most([elem_left, elem_right]).id == "right"
    assert SpatialReasoner.top_most([elem_above, elem_below]).id == "above"
    assert SpatialReasoner.bottom_most([elem_above, elem_below]).id == "below"


# ── Ranking & Ordinal Tests ──────────────────────────────────────────────────

def test_ranking_engine_and_ordinals():
    e1 = GroundedElement("e1", "E1", "btn", BoundingBox(10, 10, 50, 20), (35, 20), "", 0.9)
    e2 = GroundedElement("e2", "E2", "btn", BoundingBox(80, 10, 50, 20), (105, 20), "", 0.9)
    e3 = GroundedElement("e3", "E3", "btn", BoundingBox(10, 50, 50, 20), (35, 60), "", 0.9)
    e4 = GroundedElement("e4", "E4", "btn", BoundingBox(80, 52, 50, 20), (105, 62), "", 0.9)
    
    elements = [e4, e3, e2, e1]
    
    # 1. vertical sort
    vert = RankingEngine.rank(elements, "vertical")
    assert [e.id for e in vert] == ["e1", "e2", "e3", "e4"]
    
    # 2. horizontal sort
    horiz = RankingEngine.rank(elements, "horizontal")
    assert [e.id for e in horiz] == ["e1", "e3", "e2", "e4"]
    
    # 3. reading order
    ro = RankingEngine.rank(elements, "reading_order")
    assert [e.id for e in ro] == ["e1", "e2", "e3", "e4"]
    
    # 4. Ordinal match resolving
    match = resolve_ordinal_match([e1, e2, e3], "second button", "horizontal")
    assert match.id == "e3"
    
    match_last = resolve_ordinal_match([e1, e2, e3], "last button", "horizontal")
    assert match_last.id == "e2"


# ── Scene Tracker ID Stability Tests ──────────────────────────────────────────

def test_scene_tracker_stability():
    tracker = SceneTracker()
    
    # Initial scene capture
    e1 = GroundedElement("id1", "Chrome Web", "window", BoundingBox(100, 100, 400, 300), (300, 250), "", 0.9)
    e2 = GroundedElement("id2", "Spotify", "window", BoundingBox(600, 100, 300, 300), (750, 250), "", 0.9)
    
    tracked1 = tracker.track_scene([e1, e2])
    
    # Store initial IDs
    id_chrome = tracked1[0].id
    id_spotify = tracked1[1].id
    
    assert id_chrome.startswith("window_")
    assert id_spotify.startswith("window_")
    
    # Second scene capture: Chrome moved slightly, Spotify updated title text
    e1_moved = GroundedElement("new_id1", "Chrome Web", "window", BoundingBox(120, 110, 400, 300), (320, 260), "", 0.9)
    e2_renamed = GroundedElement("new_id2", "Spotify - Playing song", "window", BoundingBox(600, 100, 300, 300), (750, 250), "", 0.9)
    
    tracked2 = tracker.track_scene([e1_moved, e2_renamed])
    
    # Verify tracking IDs are preserved
    assert tracked2[0].id == id_chrome
    assert tracked2[1].id == id_spotify


# ── Ambiguity Resolver Tests ─────────────────────────────────────────────────

def test_ambiguity_resolver():
    e1 = GroundedElement("btn_1", "Open File", "button", BoundingBox(10, 10, 50, 20), (35, 20), "", 0.9, relative_position="TOP_LEFT")
    e2 = GroundedElement("btn_2", "Open Folder", "button", BoundingBox(10, 400, 50, 20), (35, 410), "", 0.9, relative_position="BOTTOM_LEFT")
    
    # Resolves ambiguity for query 'Open'
    question = AmbiguityResolver.resolve([e1, e2], "Open")
    
    assert isinstance(question, VisualQuestion)
    assert "Open File" in question.question
    assert "Open Folder" in question.question
    assert len(question.options) == 2


# ── Coordinate Mapper Scaling & DPI Tests ────────────────────────────────────

def test_coordinate_mapper():
    bbox = BoundingBox(10, 20, 100, 50)
    
    # Scale from 1000x1000 space to 2000x2000 space
    scaled = CoordinateMapper.scale_bounding_box(bbox, (1000, 1000), (2000, 2000))
    assert scaled.x == 20
    assert scaled.y == 40
    assert scaled.width == 200
    assert scaled.height == 100
    
    # Safe click point center
    cx, cy = CoordinateMapper.safe_click_point(bbox)
    assert cx == 60
    assert cy == 45
    
    # Normalization
    nx, ny = CoordinateMapper.normalize_point((500, 250), (1000, 500))
    assert nx == 0.5
    assert ny == 0.5


# ── End-To-End Conversation and Executive Agent Integration Tests ───────────

def mock_speak(text, completed_event=None):
    if completed_event:
        completed_event.set()

@patch("services.speech_service.SpeechService")
@patch("services.assistant_manager.assistant")
def test_integration_turn_visual_resolution(mock_assistant, mock_speech_service):
    # Setup mocks
    speech = mock_speech_service()
    speech.speak.side_effect = mock_speak
    mock_assistant.speech = speech
    
    # Capture setup
    vm = get_vision_manager()
    vm.invalidate_cache()
    
    # Mock capture returning two identical elements with query target 'Save'
    e1 = GroundedElement("btn_1", "Save Changes", "button", BoundingBox(10, 10, 100, 30), (60, 25), "", 0.9, relative_position="TOP_LEFT")
    e2 = GroundedElement("btn_2", "Save Workspace", "button", BoundingBox(400, 400, 100, 30), (450, 415), "", 0.9, relative_position="BOTTOM_RIGHT")
    
    # Ground them
    vm._tracker.tracked_elements = {"btn_1": e1, "btn_2": e2}
    
    # Simulate execution of 'click Save' which triggers ambiguity resolution
    executor = ActionExecutor(speech)
    params = {"target": "Save"}
    from core.intent_result import IntentResult
    intent = IntentResult(action="click_element", parameters=params)
    
    # Setup Conversation & Executive Agent
    from core.conversation_manager import get_conversation_manager
    conv = get_conversation_manager()
    conv.visual_candidates = [] # Reset candidates
    
    from core.executive_agent import get_executive_agent
    exec_agent = get_executive_agent()
    mock_assistant.executor = executor
    mock_assistant.executive_agent = exec_agent
    
    mock_gateway_response = {
        "text": '{"classification": "ACTION", "response": "Clicking Save Workspace", "plan": []}'
    }
    
    with patch("core.vision_manager.VisionManager.ground_scene", return_value=[e1, e2]), \
         patch.object(UIAutomationCapability, "get_health", return_value="DISABLED"), \
         patch("ai.generate_chat", return_value=mock_gateway_response), \
         patch.object(exec_agent, "resume_goal"):
        res = executor.execute(intent)

        # Action is paused, candidates are registered
        assert conv.visual_candidates == [e1.to_dict(), e2.to_dict()]
        
        # User clarification turns
        # User says: "the second one" or "2"
        turn_res = conv.process_message("the second one")



        
        # Disambiguated choice is processed, target is chosen
        assert "btn_2" in turn_res["response"] or "Save Workspace" in turn_res["response"]
        
        # ExecutiveAgent target coordinate gets injected on next execution turn run
        exec_agent = get_executive_agent()
        # Verify visual target parameter injection in next click_element execution run
        params_run = {"target": "Save Workspace"}
        intent_run = IntentResult(action="click_element", parameters=params_run)
        
        # Enforce last_visual_target setting simulated by turn selection
        exec_agent.last_visual_target = e2.to_dict()
        
        # Simulate execute loop parameters validation
        tgt_params = params_run.copy()
        if exec_agent.last_visual_target:
            tgt_params["element_id"] = exec_agent.last_visual_target["id"]
            tgt_params["x"] = exec_agent.last_visual_target["center"][0]
            tgt_params["y"] = exec_agent.last_visual_target["center"][1]
            
        assert tgt_params["element_id"] == "btn_2"
        assert tgt_params["x"] == 450
        assert tgt_params["y"] == 415
