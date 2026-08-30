import pytest
import os
import json
from unittest.mock import MagicMock, patch
from PIL import Image

from core.exceptions import LocalInferenceError
from core.intent_result import IntentResult
from core.llm_router import route_intent, switch_profile
import core.local_model_engine
from core.local_model_engine import LocalModelEngine, get_local_model_engine

# ---------------------------------------------------------------------------
# Pytest Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def mock_imports():
    """Mock imports of torch, transformers, openvino, and hardware memory to decouple tests."""
    with patch("core.local_model_engine._import_torch") as mock_torch_import, \
         patch("core.local_model_engine._import_transformers") as mock_trans_import, \
         patch("core.local_model_engine._import_openvino_genai", return_value=(None, None)), \
         patch("core.hardware_inspector.get_memory_budget", return_value={"free_ram_gb": 16.0, "free_vram_gb": 0.0, "has_cuda": False}):
         
         # Setup mock torch
         mock_torch = MagicMock()
         mock_torch.float16 = "float16"
         mock_torch.float32 = "float32"
         mock_torch.cuda.is_available.return_value = True
         
         class OutOfMemoryError(Exception):
             pass
         mock_torch.cuda.OutOfMemoryError = OutOfMemoryError
         
         # Mock no_grad context manager
         class NoGradCtx:
             def __enter__(self): pass
             def __exit__(self, exc_type, exc_val, exc_tb): pass
         mock_torch.no_grad = NoGradCtx
         
         mock_torch_import.return_value = mock_torch
         
         # Setup mock transformers classes
         mock_model_class = MagicMock()
         mock_tokenizer_class = MagicMock()
         mock_processor_class = MagicMock()
         
         mock_trans_import.return_value = (mock_model_class, mock_tokenizer_class, mock_processor_class)
         
         yield {
             "torch": mock_torch,
             "model_class": mock_model_class,
             "tokenizer_class": mock_tokenizer_class,
             "processor_class": mock_processor_class,
         }


@pytest.fixture
def clean_engine():
    """Provides a freshly reset LocalModelEngine singleton instance for each test."""
    core.local_model_engine._instance = None
    engine = get_local_model_engine()
    yield engine
    core.local_model_engine._instance = None


# ---------------------------------------------------------------------------
# Test Cases
# ---------------------------------------------------------------------------

def test_profile_loading_balanced_7b(clean_engine, mock_imports):
    """Verify that BALANCED_7B correctly loads separate text/vision models (split mode)."""
    engine = clean_engine
    assert engine.profile_name == "BALANCED_7B"
    assert engine.profile_type == "split"
    
    # Trigger model load
    engine.load_models()
    assert engine.is_loaded is True
    assert engine._planner_model is not None
    assert engine._vision_model is not None
    
    # Assert model files loaded from paths configured in profile
    mock_imports["tokenizer_class"].from_pretrained.assert_any_call(
        "./models/Qwen2.5-7B-Instruct-int4", trust_remote_code=True
    )
    mock_imports["processor_class"].from_pretrained.assert_any_call(
        "./models/Qwen2.5-VL-3B-Instruct-int4", trust_remote_code=True
    )


def test_profile_switching(clean_engine, mock_imports):
    """Verify engine profile switching unloads prior models and correctly sets unified structure."""
    engine = clean_engine
    
    # Switch to UNIFIED_7B_VL (unified type)
    engine.switch_profile("UNIFIED_7B_VL")
    assert engine.profile_name == "UNIFIED_7B_VL"
    assert engine.profile_type == "unified"
    assert engine.is_loaded is True
    
    # In unified mode, text planner and vision model point to the same instance
    assert engine._planner_model is engine._vision_model
    mock_imports["processor_class"].from_pretrained.assert_called_with(
        "./models/Qwen2.5-VL-7B-int4", trust_remote_code=True
    )
    
    # Switch to ECO_3B
    engine.switch_profile("ECO_3B")
    assert engine.profile_name == "ECO_3B"
    assert engine.profile_type == "unified"
    assert engine.is_loaded is True


