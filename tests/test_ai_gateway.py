import os
import pytest
from unittest.mock import patch, MagicMock
import ai
from ai.providers.factory import get_provider
from ai.providers.gemini_provider import GeminiProvider
from ai.providers.ollama_provider import OllamaProvider
from ai.providers.openrouter_provider import OpenRouterProvider
from ai.providers.openai_provider import OpenAIProvider
from ai.gateway import generate_chat, generate_vision, generate_embeddings, health_check

def test_provider_factory():
    # Test factory returns correct providers
    p_gemini = get_provider("gemini")
    assert isinstance(p_gemini, GeminiProvider)

    p_ollama = get_provider("ollama")
    assert isinstance(p_ollama, OllamaProvider)

    p_openrouter = get_provider("openrouter")
    assert isinstance(p_openrouter, OpenRouterProvider)

    p_openai = get_provider("openai")
    assert isinstance(p_openai, OpenAIProvider)

    # Test factory default from env
    with patch.dict(os.environ, {"AI_PROVIDER": "ollama"}):
        p_default = get_provider()
        assert isinstance(p_default, OllamaProvider)

    with pytest.raises(ValueError):
        get_provider("invalid-provider")

@patch("ai.providers.gemini_provider.GeminiProvider.chat")
def test_gateway_generate_chat(mock_chat):
    mock_chat.return_value = {
        "text": "Hello world",
        "model": "gemini-2.5-flash",
        "usage": {"total_tokens": 10}
    }

    with patch.dict(os.environ, {"AI_PROVIDER": "gemini"}):
        res = generate_chat(prompt="Hi")
        assert res["text"] == "Hello world"
        assert res["provider"] == "gemini"
        assert "latency" in res
        mock_chat.assert_called_once()

@patch("ai.providers.ollama_provider.OllamaProvider.vision")
def test_gateway_generate_vision(mock_vision):
    mock_vision.return_value = {
        "text": "An image of a cat",
        "model": "llava",
        "usage": {}
    }

    mock_image = MagicMock()
    with patch.dict(os.environ, {"AI_PROVIDER": "ollama"}):
        res = generate_vision(prompt="What is this?", image_data=mock_image)
        assert res["text"] == "An image of a cat"
        assert res["provider"] == "ollama"
        mock_vision.assert_called_once_with(
            prompt="What is this?",
            image_data=mock_image,
            model=None
        )

@patch("ai.providers.openrouter_provider.OpenRouterProvider.embeddings")
def test_gateway_generate_embeddings(mock_embeddings):
    mock_embeddings.return_value = {
        "embedding": [0.1, 0.2, 0.3],
        "model": "google/text-embedding-004",
        "usage": {}
    }

    with patch.dict(os.environ, {"AI_PROVIDER": "openrouter"}):
        res = generate_embeddings(text="sample text")
        assert res["embedding"] == [0.1, 0.2, 0.3]
        assert res["provider"] == "openrouter"
        mock_embeddings.assert_called_once()

@patch("ai.providers.gemini_provider.GeminiProvider.health", return_value=True)
@patch("ai.providers.ollama_provider.OllamaProvider.health", return_value=False)
@patch("ai.providers.openrouter_provider.OpenRouterProvider.health", return_value=True)
def test_gateway_health_check(mock_or_health, mock_ollama_health, mock_gemini_health):
    status = health_check()
    assert status["gemini"] is True
    assert status["ollama"] is False
    assert status["openrouter"] is True

@patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", side_effect=Exception("OpenRouter failed"))
@patch("ai.providers.gemini_provider.GeminiProvider.chat")
def test_gateway_fallback_to_gemini(mock_gemini_chat, mock_or_chat):
    mock_gemini_chat.return_value = {
        "text": "Gemini fallback text",
        "model": "gemini-2.5-flash",
        "usage": {}
    }
    
    with patch.dict(os.environ, {"AI_PROVIDER": "openrouter", "GEMINI_API_KEY": "dummy_gemini_key", "OPENAI_API_KEY": ""}):
        res = generate_chat(prompt="Hello")
        assert res["text"] == "Gemini fallback text"
        assert res["provider"] == "gemini"
        mock_or_chat.assert_called_once()
        mock_gemini_chat.assert_called_once()

@patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", side_effect=Exception("OpenRouter failed"))
@patch("ai.providers.gemini_provider.GeminiProvider.chat", side_effect=Exception("Gemini failed"))
@patch("ai.providers.openai_provider.OpenAIProvider.chat")
def test_gateway_fallback_to_openai(mock_openai_chat, mock_gemini_chat, mock_or_chat):
    mock_openai_chat.return_value = {
        "text": "OpenAI fallback text",
        "model": "gpt-4o-mini",
        "usage": {}
    }
    
    with patch.dict(os.environ, {"AI_PROVIDER": "openrouter", "GEMINI_API_KEY": "dummy_gemini_key", "OPENAI_API_KEY": "dummy_openai_key"}):
        res = generate_chat(prompt="Hello")
        assert res["text"] == "OpenAI fallback text"
        assert res["provider"] == "openai"
        mock_or_chat.assert_called_once()
        mock_gemini_chat.assert_called_once()
        mock_openai_chat.assert_called_once()
