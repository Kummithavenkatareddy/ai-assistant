import pytest
from security.permission_manager import PermissionManager, RiskLevel
from core.intent_result import IntentResult

@pytest.fixture
def manager():
    return PermissionManager()

def test_safe_intents(manager):
    safe_actions = [
        "open_app", "close_app", "browser_open", "browser_search", 
        "memory_store", "memory_recall", "memory_forget", "screen_analyze",
        "click_element", "input_text", "describe_screen", "screen_summary", "screen_error_analysis"
    ]
    for action in safe_actions:
        res = manager.evaluate(IntentResult(action=action, parameters={}))
        assert res.is_allowed is True
        assert res.risk == RiskLevel.SAFE

def test_whatsapp_send_safe_for_resolved_contact(manager):
    res = manager.evaluate(IntentResult(action="whatsapp_send", parameters={"contact": "Rahul", "message": "Hi"}))
    assert res.is_allowed is True
    assert res.risk == RiskLevel.SAFE

def test_confirmation_required_intents(manager):
    # Bulk / broadcast
    res_bulk = manager.evaluate(IntentResult(action="whatsapp_send", parameters={"contact": "all", "message": "Hi"}))
    assert res_bulk.is_allowed is True
    assert res_bulk.risk == RiskLevel.CONFIRMATION_REQUIRED

    # Unknown / untrusted recipient
    res_unknown = manager.evaluate(IntentResult(action="whatsapp_send", parameters={"contact": "non_existent_contact_xyz", "message": "Hi", "unknown_recipient": True}))
    assert res_unknown.is_allowed is True
    assert res_unknown.risk == RiskLevel.CONFIRMATION_REQUIRED

    # Destructive operation
    res_destruct = manager.evaluate(IntentResult(action="whatsapp_delete_chat", parameters={"contact": "Rahul"}))
    assert res_destruct.is_allowed is True
    assert res_destruct.risk == RiskLevel.CONFIRMATION_REQUIRED

    # Sensitive message
    res_sensitive = manager.evaluate(IntentResult(action="whatsapp_send", parameters={"contact": "Rahul", "message": "Here is your bank account password"}))
    assert res_sensitive.is_allowed is True
    assert res_sensitive.risk == RiskLevel.CONFIRMATION_REQUIRED

def test_unknown_intent(manager):
    res = manager.evaluate(IntentResult(action="unknown", parameters={}))
    assert res.is_allowed is False
    assert res.risk == RiskLevel.SAFE

def test_unhandled_intent(manager):
    res = manager.evaluate(IntentResult(action="some_completely_new_intent", parameters={}))
    assert res.is_allowed is True
    assert res.risk == RiskLevel.DANGEROUS

def test_terminal_safe(manager):
    res = manager.evaluate(IntentResult(action="terminal_run", parameters={"command": "git status"}))
    assert res.is_allowed is True
    assert res.risk == RiskLevel.SAFE

def test_terminal_moderate_becomes_confirmation_required(manager):
    res = manager.evaluate(IntentResult(action="terminal_run", parameters={"command": "git commit -m 'test'"}))
    assert res.is_allowed is True
    assert res.risk == RiskLevel.CONFIRMATION_REQUIRED

def test_terminal_dangerous(manager):
    res = manager.evaluate(IntentResult(action="terminal_run", parameters={"command": "git push origin main"}))
    assert res.is_allowed is True
    assert res.risk == RiskLevel.CONFIRMATION_REQUIRED

def test_terminal_denied(manager):
    res = manager.evaluate(IntentResult(action="terminal_run", parameters={"command": "rm -rf /"}))
    assert res.is_allowed is False
    assert res.risk == RiskLevel.DANGEROUS

def test_ai_unavailable_intent(manager):
    res = manager.evaluate(IntentResult(action="ai_unavailable", parameters={}))
    assert res.is_allowed is False
    assert res.risk == RiskLevel.SAFE
