import os
import pytest
import logging
from unittest.mock import patch, MagicMock
import ai
from ai.gateway import (
    generate_chat,
    generate_vision,
    generate_embeddings,
    reset_provider_cooldowns,
    set_provider_cooldown,
    RoutingPolicy,
)
from services.proactive_suggestion_engine import ask_ai_general

@pytest.fixture(autouse=True)
def clean_gateway_state():
    reset_provider_cooldowns()
    yield
    reset_provider_cooldowns()

def test_1_normal_conversation_selects_openrouter_first():
    """TEST 1: Normal conversation selects OpenRouter first."""
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test_or_key", "GEMINI_API_KEY": "test_gemini_key", "AI_PROVIDER": "openrouter"}):
        with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat") as mock_or_chat, \
             patch("ai.providers.gemini_provider.GeminiProvider.chat") as mock_gemini_chat, \
             patch("ai.providers.local_provider.LocalProvider.chat") as mock_local_chat:
            
            mock_or_chat.return_value = {
                "text": "Hello, how can I help you?",
                "model": "google/gemma-4-31b-it:free",
                "usage": {"prompt_tokens": 10, "completion_tokens": 10}
            }

            res = generate_chat(prompt="Hello", policy=RoutingPolicy.CLOUD_AGENT)
            
            assert res["provider"] == "openrouter"
            assert "gemma" in res["model"]
            mock_or_chat.assert_called_once()
            mock_gemini_chat.assert_not_called()
            mock_local_chat.assert_not_called()

def test_2_openrouter_fails_gemini_selected():
    """TEST 2: If OpenRouter fails, Gemini is selected."""
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test_or_key", "GEMINI_API_KEY": "test_gemini_key", "AI_PROVIDER": "openrouter"}):
        with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", side_effect=Exception("OpenRouter 500 Internal Error")) as mock_or_chat, \
             patch("ai.providers.gemini_provider.GeminiProvider.chat") as mock_gemini_chat, \
             patch("ai.providers.local_provider.LocalProvider.chat") as mock_local_chat:

            mock_gemini_chat.return_value = {
                "text": "Hello from Gemini!",
                "model": "gemini-2.5-flash",
                "usage": {"prompt_tokens": 10, "completion_tokens": 10}
            }

            res = generate_chat(prompt="Hello", policy=RoutingPolicy.CLOUD_AGENT)

            assert res["provider"] == "gemini"
            assert res["model"] == "gemini-2.5-flash"
            mock_or_chat.assert_called_once()
            mock_gemini_chat.assert_called_once()
            mock_local_chat.assert_not_called()

def test_3_normal_conversation_does_not_select_local_first():
    """TEST 3: Normal conversation does NOT select LocalProvider first and never cascades to local."""
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test_or_key", "GEMINI_API_KEY": "test_gemini_key", "AI_PROVIDER": "openrouter"}):
        with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", side_effect=Exception("OpenRouter Down")) as mock_or_chat, \
             patch("ai.providers.gemini_provider.GeminiProvider.chat", side_effect=Exception("Gemini Down")) as mock_gemini_chat, \
             patch("ai.providers.local_provider.LocalProvider.chat") as mock_local_chat:

            with pytest.raises(Exception) as exc_info:
                generate_chat(prompt="Hello", policy=RoutingPolicy.CLOUD_AGENT)

            assert "Gemini Down" in str(exc_info.value)
            mock_or_chat.assert_called_once()
            mock_gemini_chat.assert_called_once()
            mock_local_chat.assert_not_called()

def test_4_explicit_local_vision_selects_local_first():
    """TEST 4: Explicit local vision/action workload selects Local Qwen first."""
    mock_image = MagicMock()
    with patch.dict(os.environ, {"AI_PROVIDER": "openrouter"}):
        with patch("ai.providers.local_provider.LocalProvider.vision") as mock_local_vision, \
             patch("ai.providers.gemini_provider.GeminiProvider.vision") as mock_gemini_vision, \
             patch("ai.providers.openrouter_provider.OpenRouterProvider.vision") as mock_or_vision:

            mock_local_vision.return_value = {
                "text": '{"action": "click", "x": 100, "y": 200}',
                "model": "local-vl:Qwen2.5-VL-7B-int4",
                "usage": {}
            }

            res = generate_vision(prompt="find button", image_data=mock_image, policy=RoutingPolicy.LOCAL_VISION_AGENT)

            assert res["provider"] == "local"
            assert "Qwen2.5-VL" in res["model"]
            mock_local_vision.assert_called_once()
            mock_gemini_vision.assert_not_called()
            mock_or_vision.assert_not_called()

