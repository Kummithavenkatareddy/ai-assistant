"""
Unit tests for providers/llm/gateway.py and provider routing precedence.
"""

from unittest.mock import MagicMock, patch
from providers.llm.gateway import (
    generate_chat,
    RoutingPolicy,
    is_provider_available,
    set_provider_cooldown,
    reset_provider_cooldowns
)


def test_llm_gateway_cooldown_mechanics():
    """Verify provider cooldown prevents calling unavailable providers."""
    reset_provider_cooldowns()
    assert is_provider_available("gemini") is True

    set_provider_cooldown("gemini", duration_seconds=60.0, reason="Rate limit")
    assert is_provider_available("gemini") is False

    reset_provider_cooldowns()
    assert is_provider_available("gemini") is True


def test_llm_gateway_generate_chat_mocked():
    """Verify generate_chat returns normalized response dictionary."""
    mock_provider = MagicMock()
    mock_provider.chat.return_value = {"content": "Mocked LLM Response", "model": "mock-model"}

    with patch("providers.llm.gateway.get_provider", return_value=mock_provider):
        res = generate_chat("Hello AI", policy=RoutingPolicy.CLOUD_AGENT)
        assert res is not None
        assert "latency" in res
        assert res["content"] == "Mocked LLM Response"
