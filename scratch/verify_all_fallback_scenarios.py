import os
import sys

sys.path.insert(0, os.path.abspath("."))

from unittest.mock import patch, MagicMock
from logs.logger import logger
import ai
from core.llm_router import route_intent
from core.intent_result import IntentResult
from brain.gemini_client import ask_gemini, AIUnavailableException

def main():
    print("=" * 60)
    print("TASK 5: DELIBERATE FALLBACK BEHAVIOR AUDIT")
    print("=" * 60)

    # Scenario 1: Local succeeds -> Gemini must NOT be called
    print("\n--- Scenario 1: Local succeeds -> Gemini must NOT be called ---")
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("brain.gemini_client.ask_gemini") as mock_gemini_client:
            with patch("ai.providers.gemini_provider.GeminiProvider.chat") as mock_gemini_chat:
                res = route_intent("can you launch the calculator utility")
                if isinstance(res, list):
                    res = res[0]
                print(f"Scenario 1 Result: Action={res.action} | Target={res.target} | Source={res.source}")
            assert res.source == "local", f"Expected source 'local', got {res.source}"
            assert mock_gemini_client.call_count == 0, "Gemini client must NOT be called when Local succeeds"
            assert mock_gemini_chat.call_count == 0, "Gemini provider must NOT be called when Local succeeds"
            print("✓ Scenario 1 Verified: Local handled intent, Gemini was NOT called.")

    # Scenario 2: Local fails -> Gemini called
    print("\n--- Scenario 2: Local fails -> Gemini called ---")
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.local_model_engine.LocalModelEngine.generate_plan", side_effect=RuntimeError("Simulated Local Failure")):
            with patch("ai.providers.gemini_provider.GeminiProvider.chat", return_value={
                "text": '[{"action": "open_app", "target": "calculator"}]',
                "model": "gemini-3.1-flash-lite",
                "usage": {}
            }) as mock_gemini_chat:
                res = route_intent("open calculator")
                if isinstance(res, list):
                    res = res[0]
                print(f"Scenario 2 Result: Action={res.action} | Target={res.target} | Source={res.source}")
                assert res.source == "gemini", f"Expected source 'gemini', got {res.source}"
                assert mock_gemini_chat.call_count > 0, "Gemini MUST be called when local fails"
                print("✓ Scenario 2 Verified: Local failed, successfully fell back to Gemini.")

    # Scenario 3: Local fails + Gemini fails -> OpenRouter called
    print("\n--- Scenario 3: Local fails + Gemini fails -> OpenRouter called ---")
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.local_model_engine.LocalModelEngine.generate_plan", side_effect=RuntimeError("Simulated Local Failure")):
            with patch("ai.providers.gemini_provider.GeminiProvider.chat", side_effect=RuntimeError("Simulated Gemini Failure")):
                with patch.dict(os.environ, {"OPENROUTER_API_KEY": "dummy_key"}):
                    with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", return_value={
                        "text": '[{"action": "open_app", "target": "calculator"}]',
                        "model": "google/gemini-2.5-flash",
                        "usage": {}
                    }) as mock_openrouter_chat:
                        res = route_intent("open calculator")
                        if isinstance(res, list):
                            res = res[0]
                        print(f"Scenario 3 Result: Action={res.action} | Target={res.target} | Source={res.source}")
                        assert res.source == "openrouter", f"Expected source 'openrouter', got {res.source}"
                        assert mock_openrouter_chat.call_count > 0, "OpenRouter MUST be called when Local and Gemini fail"
                        print("✓ Scenario 3 Verified: Local & Gemini failed, successfully fell back to OpenRouter.")

    # Scenario 4: Explicit Gemini request -> do not loop back into local
    print("\n--- Scenario 4: Explicit Gemini request -> do not loop back into local ---")
    with patch("ai.providers.gemini_provider.GeminiProvider.chat", side_effect=RuntimeError("Gemini Outage")):
        with patch("ai.providers.local_provider.LocalProvider.chat") as mock_local_chat:
            with patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}):
                try:
                    ask_gemini("open calculator")
                    raise AssertionError("Must raise AIUnavailableException when Gemini fails!")
                except AIUnavailableException as exc:
                    print(f"Caught expected AIUnavailableException: {exc}")
                    assert mock_local_chat.call_count == 0, "Must NOT loop backward into Local when Gemini is explicitly requested!"
                    print("✓ Scenario 4 Verified: Explicit Gemini request did NOT loop back to local.")

    # Scenario 5: All providers fail -> structured ai_unavailable result
    print("\n--- Scenario 5: All providers fail -> structured ai_unavailable result ---")
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.local_model_engine.LocalModelEngine.generate_plan", side_effect=RuntimeError("Simulated Local Failure")):
            with patch("ai.providers.gemini_provider.GeminiProvider.chat", side_effect=RuntimeError("Simulated Gemini Failure")):
                with patch("ai.providers.openrouter_provider.OpenRouterProvider.chat", side_effect=RuntimeError("Simulated OpenRouter Failure")):
                    with patch("brain.gemini_client.ask_gemini", side_effect=AIUnavailableException("All services down")):
                        res = route_intent("open calculator")
                        if isinstance(res, list):
                            res = res[0]
                        print(f"Scenario 5 Result: Action={res.action} | Source={res.source} | Reason={res.parameters.get('reason')}")
                        assert res.action in ("ai_unavailable", "unknown"), f"Expected action 'ai_unavailable' or 'unknown', got {res.action}"
                        print("✓ Scenario 5 Verified: All providers failed -> structured safe failure returned.")

    print("\n" + "=" * 60)
    print("ALL 5 FALLBACK SCENARIOS VERIFIED SUCCESSFULLY!")
    print("=" * 60)

if __name__ == "__main__":
    main()
