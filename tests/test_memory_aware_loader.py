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

def test_resolve_optimal_profile_auto_heavy():
    """Assert AUTO selects HEAVY_14B when memory budget is large."""
    config = {
        "active_profile": "AUTO",
        "memory_safety_headroom_gb": 2.0,
        "profiles": {
            "HEAVY_14B": {"min_vram_gb": 12.0, "min_ram_gb": 20.0},
            "BALANCED_7B": {"min_vram_gb": 8.0, "min_ram_gb": 12.0},
            "UNIFIED_7B_VL": {"min_vram_gb": 6.0, "min_ram_gb": 10.0},
            "ECO_3B": {"min_vram_gb": 3.5, "min_ram_gb": 6.0}
        }
    }
    
    with patch("core.hardware_inspector.get_memory_budget") as mock_budget:
        mock_budget.return_value = {
            "free_ram_gb": 24.0,
            "free_vram_gb": 15.0,
            "has_cuda": True
        }
        res = resolve_optimal_profile(config)
        assert res == "HEAVY_14B"


def test_resolve_optimal_profile_auto_balanced():
    """Assert AUTO selects BALANCED_7B when memory budget is medium."""
    config = {
        "active_profile": "AUTO",
        "memory_safety_headroom_gb": 2.0,
        "profiles": {
            "HEAVY_14B": {"min_vram_gb": 12.0, "min_ram_gb": 20.0},
            "BALANCED_7B": {"min_vram_gb": 8.0, "min_ram_gb": 12.0},
            "UNIFIED_7B_VL": {"min_vram_gb": 6.0, "min_ram_gb": 10.0},
            "ECO_3B": {"min_vram_gb": 3.5, "min_ram_gb": 6.0}
        }
    }
    
    with patch("core.hardware_inspector.get_memory_budget") as mock_budget:
        # 11 GB VRAM - 2 GB headroom = 9 GB effective (fails HEAVY, fits BALANCED)
        mock_budget.return_value = {
            "free_ram_gb": 16.0,
            "free_vram_gb": 11.0,
            "has_cuda": True
        }
        res = resolve_optimal_profile(config)
        assert res == "BALANCED_7B"


def test_resolve_optimal_profile_auto_eco_low_ram():
    """Assert AUTO selects ECO_3B on host RAM when CUDA is unavailable and RAM is low."""
    config = {
        "active_profile": "AUTO",
        "memory_safety_headroom_gb": 2.0,
        "profiles": {
            "HEAVY_14B": {"min_vram_gb": 12.0, "min_ram_gb": 20.0},
            "BALANCED_7B": {"min_vram_gb": 8.0, "min_ram_gb": 12.0},
            "UNIFIED_7B_VL": {"min_vram_gb": 6.0, "min_ram_gb": 10.0},
            "ECO_3B": {"min_vram_gb": 3.5, "min_ram_gb": 6.0}
        }
    }
    
    with patch("core.hardware_inspector.get_memory_budget") as mock_budget:
        # No CUDA. 8.5 GB RAM - 2.0 GB headroom = 6.5 GB effective (only fits ECO_3B)
        mock_budget.return_value = {
            "free_ram_gb": 8.5,
            "free_vram_gb": 0.0,
            "has_cuda": False
        }
        res = resolve_optimal_profile(config)
        assert res == "ECO_3B"


def test_profile_downgrade_fallback():
    """Verify that requesting HEAVY_14B when memory limits are exceeded automatically downgrades to BALANCED_7B."""
    config = {
        "active_profile": "HEAVY_14B",
        "memory_safety_headroom_gb": 2.0,
        "profiles": {
            "HEAVY_14B": {"min_vram_gb": 12.0, "min_ram_gb": 20.0},
            "BALANCED_7B": {"min_vram_gb": 8.0, "min_ram_gb": 12.0},
            "UNIFIED_7B_VL": {"min_vram_gb": 6.0, "min_ram_gb": 10.0},
            "ECO_3B": {"min_vram_gb": 3.5, "min_ram_gb": 6.0}
        }
    }
    
    with patch("core.hardware_inspector.get_memory_budget") as mock_budget:
        # Fails HEAVY_14B limits (requires 14GB VRAM or 22GB RAM). Fits BALANCED_7B.
        mock_budget.return_value = {
            "free_ram_gb": 16.0,
            "free_vram_gb": 11.0,
            "has_cuda": True
        }
        res = resolve_optimal_profile(config)
        assert res == "BALANCED_7B"


# ---------------------------------------------------------------------------
# Runtime Allocation OOM Fallback Test Cases
# ---------------------------------------------------------------------------

def test_runtime_oom_step_down(clean_engine, mock_imports):
    """Verify engine steps down sequentially on runtime OOM load failures until one succeeds."""
    engine = clean_engine
    torch_mock = mock_imports["torch"]
    oom_exception = torch_mock.cuda.OutOfMemoryError
    
    call_history = []
    
    def mock_load_split(*args, **kwargs):
        call_history.append(engine.profile_name)
        raise oom_exception("CUDA OOM split models")
        
    def mock_load_unified(*args, **kwargs):
        call_history.append(engine.profile_name)
        if engine.profile_name != "ECO_3B":
            raise oom_exception("CUDA OOM unified model")
        # Succeed for ECO_3B
        pass

    engine._load_split_models = mock_load_split
    engine._load_unified_model = mock_load_unified

    # Start active profile as BALANCED_7B manually
    engine._profile_name = "BALANCED_7B"
    engine._profile = engine._config["profiles"]["BALANCED_7B"]
    engine._models_loaded = False
    
    engine.load_models()
    
    # Check that it tried split BALANCED_7B -> failed -> UNIFIED_7B_VL -> failed -> ECO_3B -> succeeded
    assert call_history == ["BALANCED_7B", "UNIFIED_7B_VL", "ECO_3B"]
    assert engine.profile_name == "ECO_3B"
    assert engine.is_loaded is True
    assert engine._is_local_available is True


def test_runtime_oom_all_fail(clean_engine, mock_imports):
    """Verify that if all profiles fail to load due to OOM, engine marks itself unavailable and raises error."""
    engine = clean_engine
    torch_mock = mock_imports["torch"]
    oom_exception = torch_mock.cuda.OutOfMemoryError
    
    def mock_load_split(*args, **kwargs):
        raise oom_exception("OOM split")
        
    def mock_load_unified(*args, **kwargs):
        raise oom_exception("OOM unified")

    engine._load_split_models = mock_load_split
    engine._load_unified_model = mock_load_unified

    # Start at ECO_3B so there is no smaller profile
    engine._profile_name = "ECO_3B"
    engine._profile = engine._config["profiles"]["ECO_3B"]
    engine._models_loaded = False
    
    # Assert LocalInferenceError is raised
    with pytest.raises(LocalInferenceError) as exc_info:
        engine.load_models()
        
    assert "Failed to allocate memory" in str(exc_info.value)
    assert engine.is_loaded is False
    assert engine._is_local_available is False
