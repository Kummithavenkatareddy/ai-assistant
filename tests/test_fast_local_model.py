import os
import sys
import json
import logging
import pytest
from unittest.mock import MagicMock, patch

from core.local_model_engine import (
    FastLocalRuntime,
    HeavyLocalRuntime,
    LocalModelEngine,
    LocalModelEngineState,
    clean_thinking_tags,
    get_local_model_engine,
    _load_config,
)
from core.exceptions import LocalInferenceError
from core.intent_result import IntentResult
from core.llm_router import route_intent
from ai.gateway import generate_chat, generate_vision, health_check, RoutingPolicy
from ai.providers.local_provider import LocalProvider


@pytest.fixture
def reset_local_engine():
    """Reset LocalModelEngine singleton state before and after test."""
    import core.local_model_engine
    core.local_model_engine._instance = None
    yield
    core.local_model_engine._instance = None


def test_1_config_loads_fast_and_heavy_tiers():
    """Verify models_config.json properly configures both fast_local and heavy_local tiers."""
    cfg = _load_config()
    assert "fast_local" in cfg
    assert "heavy_local" in cfg
    assert cfg["fast_local"]["model"] == "Qwen3-1.7B-int4-ov"
    assert "qwen3-1.7b-int4-ov" in cfg["fast_local"]["path"].lower()
    assert cfg["heavy_local"]["model"] == "Qwen2.5-VL-7B-int4"
    assert "qwen2.5-vl-7b-int4" in cfg["heavy_local"]["path"].lower()


def test_2_fast_local_runtime_initialization(reset_local_engine):
    """Verify FastLocalRuntime initializes and handles load_and_warmup."""
    mock_pipeline = MagicMock()
    mock_pipeline.generate.return_value = "OK."
    mock_tok = MagicMock()
    mock_tok.apply_chat_template.return_value = "formatted_prompt"
    mock_pipeline.get_tokenizer.return_value = mock_tok
    mock_ov_genai = MagicMock()
    mock_ov_genai.LLMPipeline.return_value = mock_pipeline
    mock_ov = MagicMock()
    mock_ov.Core.return_value.available_devices = ["GPU", "CPU"]

    with patch("core.local_model_engine._import_openvino_genai", return_value=(mock_ov_genai, mock_ov)), \
         patch("os.path.exists", return_value=True):
        runtime = FastLocalRuntime()
        assert runtime.state == LocalModelEngineState.IDLE
        assert runtime.is_loaded is False

        runtime.load_and_warmup()
        assert runtime.state == LocalModelEngineState.READY
        assert runtime.is_loaded is True
        mock_pipeline.generate.assert_called_once()  # Warmup executed


def test_3_fast_local_runtime_generates_and_cleans_think_tags(reset_local_engine):
    """Verify FastLocalRuntime generates response and strips <think> tags."""
    mock_pipeline = MagicMock()
    mock_pipeline.generate.return_value = "<think>\nThinking internally...\n</think>\n\nHello, world!"
    mock_tok = MagicMock()
    mock_tok.apply_chat_template.return_value = "formatted_prompt"
    mock_pipeline.get_tokenizer.return_value = mock_tok
    mock_ov_genai = MagicMock()
    mock_ov_genai.LLMPipeline.return_value = mock_pipeline
    mock_ov = MagicMock()

    with patch("core.local_model_engine._import_openvino_genai", return_value=(mock_ov_genai, mock_ov)), \
         patch("os.path.exists", return_value=True):
        runtime = FastLocalRuntime()
        out = runtime.generate("Hello", system_prompt="Be concise.")
        assert out == "Hello, world!"
        assert "<think>" not in out


def test_4_fast_local_model_residency(reset_local_engine):
    """Verify repeated requests reuse the same resident pipeline without reloading."""
    mock_pipeline = MagicMock()
    mock_pipeline.generate.return_value = "Response"
    mock_tok = MagicMock()
    mock_tok.apply_chat_template.return_value = "prompt"
    mock_pipeline.get_tokenizer.return_value = mock_tok
    mock_ov_genai = MagicMock()
    mock_ov_genai.LLMPipeline.return_value = mock_pipeline

    with patch("core.local_model_engine._import_openvino_genai", return_value=(mock_ov_genai, MagicMock())), \
         patch("os.path.exists", return_value=True):
        runtime = FastLocalRuntime()
        runtime.load_and_warmup()
        pipeline_instance = runtime._pipeline

        runtime.generate("Prompt 1")
        runtime.generate("Prompt 2")
        runtime.generate("Prompt 3")

        # Pipeline must be instantiated only once
        assert mock_ov_genai.LLMPipeline.call_count == 1
        assert runtime._pipeline is pipeline_instance


def test_5_heavy_local_model_independence(reset_local_engine):
    """Verify HeavyLocalRuntime remains independent from FastLocalRuntime."""
    engine = get_local_model_engine()
    assert hasattr(engine, "fast_runtime")
    assert hasattr(engine, "heavy_runtime")
    assert engine.fast_runtime.model_name != engine.heavy_runtime.model_name
    assert "1.7B" in engine.fast_runtime.model_name
    assert "VL" in engine.heavy_runtime.model_name


