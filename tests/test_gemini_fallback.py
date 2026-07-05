import pytest
from unittest.mock import MagicMock, patch
from google.genai.errors import APIError
from brain.gemini_client import ask_gemini, AIUnavailableException, MODELS
from brain.planner import analyze_intent
from core.intent_result import IntentResult

def _patch_gemini_provider(mock_client):
    def mock_init(self):
        self.client = mock_client
    return patch("ai.providers.gemini_provider.GeminiProvider._init_client", mock_init)

def test_gemini_success_on_first_try():
    """Verify that the first model in the chain is used when successful."""
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = '{"action": "open_app", "target": "chrome"}'
    mock_client.models.generate_content.return_value = mock_response

    with _patch_gemini_provider(mock_client):
        result = ask_gemini("open chrome")
        assert result == {"action": "open_app", "target": "chrome"}
        # Should call generate_content once on the first model
        mock_client.models.generate_content.assert_called_once()
        args, kwargs = mock_client.models.generate_content.call_args
        assert kwargs["model"] == MODELS[0]

def test_gemini_fallback_on_quota_error():
    """Verify that we fallback to the next model when a 429/quota error is raised."""
    mock_client = MagicMock()
    
    # Create a mock APIError for 429
    err_429 = APIError(
        code=429,
        response_json={"error": {"message": "Resource has been exhausted", "status": "RESOURCE_EXHAUSTED"}}
    )
    
    # Mock response for the second model
    mock_response = MagicMock()
    mock_response.text = '{"action": "open_app", "target": "chrome"}'
    
    # First model raises 429, second model succeeds
    mock_client.models.generate_content.side_effect = [err_429, mock_response]

    with _patch_gemini_provider(mock_client):
        result = ask_gemini("open chrome")
        assert result == {"action": "open_app", "target": "chrome"}
        assert mock_client.models.generate_content.call_count == 2
        
        # Verify it called the first model in the list, then the second
        calls = mock_client.models.generate_content.call_args_list
        assert calls[0][1]["model"] == MODELS[0]
        assert calls[1][1]["model"] == MODELS[1]

def test_gemini_fallback_on_general_api_failure():
    """Verify that we fallback to the next model when any other API failure occurs."""
    mock_client = MagicMock()
    err_general = Exception("Connection closed by peer")
    
    mock_response = MagicMock()
    mock_response.text = '{"action": "open_app", "target": "chrome"}'
    
    # First model raises error, second model succeeds
    mock_client.models.generate_content.side_effect = [err_general, mock_response]

    with _patch_gemini_provider(mock_client):
        result = ask_gemini("open chrome")
        assert result == {"action": "open_app", "target": "chrome"}
        assert mock_client.models.generate_content.call_count == 2

def test_gemini_fallback_chain_exhausted():
    """Verify that AIUnavailableException is raised when all models fail."""
    mock_client = MagicMock()
    err_general = Exception("Some API error")
    mock_client.models.generate_content.side_effect = [err_general, err_general, err_general, err_general]

    with _patch_gemini_provider(mock_client):
        with pytest.raises(AIUnavailableException):
            ask_gemini("open chrome")
        assert mock_client.models.generate_content.call_count == len(MODELS)

@patch("core.llm_router._ollama_client.ask", side_effect=Exception("Ollama down"))
def test_analyze_intent_graceful_handling_of_chain_exhaustion(mock_ollama_ask):
    """Verify that analyze_intent does not crash and returns a structured IntentResult on exhaustion."""
    mock_client = MagicMock()
    err_general = Exception("API error")
    mock_client.models.generate_content.side_effect = [err_general, err_general, err_general, err_general]

    with _patch_gemini_provider(mock_client):
        # We query a query that is not matched by RuleEngine so that it falls back to Gemini
        res = analyze_intent("what is the capital of France?")
        assert isinstance(res, IntentResult)
        assert res.action == "ai_unavailable"
        assert "failed" in res.parameters["reason"].lower() or "unavailable" in res.parameters["reason"].lower()
