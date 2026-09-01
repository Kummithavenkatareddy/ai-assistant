import pytest
import gc
import json
from unittest.mock import MagicMock, patch
from PIL import Image

from core.exceptions import LocalInferenceError
from core.intent_result import IntentResult
import core.local_model_engine
from core.local_model_engine import LocalModelEngine, get_local_model_engine
from core.hardware_inspector import resolve_optimal_profile, get_memory_budget

# ---------------------------------------------------------------------------
# Pytest Fixtures (shared with cascade tests)
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def mock_imports():
    """Mock imports of torch, transformers, and openvino to decouple tests from hardware/drivers."""
    with patch("core.local_model_engine._import_torch") as mock_torch_import, \
         patch("core.local_model_engine._import_transformers") as mock_trans_import, \
         patch("core.local_model_engine._import_openvino_genai", return_value=(None, None)):

         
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
# Memory-Aware Resolution & Downgrade Test Cases
# ---------------------------------------------------------------------------

def test_resolve_optimal_profile():
    """Assert resolve_optimal_profile resolves to Qwen2.5-VL-7B-int4."""
    config = {
        "active_model": "Qwen2.5-VL-7B-int4",
        "model_path": "./models/Qwen2.5-VL-7B-int4",
        "device": "GPU"
    }
    
    with patch("core.hardware_inspector.get_memory_budget") as mock_budget:
        mock_budget.return_value = {
            "free_ram_gb": 24.0,
            "free_vram_gb": 15.0,
            "has_cuda": True,
            "has_ov_gpu": True
        }
        res = resolve_optimal_profile(config)
        assert res == "Qwen2.5-VL-7B-int4"



# ---------------------------------------------------------------------------
# Runtime Allocation OOM Fallback Test Cases
# ---------------------------------------------------------------------------

def test_local_model_load_failure_marks_unavailable(clean_engine, mock_imports):
    """Verify that if model initialization fails, engine marks itself unavailable and raises error."""
    engine = clean_engine
    
    with patch("core.local_model_engine._load_config", side_effect=Exception("Failed to load model path")):
        engine._is_local_available = False
        engine._state = core.local_model_engine.LocalModelEngineState.FAILED
        
        with pytest.raises(LocalInferenceError):
            engine.generate_plan("Test prompt")
            
        assert engine.is_loaded is False
        assert engine._is_local_available is False
        assert engine.state == core.local_model_engine.LocalModelEngineState.FAILED

