"""
Tests for OpenRouter routing, model availability, 404 handling, and fallback behavior.
"""

import json
import pytest
import requests
from unittest.mock import patch, MagicMock

from ai.providers.openrouter_provider import (
    OpenRouterProvider,
    is_model_available,
    mark_model_unavailable,
    reset_model_availability,
    set_model_cooldown,
)
from config.settings import (
    get_openrouter_free_models,
    get_llm_providers_config,
    load_settings,
)


@pytest.fixture(autouse=True)
def clean_availability():
    reset_model_availability()
    yield
    reset_model_availability()


def test_configured_valid_model_normal_request():
    """TEST 10: Configured valid model (openrouter/free) completes normal request."""
    provider = OpenRouterProvider()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "choices": [{"message": {"content": "Hello from OpenRouter!"}}],
        "usage": {"total_tokens": 10}
    }

    with patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-or-test123"}), \
         patch("requests.post", return_value=mock_resp) as mock_post:
        res = provider.chat("Hello", model="openrouter/free", stream=False)

        assert res["text"] == "Hello from OpenRouter!"
        assert res["model"] == "openrouter/free"
        assert mock_post.call_count == 1
        payload = mock_post.call_args[1]["json"]
        assert payload["model"] == "openrouter/free"


def test_404_model_marked_unavailable_and_not_retried_repeatedly():
    """TEST 11 & 12: 404 model is marked unavailable and skipped on subsequent requests."""
    provider = OpenRouterProvider()

    mock_404 = MagicMock()
    mock_404.status_code = 404
    err_404 = requests.exceptions.HTTPError("404 Not Found", response=mock_404)

    with patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-or-test123"}), \
         patch("requests.post", side_effect=err_404) as mock_post:
        # First attempt with obsolete model
        with pytest.raises(requests.exceptions.HTTPError):
            provider.chat("test", model="obsolete-model:free", stream=False)

        assert mock_post.call_count == 1
        assert is_model_available("obsolete-model:free") is False

    # Second request with same model in candidate list: should be skipped before network request
    with patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-or-test123"}), \
         patch("requests.post") as mock_post_2:
        with pytest.raises(RuntimeError, match="All candidate OpenRouter chat models are unavailable"):
            provider.chat("test", model="obsolete-model:free", stream=False)

        # Zero network calls made because model was marked unavailable
        mock_post_2.assert_not_called()


def test_404_cascades_to_next_valid_openrouter_model():
    """TEST 13: 404 cascades to next valid OpenRouter route when available."""
    provider = OpenRouterProvider()

    mock_404 = MagicMock()
    mock_404.status_code = 404
    err_404 = requests.exceptions.HTTPError("404 Not Found", response=mock_404)

    mock_success = MagicMock()
    mock_success.status_code = 200
    mock_success.json.return_value = {
        "choices": [{"message": {"content": "Fallback success!"}}],
        "usage": {"total_tokens": 15}
    }

    with patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-or-test123"}), \
         patch("config.settings.get_openrouter_free_models", return_value=["bad-model:free", "openrouter/free"]), \
         patch("requests.post", side_effect=[err_404, mock_success]) as mock_post:
        res = provider.chat("test", stream=False)

        assert res["text"] == "Fallback success!"
        assert res["model"] == "openrouter/free"
        assert mock_post.call_count == 2
        assert is_model_available("bad-model:free") is False
        assert is_model_available("openrouter/free") is True


def test_429_retains_cooldown_behavior():
    """TEST 14: 429 rate limit sets model cooldown and aborts to trigger provider cooldown."""
    provider = OpenRouterProvider()

    mock_429 = MagicMock()
    mock_429.status_code = 429
    err_429 = requests.exceptions.HTTPError("429 Too Many Requests", response=mock_429)

    with patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-or-test123"}), \
         patch("requests.post", side_effect=err_429) as mock_post:
        with pytest.raises(requests.exceptions.HTTPError):
            provider.chat("test", model="openrouter/free", stream=False)

        assert mock_post.call_count == 1
        assert is_model_available("openrouter/free") is False


def test_timeout_retains_transient_retry_behavior():
    """TEST 15: Transient network timeout places model in temporary cooldown and cascades."""
    provider = OpenRouterProvider()

    mock_success = MagicMock()
    mock_success.status_code = 200
    mock_success.json.return_value = {
        "choices": [{"message": {"content": "Timeout fallback success!"}}],
        "usage": {"total_tokens": 12}
    }

    timeout_err = requests.exceptions.Timeout("Connection timed out")

    with patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-or-test123"}), \
         patch("config.settings.get_openrouter_free_models", return_value=["model-a", "model-b"]), \
         patch("requests.post", side_effect=[timeout_err, mock_success]) as mock_post:
        res = provider.chat("test", stream=False)

        assert res["text"] == "Timeout fallback success!"
        assert res["model"] == "model-b"
        assert mock_post.call_count == 2


def test_openrouter_free_configuration_accepted():
    """TEST 16: openrouter/free is the default configured model across settings."""
    free_models = get_openrouter_free_models()
    assert "openrouter/free" in free_models

    providers_cfg = get_llm_providers_config()
    assert providers_cfg["openrouter"]["model"] == "openrouter/free"


def test_no_known_obsolete_models_in_active_config():
    """TEST 17: Validates that retired/404 model IDs are absent from configuration files."""
    obsolete_ids = [
        "qwen/qwen3.8-27b:free",
        "nex-agi/nex-n2.5-mini:free",
        "liquid/lfm-2.5-2.6b:free",
    ]

    settings_data = load_settings()
    settings_str = json.dumps(settings_data)

    for obs in obsolete_ids:
        assert obs not in settings_str, f"Found obsolete model ID '{obs}' in settings.json"
