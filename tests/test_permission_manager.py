import pytest
from security.permission_manager import PermissionManager, RiskLevel

@pytest.fixture
def manager():
    return PermissionManager()

def test_safe_intents(manager):
    safe_actions = ["open_app", "close_app", "browser_open", "browser_search", "memory_store", "memory_recall", "memory_forget", "screen_analyze"]
    for action in safe_actions:
        res = manager.evaluate(action, {})
        assert res.is_allowed is True
        assert res.risk == RiskLevel.SAFE

def test_confirmation_required_intents(manager):
    res = manager.evaluate("whatsapp_send", {"contact": "Rahul", "message": "Hi"})
    assert res.is_allowed is True
    assert res.risk == RiskLevel.CONFIRMATION_REQUIRED

def test_unknown_intent(manager):
    res = manager.evaluate("unknown", {})
    assert res.is_allowed is False
    assert res.risk == RiskLevel.SAFE

def test_unhandled_intent(manager):
    res = manager.evaluate("some_completely_new_intent", {})
    assert res.is_allowed is True
    assert res.risk == RiskLevel.DANGEROUS

def test_terminal_safe(manager):
    res = manager.evaluate("terminal_run", {"command": "git status"})
    assert res.is_allowed is True
    assert res.risk == RiskLevel.SAFE

def test_terminal_moderate_becomes_confirmation_required(manager):
    res = manager.evaluate("terminal_run", {"command": "git commit -m 'test'"})
    assert res.is_allowed is True
    assert res.risk == RiskLevel.CONFIRMATION_REQUIRED

def test_terminal_dangerous(manager):
    res = manager.evaluate("terminal_run", {"command": "git push origin main"})
    assert res.is_allowed is True
    assert res.risk == RiskLevel.DANGEROUS

def test_terminal_denied(manager):
    res = manager.evaluate("terminal_run", {"command": "rm -rf /"})
    assert res.is_allowed is False
    assert res.risk == RiskLevel.DANGEROUS
