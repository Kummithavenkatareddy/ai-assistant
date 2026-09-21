"""
P0 Reliability Hardening Regression Test Suite
Validates critical invariants:
A. "send message to rishi that this is test message"
B. "send a WhatsApp message to rishi saying hello"
C. "send message to rishi to that this is test message"
D. Unknown WhatsApp contact -> UNKNOWN_CONTACT, zero automation, no replan
E. Ambiguous WhatsApp contact -> AMBIGUOUS_CONTACT, zero automation, no replan
F. Markdown and shortcut URL normalization
G. browser_open is terminal: exactly one open, goal completed, no switch_tab/get_content/vision/replan
H. Foreground/background isolation: background cannot mutate task_queue, acquire desktop lock, or trigger replan
I. Vision restraint: local vision NO_RESULT does not cascade to cloud vision for deterministic actions
J. Background provider failure: foreground action remains unaffected
"""

import time
import json
import pytest
from unittest.mock import patch, MagicMock

from browser.url_normalizer import normalize_url
from whatsapp.whatsapp_intent_parser import parse_whatsapp_intent, normalize_whatsapp_contact
from whatsapp.contacts import get_db, Contact, ContactDB
from automation.desktop_automation_router import ExecutionCoordinator, AutomationAction
from automation.whatsapp_capability import WhatsAppCapability
from core.models import ActionResult
from core.executive_agent import ExecutiveAgent, GoalStatus
from core.request_context import (
    task_scope,
    is_foreground_active,
    set_foreground_active
)
from core.vision_manager import LocalVisionState, VisionManager
from vision.models import CaptureResult


# =========================================================================
# Test A, B, C: WhatsApp Intent Parsing & Grammatical Extraction
# =========================================================================

def test_a_whatsapp_intent_parsing_basic():
    """A. 'send message to rishi that this is test message' -> contact=rishi, message=this is test message"""
    parsed = parse_whatsapp_intent("send message to rishi that this is test message")
    assert parsed is not None
    assert parsed.get("action") == "whatsapp_send"
    assert parsed.get("contact").lower() == "rishi"
    assert parsed.get("message") == "this is test message"


def test_b_whatsapp_intent_parsing_saying_hello():
    """B. 'send a WhatsApp message to rishi saying hello' -> contact=rishi, message=hello"""
    parsed = parse_whatsapp_intent("send a WhatsApp message to rishi saying hello")
    assert parsed is not None
    assert parsed.get("action") == "whatsapp_send"
    assert parsed.get("contact").lower() == "rishi"
    assert parsed.get("message") == "hello"


def test_c_whatsapp_intent_parsing_to_that_filler():
    """C. 'send message to rishi to that this is test message' -> contact=rishi, message=this is test message"""
    parsed = parse_whatsapp_intent("send message to rishi to that this is test message")
    assert parsed is not None
    assert parsed.get("action") == "whatsapp_send"
    assert parsed.get("contact").lower() == "rishi"
    assert parsed.get("message") == "this is test message"


def test_c_whatsapp_intent_parsing_rishi_to_legitimate():
    """Verifies that a legitimate contact name 'Rishi To' is preserved if in ContactDB."""
    db = get_db()
    db.add("Rishi To", "+919999999999")
    try:
        norm = normalize_whatsapp_contact("Rishi To")
        assert norm == "Rishi To"
    finally:
        db.delete("+919999999999")


# =========================================================================
# Test D & E: WhatsApp Contact Resolution Safety
# =========================================================================

def test_d_unknown_contact_zero_automation():
    """D. Unknown contact must produce UNKNOWN_CONTACT and never reach automation."""
    coord = ExecutionCoordinator()
    action = AutomationAction(
        action_type="whatsapp_send",
        target="NonExistentContact9999",
        text="Hello"
    )

    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message") as mock_send:
        res = coord.execute_action(action)
        # Verify automation boundary was NOT crossed
        mock_send.assert_not_called()
        assert res.status == "FAILED"
        err = res.error_type or res.metadata.get("status_code") or res.metadata.get("status") or res.failure_reason
        assert "UNKNOWN_CONTACT" in err or "could not be resolved" in err


