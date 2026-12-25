"""
Comprehensive tests for LLM Gateway failover, error classification, xAI integration,
and Cloud Mode local model exclusion.
tests/providers/test_llm_gateway_failover.py
"""

import os
import pytest
from unittest.mock import MagicMock, patch

from providers.llm.gateway import (
    classify_provider_error,
    generate_chat,
    generate_vision,
    _get_fallback_queue,
    set_provider_cooldown,
    is_provider_available,
    reset_provider_cooldowns,
    health_check,
    RoutingPolicy,
)
from providers.llm.factory import get_provider
from providers.llm.xai_provider import XAIProvider


@pytest.fixture(autouse=True)
def clean_cooldowns():
    reset_provider_cooldowns()
    yield
    reset_provider_cooldowns()


# ===========================================================================
# 1. Error Classification (Part 8)
# ===========================================================================

def test_error_classification_all_categories():
    cases = [
        (Exception("HTTP 401: Unauthorized API key"), "AUTH_FAILURE", 401),
        (Exception("HTTP 403: Forbidden access"), "FORBIDDEN", 403),
        (Exception("HTTP 404: model_not_found"), "MODEL_NOT_FOUND", 404),
        (Exception("HTTP 408: Request Timeout"), "TIMEOUT", 408),
        (Exception("HTTP 429: Rate limit exceeded quota"), "RATE_LIMIT", 429),
        (Exception("HTTP 500: Internal server error"), "SERVER_ERROR", 500),
        (Exception("HTTP 502: Bad Gateway"), "BAD_GATEWAY", 502),
        (Exception("HTTP 503: Service Unavailable"), "UNAVAILABLE", 503),
        (Exception("HTTP 504: Gateway Timeout"), "GATEWAY_TIMEOUT", 504),
        (Exception("WinError 10061: Connection refused to 127.0.0.1"), "ENDPOINT_UNAVAILABLE", 0),
        (Exception("DNS resolution failed: name resolution error"), "NETWORK_FAILURE", 0),
        (Exception("Request timed out after 30s"), "TIMEOUT", 408),
        (Exception("JSON decode error: invalid JSON response"), "INVALID_RESPONSE", 0),
    ]

    for exc, expected_type, expected_status in cases:
        err_type, http_status = classify_provider_error(exc)
        assert err_type == expected_type, f"Failed for {exc}: got {err_type}, expected {expected_type}"
        assert http_status == expected_status, f"Failed status for {exc}: got {http_status}, expected {expected_status}"


# ===========================================================================
# 2. Local Qwen Excluded in Cloud Mode (Part 9)
# ===========================================================================

def test_cloud_mode_excludes_local_models_for_chat_and_vision(monkeypatch):
    monkeypatch.setenv("SAM_LLM_MODE", "CLOUD")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("XAI_API_KEY", "test-xai-key")

    # Chat fallback queue must not contain local models
    queue_chat = _get_fallback_queue(policy=RoutingPolicy.CLOUD_AGENT)
    assert "local" not in queue_chat
    assert "local_1" not in queue_chat
    assert "local_2" not in queue_chat
    assert "ollama" not in queue_chat
    assert queue_chat[0] == "openrouter"

    # Vision fallback queue in CLOUD mode must NOT default to local models
    queue_vision = _get_fallback_queue(policy=RoutingPolicy.LOCAL_VISION_AGENT)
    assert "local" not in queue_vision
    assert "local_1" not in queue_vision
    assert "local_2" not in queue_vision
    assert queue_vision[0] == "gemini"


def test_cloud_mode_health_check_does_not_probe_local(monkeypatch):
    monkeypatch.setenv("SAM_LLM_MODE", "CLOUD")
    with patch("providers.llm.gateway.get_provider") as mock_get_provider:
        mock_p = MagicMock()
        mock_p.health.return_value = True
        mock_get_provider.return_value = mock_p

        results = health_check()
        assert results["local"] is False
        # get_provider should NOT be called with "local"
        calls = [c[0][0] for c in mock_get_provider.call_args_list]
        assert "local" not in calls


# ===========================================================================
# 3. Provider Failover Architecture (Part 7, 11, 12)
# ===========================================================================

def test_immediate_failover_without_retry_or_sleep(monkeypatch):
    """
    If provider A returns 429, immediately moves to provider B.
    No second attempt on provider A.
    """
    monkeypatch.setenv("SAM_LLM_MODE", "CLOUD")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    mock_openrouter = MagicMock()
    mock_openrouter.chat.side_effect = Exception("HTTP 429: Rate limit exceeded")

    mock_gemini = MagicMock()
    mock_gemini.chat.return_value = {
        "text": "Response from Gemini",
        "model": "gemini-2.5-flash",
        "usage": {"total_tokens": 15},
    }

    def fake_get_provider(name):
        if name == "openrouter":
            return mock_openrouter
        elif name == "gemini":
            return mock_gemini
        raise ValueError(f"Unknown: {name}")

    with patch("providers.llm.gateway.get_provider", side_effect=fake_get_provider):
        res = generate_chat("Hello", policy=RoutingPolicy.CLOUD_AGENT)

        # 1. OpenRouter called exactly once (MAX SAME PROVIDER ATTEMPTS = 1)
        assert mock_openrouter.chat.call_count == 1

        # 2. Gemini called immediately and returned success
        assert mock_gemini.chat.call_count == 1
        assert res["success"] is True
        assert res["provider"] == "gemini"
        assert res["model"] == "gemini-2.5-flash"
        assert res["text"] == "Response from Gemini"

        # 3. OpenRouter is now in cooldown for future requests
        assert is_provider_available("openrouter") is False


