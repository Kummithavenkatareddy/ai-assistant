"""
Unit tests for orchestration/fast_path/rule_engine.py.
"""

from orchestration.fast_path.rule_engine import RuleEngine


def test_rule_engine_app_launch_matching():
    """Verify RuleEngine matches explicit app launch commands."""
    engine = RuleEngine()
    
    intent = engine.match("open chrome")
    assert intent is not None
    assert intent.action in ["open_chrome", "open_app", "launch_app"]
    assert intent.target in ["chrome", "google chrome"]


def test_rule_engine_browser_url_matching():
    """Verify RuleEngine matches URL navigation commands."""
    engine = RuleEngine()
    
    intent_url = engine.match("go to https://google.com")
    assert intent_url is not None
    assert intent_url.action == "browser_open"


def test_rule_engine_non_matched_query():
    """Complex multi-step queries should not match fast path rules."""
    engine = RuleEngine()
    
    intent = engine.match("Find the cheapest flight from London to Tokyo and send email to boss")
    assert intent is None