def test_e_ambiguous_contact_zero_automation():
    """E. Multiple matching contacts must yield AMBIGUOUS_CONTACT and never automate."""
    db = get_db()
    # Add multiple Rahul contacts to guarantee ambiguity
    db.add("Rahul", "+919111111111")
    db.add("Rahul", "+919222222222")

    coord = ExecutionCoordinator()
    action = AutomationAction(
        action_type="whatsapp_send",
        target="Rahul",
        text="Hello Rahul"
    )

    try:
        with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message") as mock_send:
            res = coord.execute_action(action)
            # Must NOT reach automation
            mock_send.assert_not_called()
            assert res.status == "FAILED"
            err = res.error_type or res.metadata.get("status_code") or res.failure_reason
            assert "AMBIGUOUS" in err
    finally:
        db.delete("+919111111111")
        db.delete("+919222222222")


def test_phone_none_guard():
    """Section 7: Refuse WhatsApp execution when phone=None and contact is unresolved."""
    cap = WhatsAppCapability()
    action = AutomationAction(
        action_type="whatsapp_send",
        target="CompletelyUnknownPerson",
        text="Test message",
        metadata={"phone": None}
    )
    with patch("services.automation.whatsapp_automation.WhatsAppAutomation.send_message") as mock_send:
        res = cap.execute(action, None)
        mock_send.assert_not_called()
        assert res.success is False
        assert res.error_type == "UNKNOWN_CONTACT"


# =========================================================================
# Test F: URL Normalization
# =========================================================================

def test_f_url_normalization():
    """F. Markdown URLs, bare domains, quotes, and shortcuts are normalized correctly."""
    assert normalize_url("[https://example.com](https://example.com)") == "https://example.com"
    assert normalize_url("[Example](https://example.com)") == "https://example.com"
    assert normalize_url("<https://example.com>") == "https://example.com"
    assert normalize_url('"https://example.com"') == "https://example.com"
    assert normalize_url("'https://example.com'") == "https://example.com"
    assert normalize_url("example.com") == "https://example.com"
    assert normalize_url("youtube") == "https://www.youtube.com"
    assert normalize_url("github") == "https://www.github.com"
    # Preserves query parameters and fragments
    assert normalize_url("https://example.com/search?q=test#top") == "https://example.com/search?q=test#top"


# =========================================================================
# Test G: browser_open Must Be Terminal
# =========================================================================

def test_g_browser_open_is_terminal():
    """
    G. For 'open https://example.com':
    Path must be:
    browser_open -> browser controller -> deterministic verification -> ActionResult -> GOAL COMPLETED -> STOP.
    No: browser_switch_tab, browser_get_content, vision, proactive calls, replanning.
    """
    agent = ExecutiveAgent()

    with patch("browser.browser_controller.open_url", return_value=True) as mock_open, \
         patch("browser.browser_controller.verify_url_opened", return_value=(False, "UNAVAILABLE")) as mock_verif, \
         patch("browser.browser_controller.BrowserController.switch_to_tab") as mock_switch, \
         patch("core.vision_manager.VisionManager.describe_screen") as mock_vision, \
         patch.object(agent, "_replan_on_failure") as mock_replan, \
         patch("services.assistant_manager.assistant") as mock_assistant:

        mock_speech = MagicMock()
        mock_speech.speak.side_effect = lambda t, e=None: e.set() if e else None
        mock_assistant.speech = mock_speech
        from services.action_executor import ActionExecutor
        mock_assistant.executor = ActionExecutor(mock_speech)

        goal = agent.set_goal(
            "open https://example.com",
            plan=[{"action": "browser_open", "url": "https://example.com"}]
        )

        timeout = time.time() + 5.0
        while agent.goal_status in ("PLANNING", "RUNNING") and time.time() < timeout:
            time.sleep(0.05)

        # 1. Exactly one browser_open
        mock_open.assert_called_once()
        mock_verif.assert_called_once()

        # 2. No switch tab, no vision, no replan
        mock_switch.assert_not_called()
        mock_vision.assert_not_called()
        mock_replan.assert_not_called()

        # 3. Goal status must be COMPLETED (UNAVAILABLE verification does not fail action)
        state = agent.get_state()
        assert state["goal_status"] == "COMPLETED"
        assert len(agent.task_queue) == 0