def test_5_openrouter_402_does_not_silently_route_to_local():
    """TEST 5: OpenRouter 402 does not cause unrelated requests to silently route to Local."""
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test_or_key", "GEMINI_API_KEY": "test_gemini_key", "AI_PROVIDER": "openrouter"}):
        with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", side_effect=Exception("402 Client Error: Payment Required")) as mock_or_chat, \
             patch("ai.providers.gemini_provider.GeminiProvider.chat") as mock_gemini_chat, \
             patch("ai.providers.local_provider.LocalProvider.chat") as mock_local_chat:

            mock_gemini_chat.return_value = {
                "text": "Gemini fallback after 402",
                "model": "gemini-2.5-flash",
                "usage": {}
            }

            # First request: encounters 402 on OpenRouter, falls back to Gemini
            res1 = generate_chat(prompt="First message", policy=RoutingPolicy.CLOUD_AGENT)
            assert res1["provider"] == "gemini"
            mock_or_chat.assert_called_once()
            mock_gemini_chat.assert_called_once()
            mock_local_chat.assert_not_called()

            # Second request: OpenRouter is in cooldown, routes directly to Gemini
            mock_or_chat.reset_mock()
            mock_gemini_chat.reset_mock()
            res2 = generate_chat(prompt="Second message", policy=RoutingPolicy.CLOUD_AGENT)
            assert res2["provider"] == "gemini"
            mock_or_chat.assert_not_called()
            mock_gemini_chat.assert_called_once()
            mock_local_chat.assert_not_called()

def test_6_proactive_engine_cloud_routing():
    """TEST 6: Proactive engine uses the intended cloud routing (OpenRouter -> Gemini)."""
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test_or_key", "GEMINI_API_KEY": "test_gemini_key", "AI_PROVIDER": "openrouter"}):
        with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat") as mock_or_chat, \
             patch("ai.providers.gemini_provider.GeminiProvider.chat") as mock_gemini_chat, \
             patch("ai.providers.local_provider.LocalProvider.chat") as mock_local_chat:

            mock_or_chat.return_value = {
                "text": '{"should_speak": false}',
                "model": "google/gemma-4-31b-it:free",
                "usage": {}
            }

            raw = ask_ai_general("Evaluate desktop context")
            assert '{"should_speak": false}' in raw
            mock_or_chat.assert_called_once()
            mock_gemini_chat.assert_not_called()
            mock_local_chat.assert_not_called()

def test_7_embedding_fallback_skips_local():
    """TEST 7: Embedding fallback skips local and remains unaffected."""
    with patch.dict(os.environ, {"GEMINI_API_KEY": "test_gemini_key", "AI_PROVIDER": "openrouter"}):
        with patch("ai.providers.gemini_provider.GeminiProvider.embeddings") as mock_gemini_emb, \
             patch("ai.providers.local_provider.LocalProvider.embeddings") as mock_local_emb:

            mock_gemini_emb.return_value = {
                "embedding": [0.1] * 384,
                "model": "gemini-embedding-001",
                "usage": {}
            }

            res = generate_embeddings(text="test embeddings", policy=RoutingPolicy.EMBEDDING)
            assert res["provider"] == "gemini"
            assert len(res["embedding"]) == 384
            mock_gemini_emb.assert_called_once()
            mock_local_emb.assert_not_called()

def test_8_no_api_keys_in_logs(caplog):
    """TEST 8: No API keys are exposed in logs."""
    fake_key = "sk-or-v1-abcdef1234567890abcdef1234567890"
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": fake_key, "GEMINI_API_KEY": "gemini-secret-1234567890"}):
        with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", side_effect=Exception(f"Error communicating with {fake_key}")), \
             patch("ai.providers.gemini_provider.GeminiProvider.chat", return_value={"text": "ok", "model": "gemini-2.5-flash", "usage": {}}):

            with caplog.at_level(logging.DEBUG):
                res = generate_chat(prompt="Hello", policy=RoutingPolicy.CLOUD_AGENT)

            assert res["provider"] == "gemini"
            # Verify full key is nowhere in captured logs
            assert fake_key not in caplog.text
            assert "gemini-secret-1234567890" not in caplog.text

def test_9_provider_selection_logs_format(caplog):
    """TEST 9: Provider-selection logs clearly show Provider=OPENROUTER, Provider=GEMINI, or Provider=LOCAL."""
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test_or_key", "GEMINI_API_KEY": "test_gemini_key"}):
        with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat") as mock_or_chat:
            mock_or_chat.return_value = {
                "text": "OpenRouter test",
                "model": "google/gemma-4-31b-it:free",
                "usage": {}
            }
            with caplog.at_level(logging.INFO):
                generate_chat(prompt="Hi", policy=RoutingPolicy.CLOUD_AGENT)
            assert "[AI Gateway] Provider=OPENROUTER" in caplog.text

        caplog.clear()
        with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", side_effect=Exception("Failed")), \
             patch("ai.providers.gemini_provider.GeminiProvider.chat") as mock_gemini_chat:
            mock_gemini_chat.return_value = {
                "text": "Gemini test",
                "model": "gemini-2.5-flash",
                "usage": {}
            }
            with caplog.at_level(logging.INFO):
                generate_chat(prompt="Hi", policy=RoutingPolicy.CLOUD_AGENT)
            assert "[AI Gateway] Provider=GEMINI" in caplog.text

        caplog.clear()
        with patch("ai.providers.local_provider.LocalProvider.vision") as mock_local_vision:
            mock_local_vision.return_value = {
                "text": "Local test",
                "model": "local-vl:Qwen2.5-VL-7B-int4",
                "usage": {}
            }
            with caplog.at_level(logging.INFO):
                generate_vision(prompt="Hi", image_data=b"dummy", policy=RoutingPolicy.LOCAL_VISION_AGENT)
            assert "[AI Gateway] Provider=LOCAL" in caplog.text
