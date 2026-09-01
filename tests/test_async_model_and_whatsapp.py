import time
import pytest
from unittest.mock import MagicMock, patch

from core.local_model_engine import (
    LocalModelEngine,
    LocalModelEngineState,
    get_local_model_engine,
    parse_robust_json
)
from core.llm_router import route_intent
from core.intent_result import IntentResult
from core.conversation_manager import ConversationManager
from services.automation.whatsapp_automation import send_whatsapp_message


def test_parse_robust_json_tiers():
    # Tier 1: Direct JSON parse
    res1 = parse_robust_json('{"action": "open_app", "target": "chrome"}')
    assert res1 == {"action": "open_app", "target": "chrome"}

    # Tier 2: Extract ```json ... ``` code blocks
    res2 = parse_robust_json('Here is the plan:\n```json\n{"action": "browser_open", "url": "https://google.com"}\n```')
    assert res2 == {"action": "browser_open", "url": "https://google.com"}

    # Tier 3: Outermost array or object extraction
    res3 = parse_robust_json('Some preamble text [{"action": "terminal_run", "command": "dir"}] extra explanation')
    assert res3 == [{"action": "terminal_run", "command": "dir"}]

    # Tier 4: Regex key-value extraction fallback for unparseable JSON blocks
    res4 = parse_robust_json('Broken JSON text: {"action": "whatsapp_send", "contact": "John"} key error {"action": "browser_open", "url": "https://google.com"}')
    assert res4 == [{"action": "whatsapp_send", "contact": "John"}, {"action": "browser_open", "url": "https://google.com"}]

    # Invalid input returns None
    assert parse_robust_json("completely non-json text with no brackets") is None


def test_async_model_loading_state_flow():
    import core.local_model_engine
    core.local_model_engine._instance = None
    engine = get_local_model_engine()

    assert engine.state == LocalModelEngineState.IDLE

    with patch.object(engine, "load_models") as mock_load:
        engine.load_profile_async("Qwen2.5-VL-7B-int4")
        # Immediately check state — should be LOADING or transition to READY
        time.sleep(0.05)
        # Wait for worker thread to complete
        time.sleep(0.2)
        assert mock_load.called
        assert engine.state == LocalModelEngineState.READY

    # CLOUD_ONLY selection
    engine.load_profile_async("CLOUD_ONLY")
    assert engine.state == LocalModelEngineState.FAILED


def test_llm_router_bypasses_when_loading_or_failed():
    import core.local_model_engine
    core.local_model_engine._instance = None
    engine = get_local_model_engine()

    # Case A: Engine is LOADING/IDLE/FAILED -> bypasses local model and routes to cloud/gemini
    engine._state = LocalModelEngineState.LOADING

    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.llm_router._gemini_fallback") as mock_gemini:
            mock_gemini.return_value = IntentResult(
                action="whatsapp_send",
                target="suhas",
                parameters={"contact": "suhas", "message": "cloud fallback msg"},
                source="gemini",
                matched_by="gemini",
                fallback_count=1
            )
            with patch("core.llm_router._local_llm") as mock_local_llm:
                res = route_intent("Send message to suhas saying hello")
                assert mock_local_llm.call_count == 0
                assert res.source == "gemini"

    # Case B: Engine is READY -> executes local model
    engine._state = LocalModelEngineState.READY
    with patch("core.llm_router._rule_engine.match", return_value=None):
        with patch("core.llm_router._local_llm") as mock_local_llm:
            mock_local_llm.return_value = IntentResult(
                action="whatsapp_send",
                target="suhas",
                parameters={"contact": "suhas", "message": "local msg"},
                source="local",
                matched_by="local",
                fallback_count=0
            )
            res = route_intent("Send message to suhas saying hello")
            assert mock_local_llm.call_count == 1
            assert res.source == "local"


def test_whatsapp_fast_path_routing():
    cm = ConversationManager()

    # Fast-path regex matching: "send message to <contact> saying <msg>"
    res = cm.process_message("send message to suhas saying meeting at 5pm")
    assert res["classification"] == "ACTION"
    assert len(res["plan"]) == 1
    assert res["plan"][0]["action"] == "whatsapp_send"
    assert res["plan"][0]["contact"] == "suhas"
    assert res["plan"][0]["message"] == "meeting at 5pm"

    # Fast-path regex matching: "send a message to john that I am coming"
    res2 = cm.process_message("send a message to john that I am coming")
    assert res2["classification"] == "ACTION"
    assert res2["plan"][0]["action"] == "whatsapp_send"
    assert res2["plan"][0]["contact"] == "john"
    assert res2["plan"][0]["message"] == "I am coming"


def test_send_whatsapp_message_sequence():
    with patch("win32gui.FindWindow", return_value=12345):
        with patch("win32gui.ShowWindow") as mock_show:
            with patch("win32gui.SetForegroundWindow") as mock_set_fg:
                with patch("pyautogui.hotkey") as mock_hotkey:
                    with patch("pyautogui.write") as mock_write:
                        with patch("pyautogui.press") as mock_press:
                            ok = send_whatsapp_message("suhas", "hello buddy")
                            assert ok is True
                            mock_show.assert_called_once()
                            mock_set_fg.assert_called_once_with(12345)
                            mock_hotkey.assert_called_with("ctrl", "f")
                            mock_write.assert_any_call("suhas", interval=0.01)
                            mock_write.assert_any_call("hello buddy", interval=0.01)
                            assert mock_press.call_count >= 2
