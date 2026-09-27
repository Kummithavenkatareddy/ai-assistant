"""
Unit tests for core/fast_router.py.
"""

from core.fast_router import fast_classify_intent, normalize_addressing


def test_fast_router_addressing_normalization():
    """Verify addressing prefixes are stripped cleanly."""
    assert normalize_addressing("hey sam open chrome") == "open chrome"
    assert normalize_addressing("sam, play jazz") == "play jazz"
    assert normalize_addressing("open calculator") == "open calculator"


def test_fast_router_deterministic_classification():
    """Verify fast classification of common commands."""
    res_app = fast_classify_intent("open chrome")
    assert res_app.get("classification") == "ACTION"
    assert res_app.get("intent_type") in ("open_app", "open_chrome", "app_launch", "launch_app")

    res_chat = fast_classify_intent("who are you")
    assert res_chat.get("classification") == "CHAT"
