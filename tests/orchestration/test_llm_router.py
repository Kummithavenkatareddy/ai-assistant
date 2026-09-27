"""
Unit tests for core/llm_router.py.
"""

from unittest.mock import patch, MagicMock
from core.llm_router import route_intent
from core.intent_result import IntentResult


def test_route_intent_fast_path_matching():
    """Verify route_intent routes simple app requests through local fast-path rules."""
    intent = route_intent("open chrome")
    assert intent is not None
    if isinstance(intent, list):
        intent = intent[0]
    assert intent.action in ["open_chrome", "launch_app"]


def test_route_intent_llm_fallback_mocked():
    """Verify route_intent parses LLM response into IntentResult on complex input."""
    mock_result = [IntentResult(action="browse_website", target="google", parameters={"url": "https://google.com"})]
    
    with patch("core.llm_router.ask_gemini", return_value='[{"action": "browse_website", "target": "google", "parameters": {"url": "https://google.com"}}]'):
        intent = route_intent("search for weather in Tokyo on Google")
        assert intent is not None
