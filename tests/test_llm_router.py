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

        with patch("core.llm_router._local_llm") as mock_local:
            res = route_intent("open chrome")
            assert res == expected
            mock_local.assert_not_called()

def test_llm_router_local_model_success():
    """Verify successful local endpoint model parsing and normalizations."""
    with patch("core.llm_router._rule_engine.match", return_value=None), \
         patch("config.settings.get_llm_engine", return_value="LOCAL"), \
         patch("ai.providers.local_provider.LocalProvider.health", return_value=True), \
         patch("core.llm_router._local_llm") as mock_local:
        expected = IntentResult(action="open_app", target="chrome", source="local")
        mock_local.return_value = expected
        
        res = route_intent("open chrome please")
        assert isinstance(res, IntentResult)
        assert res.action == "open_app"
        assert res.target == "chrome"
        assert res.source == "local"
        mock_local.assert_called_once()

def test_llm_router_local_failure_fallback_to_gateway():
    """Verify fallback to AI Gateway when local model engine fails."""
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.llm_router._local_llm", side_effect=Exception("Local model OOM")):
            with patch("ai.generate_chat") as mock_chat:
                mock_chat.return_value = {
                    "text": '[{"action": "browser_search", "query": "YouTube"}]',
                    "provider": "openrouter"
                }
                res = route_intent("search YouTube")
                assert isinstance(res, IntentResult)
                assert res.action == "browser_search"
                assert res.parameters["query"] == "YouTube"
                assert res.source == "openrouter"

def test_llm_router_cascade_fallback_to_gemini():
    """Verify that when local model and AI Gateway fail, we fallback to Gemini client."""
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.llm_router._local_llm", side_effect=Exception("Local down")):
            with patch("ai.generate_chat", side_effect=Exception("Gateway down")):
                with patch("core.llm_router.ask_gemini") as mock_gemini:
                    mock_gemini.return_value = {"action": "open_app", "target": "spotify"}
                    
                    res = route_intent("open Spotify please")
                    assert isinstance(res, IntentResult)
                    assert res.action == "open_app"
                    assert res.target == "spotify"
                    assert res.source == "gemini"
                    mock_gemini.assert_called_once()

def test_llm_router_cascade_fallback_to_safe_response():
    """Verify that when local, gateway, and Gemini fail, we return a safe response."""
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.llm_router._local_llm", side_effect=Exception("Local down")):
            with patch("ai.generate_chat", side_effect=Exception("Gateway down")):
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