def test_6_simple_chat_routes_to_fast_local(reset_local_engine):
    """Verify simple chat routes to FAST_LOCAL tier via LocalProvider."""
    engine = get_local_model_engine()
    with patch.object(engine.fast_runtime, "generate", return_value="Fast local response") as mock_fast, \
         patch.object(engine.heavy_runtime, "generate_plan") as mock_heavy:
        
        provider = LocalProvider()
        res = provider.chat(prompt="Hello", system_instruction="Friendly")

        assert res["text"] == "Fast local response"
        assert res["tier"] == "FAST_LOCAL"
        assert "Qwen3" in res["model"]
        mock_fast.assert_called_once()
        mock_heavy.assert_not_called()


def test_7_vision_routes_to_heavy_local(reset_local_engine):
    """Verify vision analysis strictly routes to HEAVY_LOCAL tier."""
    engine = get_local_model_engine()
    with patch.object(engine.heavy_runtime, "analyze_image", return_value={"application": "calc"}) as mock_heavy_vision, \
         patch.object(engine.fast_runtime, "generate") as mock_fast:

        provider = LocalProvider()
        res = provider.vision(prompt="Describe", image_data=b"image_bytes")

        assert res["tier"] == "HEAVY_LOCAL"
        assert "Qwen2.5-VL" in res["model"]
        mock_heavy_vision.assert_called_once()
        mock_fast.assert_not_called()


def test_8_complex_reasoning_routes_to_heavy_local(reset_local_engine):
    """Verify complex reasoning with tier='heavy' routes to HEAVY_LOCAL."""
    engine = get_local_model_engine()
    with patch.object(engine.heavy_runtime, "generate_plan", return_value="Heavy plan") as mock_heavy, \
         patch.object(engine.fast_runtime, "generate") as mock_fast:

        provider = LocalProvider()
        res = provider.chat(prompt="Complex multi-step plan", tier="heavy")

        assert res["text"] == "Heavy plan"
        assert res["tier"] == "HEAVY_LOCAL"
        assert "Qwen2.5-VL" in res["model"]
        mock_heavy.assert_called_once()
        mock_fast.assert_not_called()


def test_9_deterministic_action_bypasses_llm(reset_local_engine):
    """Verify deterministic commands are handled by RuleEngine with NO LLM invocation."""
    engine = get_local_model_engine()
    with patch.object(engine.fast_runtime, "generate") as mock_fast, \
         patch.object(engine.heavy_runtime, "generate_plan") as mock_heavy, \
         patch("ai.generate_chat") as mock_cloud:

        # Deterministic command matching rule engine
        intent = route_intent("open chrome")

        assert intent.action in ("open_chrome", "open_app")
        assert intent.matched_by == "rule_engine"
        mock_fast.assert_not_called()
        mock_heavy.assert_not_called()
        mock_cloud.assert_not_called()


def test_10_fast_local_failure_triggers_cloud_fallback(reset_local_engine):
    """Verify Fast Local failure cascades to cloud fallback rather than crashing."""
    engine = get_local_model_engine()
    with patch.object(engine.fast_runtime, "generate", side_effect=LocalInferenceError("Fast model OOM")):
        with patch("ai.generate_chat") as mock_cloud_chat, \
             patch("core.llm_router._rule_engine.match", return_value=None):
            
            mock_cloud_chat.return_value = {
                "text": '[{"action": "browser_open", "url": "https://google.com"}]',
                "provider": "openrouter"
            }

            intent = route_intent("navigate to google.com")
            assert intent.action == "browser_open"
            assert intent.source == "openrouter"
            assert intent.fallback_count == 1
            mock_cloud_chat.assert_called_once()


def test_11_provider_logging_identifies_fast_local_and_heavy_local(caplog, reset_local_engine):
    """Verify logs explicitly identify FAST_LOCAL and HEAVY_LOCAL tiers without mislabeling."""
    mock_fast_pipe = MagicMock()
    mock_fast_pipe.generate.return_value = "Fast text"
    mock_heavy_pipe = MagicMock()
    mock_heavy_pipe.generate.return_value = "Heavy plan"

    mock_ov_genai = MagicMock()
    mock_ov_genai.LLMPipeline.return_value = mock_fast_pipe
    mock_ov_genai.VLMPipeline.return_value = mock_heavy_pipe

    with patch("core.local_model_engine._import_openvino_genai", return_value=(mock_ov_genai, MagicMock())), \
         patch("os.path.exists", return_value=True):
        engine = get_local_model_engine()
        engine.fast_runtime.load_and_warmup()
        engine.heavy_runtime.load_models()

        with caplog.at_level(logging.INFO):
            engine.generate_fast("Test fast")
            assert "tier=FAST_LOCAL" in caplog.text
            assert "model=Qwen3-1.7B-int4-ov" in caplog.text
            assert "OPENROUTER_REQUEST" not in caplog.text

        caplog.clear()
        with caplog.at_level(logging.INFO):
            engine.generate_plan("Test heavy")
            assert "tier=HEAVY_LOCAL" in caplog.text
            assert "model=Qwen2.5-VL-7B-int4" in caplog.text
            assert "OPENROUTER_REQUEST" not in caplog.text


def test_12_health_reporting_distinguishes_tiers(reset_local_engine):
    """Verify health reporting distinguishes fast_local, heavy_local, openrouter, and gemini."""
    with patch("ai.providers.factory.get_provider") as mock_get_provider:
        mock_p = MagicMock()
        mock_p.health.return_value = True
        mock_get_provider.return_value = mock_p

        report = health_check()
        assert "fast_local" in report
        assert "heavy_local" in report
        assert "openrouter" in report
        assert "gemini" in report