def test_cooldown_does_not_block_fallback(monkeypatch):
    """
    Cooldown placed on failing provider does NOT block immediate fallback to next provider.
    """
    monkeypatch.setenv("SAM_LLM_MODE", "CLOUD")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("XAI_API_KEY", "test-xai-key")

    mock_openrouter = MagicMock()
    mock_openrouter.chat.side_effect = Exception("HTTP 429: Quota exceeded")

    mock_gemini = MagicMock()
    mock_gemini.chat.side_effect = Exception("HTTP 503: Service Unavailable")

    mock_xai = MagicMock()
    mock_xai.chat.return_value = {
        "text": "Response from Grok",
        "model": "grok-2-latest",
        "usage": {"total_tokens": 20},
    }

    def fake_get_provider(name):
        if name == "openrouter":
            return mock_openrouter
        elif name == "gemini":
            return mock_gemini
        elif name == "xai":
            return mock_xai
        raise ValueError(f"Unknown: {name}")

    with patch("providers.llm.gateway.get_provider", side_effect=fake_get_provider):
        res = generate_chat("Test Prompt", policy=RoutingPolicy.CLOUD_AGENT)
        assert res["success"] is True
        assert res["provider"] == "xai"
        assert res["text"] == "Response from Grok"

        # Both OpenRouter and Gemini entered cooldown
        assert is_provider_available("openrouter") is False
        assert is_provider_available("gemini") is False


# ===========================================================================
# 4. xAI / Grok Provider Integration (Part 10)
# ===========================================================================

def test_xai_provider_factory_and_chat(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "xai-test-secret-key")
    monkeypatch.setenv("XAI_MODEL", "grok-2-latest")

    provider = get_provider("xai")
    assert isinstance(provider, XAIProvider)
    assert provider.default_model == "grok-2-latest"

    # Also supports alias 'grok'
    provider_grok = get_provider("grok")
    assert isinstance(provider_grok, XAIProvider)

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "model": "grok-2-latest",
        "choices": [{"message": {"content": "Hello from Grok"}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9},
    }

    with patch("requests.post", return_value=mock_response):
        out = provider.chat("Hello Grok")
        assert out["text"] == "Hello from Grok"
        assert out["model"] == "grok-2-latest"
        assert out["provider"] == "xai"
        assert "latency_ms" in out


def test_gateway_profile_precedence_cloud_mode_vs_unified_multimodal_and_strict_offline(monkeypatch):
    """Unambiguous precedence: env SAM_LLM_MODE=CLOUD overrides settings.json UNIFIED_MULTIMODAL; explicit STRICT_OFFLINE stays offline."""
    monkeypatch.delenv("SAM_MODEL_PROFILE", raising=False)
    monkeypatch.delenv("SAM_REASONING_FALLBACK_ORDER", raising=False)
    monkeypatch.delenv("SAM_VISION_FALLBACK_ORDER", raising=False)
    monkeypatch.setenv("SAM_LLM_MODE", "CLOUD")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    unified_settings = {
        "llm": {
            "provider": "OPENROUTER",
            "mode": "LOCAL_FIRST",
            "model_profile": "UNIFIED_MULTIMODAL",
            "allow_cloud_fallback": True,
            "paid_fallback_enabled": False,
        }
    }
    with patch("config.settings.load_settings", return_value=unified_settings):
        # 1. Explicit env SAM_LLM_MODE=CLOUD beats settings.json UNIFIED_MULTIMODAL
        q_chat = _get_fallback_queue(policy=RoutingPolicy.CLOUD_AGENT)
        q_vis = _get_fallback_queue(policy=RoutingPolicy.LOCAL_VISION_AGENT)
        assert "local_1" not in q_chat and "local_2" not in q_chat
        assert "local_1" not in q_vis and "local_2" not in q_vis
        assert q_chat[0] == "openrouter"
        assert q_vis[0] == "gemini"

        with patch("providers.llm.gateway.get_provider") as mock_get_provider:
            hc = health_check()
            assert hc["local"] is False
            assert "local" not in [c[0][0] for c in mock_get_provider.call_args_list]

        # 2. Explicit env SAM_MODEL_PROFILE=UNIFIED_MULTIMODAL enables Profile B local_1
        monkeypatch.setenv("SAM_MODEL_PROFILE", "UNIFIED_MULTIMODAL")
        q_prof_b = _get_fallback_queue(policy=RoutingPolicy.CLOUD_AGENT)
        assert q_prof_b[0] == "local_1"

        # 3. STRICT_OFFLINE strictly blocks cloud even with keys + SAM_LLM_MODE=CLOUD
        monkeypatch.setenv("SAM_MODEL_PROFILE", "STRICT_OFFLINE")
        q_offline = _get_fallback_queue(policy=RoutingPolicy.CLOUD_AGENT)
        assert "openrouter" not in q_offline
        assert "gemini" not in q_offline
        assert "local_1" in q_offline
