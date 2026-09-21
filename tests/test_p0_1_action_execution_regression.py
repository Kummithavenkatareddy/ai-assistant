import os
import time
from unittest.mock import MagicMock, patch

import pytest

from core.models import ActionResult
from browser.browser_controller import (
    BrowserController,
    BrowserVerificationResult,
    verify_url_opened
)
from services.action_executor import ActionExecutor
from core.executive_agent import ExecutiveAgent, GoalStatus
from services.automation.whatsapp_automation import (
    WhatsAppAutomation,
    WhatsAppExecutionResult
)
from services.automation.whatsapp_contact_resolver import (
    WhatsAppContactResolver,
    ContactIdentity,
    ResolutionStatus
)
from whatsapp.contacts import ContactDB, Contact


# =========================================================================
# 1. browser_open success
# =========================================================================
def test_browser_open_success():
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)

    with patch("browser.browser_controller.open_url", return_value=True) as mock_open, \
         patch("browser.browser_controller.verify_url_opened", return_value=BrowserVerificationResult(verified=True, verification_status="OK")):
        res = executor.execute({
            "action": "browser_open",
            "parameters": {"url": "https://www.youtube.com"}
        })

        assert res.success is True
        assert res.verified is True
        assert res.verification_status == "OK"
        assert res.action == "browser_open"
        mock_open.assert_called_once_with("https://www.youtube.com")


# =========================================================================
# 2. browser_open verification unavailable
# =========================================================================
def test_browser_open_verification_unavailable():
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)

    # Note: verify_url_opened returns 3-value BrowserVerificationResult dict
    with patch("browser.browser_controller.open_url", return_value=True) as mock_open, \
         patch("browser.browser_controller.verify_url_opened", return_value=BrowserVerificationResult(verified=False, verification_status="UNAVAILABLE", browser_running=True)):
        res = executor.execute({
            "action": "browser_open",
            "parameters": {"url": "https://www.youtube.com"}
        })

        assert res.success is True
        assert res.verified is False
        assert res.verification_status == "UNAVAILABLE"
        assert res.action == "browser_open"

    # Also test that ExecutiveAgent marks goal as COMPLETED without replanning
    agent = ExecutiveAgent()
    with patch("browser.browser_controller.open_url", return_value=True), \
         patch("browser.browser_controller.verify_url_opened", return_value=BrowserVerificationResult(verified=False, verification_status="UNAVAILABLE", browser_running=True)), \
         patch.object(agent, "_replan_on_failure") as mock_replan, \
         patch("services.assistant_manager.assistant") as mock_assistant:
        mock_assistant.speech = mock_speech
        mock_assistant.executor = ActionExecutor(mock_speech)

        goal = agent.set_goal(
            "open youtube",
            plan=[{"action": "browser_open", "url": "https://www.youtube.com"}]
        )

        timeout = time.time() + 5.0
        while agent.goal_status in ("PLANNING", "RUNNING") and time.time() < timeout:
            time.sleep(0.05)

        assert agent.goal_status == GoalStatus.COMPLETED
        mock_replan.assert_not_called()


# =========================================================================
# 3. browser_open actual failure
# =========================================================================
def test_browser_open_actual_failure():
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)

    with patch("browser.browser_controller.open_url", return_value=False) as mock_open, \
         patch("browser.browser_controller.verify_url_opened", return_value=BrowserVerificationResult(verified=False, verification_status="UNAVAILABLE", browser_running=False)):
        res = executor.execute({
            "action": "browser_open",
            "parameters": {"url": "https://invalid.domain.example"}
        })

        assert res.success is False
        assert res.error_type == "OPEN_FAILED"


# =========================================================================
# 4. WhatsApp deep-link launch
# =========================================================================
def test_whatsapp_deeplink_launch():
    automation = WhatsAppAutomation()

    with patch("services.automation.whatsapp_automation.is_whatsapp_installed", return_value=True), \
         patch("services.automation.whatsapp_automation.get_whatsapp_processes", side_effect=[set(), {9999}]), \
         patch("os.startfile") as mock_startfile, \
         patch("services.automation.whatsapp_automation.find_whatsapp_windows", return_value=[{"hwnd": 5555, "title": "WhatsApp", "class": "WinUIDesktopWin32WindowClass", "pid": 9999, "visible": True}]), \
         patch("services.automation.whatsapp_automation.focus_window_deterministic", return_value=True), \
         patch("pyautogui.press") as mock_press:
        
        ok, status, meta = automation.send_message("Harshith", "test message", requested_phone="+911234500009")

        assert ok is True
        assert meta["verification_status"] == "MESSAGE_SEND_VERIFIED"
        mock_startfile.assert_called()
        assert any("whatsapp://send?phone=911234500009" in str(c) for c in mock_startfile.call_args_list)
        mock_press.assert_called_once_with("enter")