def test_text_reasoning_local_success(clean_engine, mock_imports):
    """Verify text reasoning query resolves locally and is parsed as a valid IntentResult."""
    engine = clean_engine
    
    # Mock tokenizer output decoding
    mock_tokenizer_instance = mock_imports["tokenizer_class"].from_pretrained.return_value
    mock_tokenizer_instance.decode.return_value = (
        '[{"action": "whatsapp_send", "contact": "Suhas", "message": "hello from Buddy"}]'
    )
    
    prompt = "Send a WhatsApp message to Suhas"
    res_str = engine.generate_plan(prompt)
    assert "whatsapp_send" in res_str
    
    # Verify the router properly encapsulates the output
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.local_model_engine.get_local_model_engine", return_value=engine):
            intent = route_intent(prompt)
            assert isinstance(intent, IntentResult)
            assert intent.action == "whatsapp_send"
            assert intent.parameters["contact"] == "Suhas"
            assert intent.source == "local"


def test_screenshot_element_grounding_local_success(clean_engine, mock_imports):
    """Verify local screenshot element grounding returns valid coordinates parsed from output."""
    engine = clean_engine
    
    mock_processor_instance = mock_imports["processor_class"].from_pretrained.return_value
    mock_processor_instance.decode.return_value = json.dumps({
        "visible_elements": [
            {
                "type": "button",
                "label": "Send",
                "confidence": 0.85,
                "bounding_box": {"x": 500, "y": 600, "width": 80, "height": 40}
            }
        ],
        "application": "WhatsApp",
        "screen_type": "chat_window"
    })
    
    img = Image.new("RGB", (1024, 768), color="blue")
    res = engine.analyze_image(img, "Locate the send button")
    
    assert isinstance(res, dict)
    assert "visible_elements" in res
    elements = res["visible_elements"]
    assert len(elements) == 1
    assert elements[0]["label"] == "Send"
    assert elements[0]["bounding_box"]["x"] == 500
    assert elements[0]["bounding_box"]["y"] == 600


def test_cloud_fallback_on_local_inference_error(clean_engine, mock_imports):
    """Verify that if LocalModelEngine raises LocalInferenceError, LLMRouter falls back transparently."""
    engine = clean_engine
    
    with patch.object(engine, "generate_plan", side_effect=LocalInferenceError("Simulation of local failure")):
        with patch("core.llm_router._rule_engine.match", return_value=None):
            with patch("core.local_model_engine.get_local_model_engine", return_value=engine):
                # Set default provider to ollama (which triggers ollama -> gemini fallback)
                with patch.dict("os.environ", {"AI_PROVIDER": "ollama"}):
                    with patch("core.llm_router.ask_gemini") as mock_gemini:
                        mock_gemini.return_value = {
                            "action": "whatsapp_send",
                            "contact": "Suhas",
                            "message": "cloud message"
                        }
                        
                        # Router call
                        res = route_intent("Send message to Suhas")
                        
                        assert isinstance(res, IntentResult)
                        assert res.action == "whatsapp_send"
                        assert res.parameters["message"] == "cloud message"
                        assert res.source == "gemini"
                        assert res.fallback_count == 2
                        mock_gemini.assert_called_once()


def test_cloud_fallback_on_openrouter(clean_engine, mock_imports):
    """Verify that on OpenRouter provider selection, local failure routes to OpenRouter cloud fallback."""
    engine = clean_engine
    
    with patch.object(engine, "generate_plan", side_effect=LocalInferenceError("OOM / GPU failure")):
        with patch("core.llm_router._rule_engine.match", return_value=None):
            with patch("core.local_model_engine.get_local_model_engine", return_value=engine):
                # Set provider to openrouter
                with patch.dict("os.environ", {"AI_PROVIDER": "openrouter"}):
                    with patch("ai.generate_chat") as mock_gen_chat:
                        mock_gen_chat.return_value = {
                            "text": '[{"action": "whatsapp_send", "contact": "Suhas", "message": "cloud openrouter response"}]'
                        }
                        
                        res = route_intent("Send message to Suhas")
                        
                        assert isinstance(res, IntentResult)
                        assert res.action == "whatsapp_send"
                        assert res.parameters["message"] == "cloud openrouter response"
                        assert res.source == "openrouter"
                        assert res.fallback_count == 1
                        mock_gen_chat.assert_called_once()
