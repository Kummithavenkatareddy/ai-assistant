import pytest
from unittest.mock import MagicMock, patch
from core.llm_router import route_intent, OllamaInvalidJSONException, SAFE_FALLBACK_RESPONSE
from core.intent_result import IntentResult
from services.action_executor import ActionExecutor

def test_llm_router_rule_engine_bypass():
    """Verify that deterministic rule-engine commands skip LLM queries entirely."""
    with patch("core.llm_router._rule_engine.match") as mock_match:
        expected = IntentResult(action="open_app", target="chrome", source="rule_engine")
        mock_match.return_value = expected

        with patch("core.llm_router._ollama_client.ask") as mock_ask:
            res = route_intent("open chrome")
            assert res == expected
            mock_ask.assert_not_called()

def test_llm_router_ollama_success():
    """Verify successful Ollama parsing and normalizations."""
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.llm_router._ollama_client.ask") as mock_ask:
            # Returns valid JSON list of actions
            mock_ask.return_value = '[{"action": "OPEN_APP", "target": "chrome"}]'
            
            res = route_intent("open chrome please")
            assert isinstance(res, IntentResult)
            assert res.action == "open_app"
            assert res.target == "chrome"
            assert res.source == "ollama"
            mock_ask.assert_called_once()

def test_llm_router_ollama_retry_on_invalid_json():
    """Verify Failure Guard retries once on invalid JSON and succeeds."""
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.llm_router._ollama_client.ask") as mock_ask:
            # First try returns invalid text, second try succeeds
            mock_ask.side_effect = [
                "Here is your JSON: {invalid_json}",
                '[{"action": "BROWSER_SEARCH", "query": "YouTube"}]'
            ]
            
            res = route_intent("search YouTube")
            assert isinstance(res, IntentResult)
            assert res.action == "browser_search"
            assert res.parameters["query"] == "YouTube"
            assert res.source == "ollama"
            assert mock_ask.call_count == 2

def test_llm_router_ollama_invalid_json_fallback_to_gemini():
    """Verify Failure Guard cascades to Gemini if retry also returns invalid JSON."""
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.llm_router._ollama_client.ask") as mock_ask:
            with patch("core.llm_router.ask_gemini") as mock_gemini:
                # Both attempts return invalid JSON
                mock_ask.return_value = "invalid data"
                mock_gemini.return_value = {"action": "open_app", "target": "chrome"}
                
                res = route_intent("unsupported text")
                assert isinstance(res, IntentResult)
                assert res.action == "open_app"
                assert res.source == "gemini"
                assert mock_ask.call_count == 2
                mock_gemini.assert_called_once()

def test_llm_router_cascade_fallback_to_gemini():
    """Verify that when Ollama raises an exception (e.g. server down), we fallback to Gemini."""
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.llm_router._ollama_client.ask", side_effect=Exception("Ollama down")):
            with patch("core.llm_router.ask_gemini") as mock_gemini:
                mock_gemini.return_value = {"action": "open_app", "target": "spotify"}
                
                res = route_intent("open Spotify please")
                assert isinstance(res, IntentResult)
                assert res.action == "open_app"
                assert res.target == "spotify"
                assert res.source == "gemini"
                mock_gemini.assert_called_once()

def test_llm_router_cascade_fallback_to_safe_response():
    """Verify that when both Ollama and Gemini fail, we return a safe response."""
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.llm_router._ollama_client.ask", side_effect=Exception("Ollama down")):
            with patch("core.llm_router.ask_gemini", side_effect=Exception("Gemini down")):
                res = route_intent("some complex request")
                assert res == SAFE_FALLBACK_RESPONSE

def test_action_executor_sequential_list_execution():
    """Verify that ActionExecutor runs lists of actions sequentially."""
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)
    
    action1 = IntentResult(action="open_app", target="chrome", source="rule_engine")
    action2 = IntentResult(action="memory_recall", parameters={"query": "Rahul"}, source="rule_engine")
    
    with patch.object(executor, "_route_action") as mock_route:
        mock_route.return_value = "success"
        
        status = executor.execute([action1, action2])
        assert status == "success"
        assert mock_route.call_count == 2
        
        # Verify first call opened chrome, second call recalled memory
        calls = mock_route.call_args_list
        assert calls[0][0][0] == "open_app"
        assert calls[1][0][0] == "memory_recall"