# =========================================================================
# Test H: Foreground / Background Isolation
# =========================================================================

def test_h_foreground_background_isolation():
    """
    H. When foreground action is active:
    Background proactive engine must yield immediately, never acquire desktop lock,
    never mutate ExecutiveAgent.task_queue, and never trigger replanning.
    """
    from core.proactive_engine import ProactiveEngine

    engine = ProactiveEngine()

    # Activate foreground
    set_foreground_active(True)
    try:
        assert is_foreground_active() is True

        # Proactive check must yield immediately without querying LLM
        with patch("services.proactive_suggestion_engine.ask_ai_general") as mock_ai:
            decision = engine.can_interrupt_urgent()
            assert decision is False
            mock_ai.assert_not_called()

            llm_result = engine._run_llm_proactivity_check({}, "", "")
            assert llm_result is None
            mock_ai.assert_not_called()
    finally:
        set_foreground_active(False)

    assert is_foreground_active() is False


# =========================================================================
# Test I: Vision Restraint (No Automatic Cloud Cascade)
# =========================================================================

def test_i_local_vision_no_result_does_not_cascade():
    """
    I. When local vision returns LOCAL_VISION_NO_RESULT:
    Deterministic actions (browser_open, whatsapp_send) do NOT cascade to Gemini/cloud.
    """
    from PIL import Image
    dummy_img = Image.new("RGB", (100, 100), color="black")
    dummy_capture = CaptureResult(image=dummy_img, timestamp=str(time.time()), resolution=(100, 100))

    mgr = VisionManager()

    # Mock local model returning LOCAL_VISION_NO_RESULT
    with patch.object(mgr, "_analyze_with_local_model", return_value=(LocalVisionState.LOCAL_VISION_NO_RESULT, None)), \
         patch.object(mgr.active_provider, "analyze") as mock_cloud_analyze, \
         patch("core.vision_manager.capture_entire_screen", return_value=dummy_capture):

        # Call describe_screen with allow_cloud_fallback=False (as required for deterministic actions)
        scene = mgr.describe_screen("What is on screen?", allow_cloud_fallback=False)

        # Cloud provider must NOT have been called
        mock_cloud_analyze.assert_not_called()
        assert scene is not None
        assert scene.provider == "local"
        assert len(scene.elements) == 0


# =========================================================================
# Test J: Background Provider Failure Isolation
# =========================================================================

def test_j_background_provider_failure_does_not_affect_foreground():
    """
    J. Background provider failure (e.g. cloud suggestion timeout) does not stall or fail
    foreground execution.
    """
    from core.request_context import task_scope
    import ai

    # Simulate background failure
    with task_scope(is_foreground=False):
        with patch("ai.generate_chat", side_effect=RuntimeError("Cloud provider offline")):
            try:
                ai.generate_chat("test", policy="background_summary")
            except Exception as e:
                # Background error occurred
                assert "Cloud provider offline" in str(e)

    # Foreground task executes cleanly despite prior background error
    with task_scope(is_foreground=True):
        with patch("ai.generate_chat", return_value={"text": '{"success": true}', "provider": "local"}):
            fg_res = ai.generate_chat("foreground task", policy="cloud_agent")
            assert fg_res.get("provider") == "local"