# =========================================================================
# 5. WhatsApp delayed window appearance
# =========================================================================
def test_whatsapp_delayed_window_appearance():
    automation = WhatsAppAutomation()

    # Window appears on 2nd poll
    mock_windows_seq = [
        [],
        [{"hwnd": 7777, "title": "WhatsApp", "class": "WinUIDesktopWin32WindowClass", "pid": 8888, "visible": True}]
    ]

    with patch("services.automation.whatsapp_automation.is_whatsapp_installed", return_value=True), \
         patch("services.automation.whatsapp_automation.get_whatsapp_processes", return_value={8888}), \
         patch("services.automation.whatsapp_automation.find_whatsapp_windows", side_effect=mock_windows_seq), \
         patch("services.automation.whatsapp_automation.focus_window_deterministic", return_value=True):
        
        ok, hwnd = automation.focus_whatsapp_window(max_wait=2.0)

        assert ok is True
        assert hwnd == 7777
        assert automation.last_launch_state == "WHATSAPP_FOCUSED"


# =========================================================================
# 6. WhatsApp already-running window
# =========================================================================
def test_whatsapp_already_running_window():
    automation = WhatsAppAutomation()

    with patch("services.automation.whatsapp_automation.is_whatsapp_installed", return_value=True), \
         patch("services.automation.whatsapp_automation.get_whatsapp_processes", return_value={30300}), \
         patch("services.automation.whatsapp_automation.find_whatsapp_windows", return_value=[{"hwnd": 263394, "title": "WhatsApp", "class": "WinUIDesktopWin32WindowClass", "pid": 30300, "visible": True}]), \
         patch("services.automation.whatsapp_automation.focus_window_deterministic", return_value=True), \
         patch("os.startfile") as mock_startfile:
        
        ok, hwnd = automation.focus_whatsapp_window(max_wait=1.0)

        assert ok is True
        assert hwnd == 263394
        assert automation.last_launch_state == "WHATSAPP_FOCUSED"
        # No extra launch of protocol since process was already found
        mock_startfile.assert_not_called()


# =========================================================================
# 7. WhatsApp focus failure
# =========================================================================
def test_whatsapp_focus_failure():
    automation = WhatsAppAutomation()

    with patch("services.automation.whatsapp_automation.is_whatsapp_installed", return_value=True), \
         patch("services.automation.whatsapp_automation.get_whatsapp_processes", return_value={30300}), \
         patch("services.automation.whatsapp_automation.find_whatsapp_windows", return_value=[{"hwnd": 263394, "title": "WhatsApp", "class": "WinUIDesktopWin32WindowClass", "pid": 30300, "visible": True}]), \
         patch("services.automation.whatsapp_automation.focus_window_deterministic", return_value=False):
        
        ok, hwnd = automation.focus_whatsapp_window(max_wait=1.0)

        assert ok is False
        assert hwnd == 263394
        assert automation.last_launch_state == "WHATSAPP_FOCUS_FAILED"


# =========================================================================
# 8. unknown contact
# =========================================================================
def test_whatsapp_unknown_contact():
    resolver = WhatsAppContactResolver()
    res = resolver.resolve("ghost_user_9999", [])
    assert res.status == ResolutionStatus.NOT_FOUND

    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)
    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message",
               return_value=(False, "Recipient 'ghost_user_9999' not found in WhatsApp search results.", {"error": "UNKNOWN_CONTACT", "verification_status": "NOT_FOUND"})):
        act_res = executor.execute({
            "action": "whatsapp_send",
            "parameters": {"contact": "ghost_user_9999", "message": "hello"}
        })

        assert act_res.success is False
        assert act_res.error_type == "UNKNOWN_CONTACT"


# =========================================================================
# 9. ambiguous contact
# =========================================================================
def test_whatsapp_ambiguous_contact():
    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul Sharma", phone_number="+919111111111"),
        ContactIdentity(display_name="Rahul Verma", phone_number="+919222222222")
    ]
    res = resolver.resolve("Rahul", candidates)
    assert res.status == ResolutionStatus.AMBIGUOUS

    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)
    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message",
               return_value=(False, "Multiple WhatsApp contacts found for 'Rahul': Rahul Sharma, Rahul Verma.", {"error": "AMBIGUOUS_CONTACT", "verification_status": "AMBIGUOUS", "candidates": ["Rahul Sharma", "Rahul Verma"]})):
        act_res = executor.execute({
            "action": "whatsapp_send",
            "parameters": {"contact": "Rahul", "message": "hello"}
        })

        assert act_res.success is False
        assert act_res.error_type == "AMBIGUOUS_CONTACT"


# =========================================================================
# 10. phone=None for name-based recipient executes UI search directly
# =========================================================================
def test_whatsapp_name_recipient_phone_none_executes_ui_search():
    """Verify phone=None for name-based recipient executes UI search directly without contacts.db."""
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)

    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message",
               return_value=(True, "Message sent to Harshith", {"verified": True, "verification_status": "MESSAGE_SEND_VERIFIED"})) as mock_send:
        
        act_res = executor.execute({
            "action": "whatsapp_send",
            "parameters": {"contact": "Harshith", "message": "hello", "phone": None, "recipient_type": "NAME"}
        })

        assert act_res.success is True
        assert act_res.verified is True
        mock_send.assert_called_once()
        _, kwargs = mock_send.call_args
        assert kwargs.get("requested_phone") is None
        assert kwargs.get("recipient_type") == "NAME"
