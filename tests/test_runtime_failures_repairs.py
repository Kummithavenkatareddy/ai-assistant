"""
Regression test suite covering the concrete runtime repairs:
1. Control Center text submission via canonical API without AttributeError.
2. Retry of retryable failed tasks vs. no retryable task.
3. Generic acknowledgement ('Okay, fine, I'll do it.') does NOT resurrect historical project tasks or open VS Code.
4. Active task waiting confirmation resumes on affirmative, but explicit new command overrides.
5. WhatsApp multi-word contact parsing ('Suhas Naik', 'Harshith', 'Rahul Kumar', 'Rahul K') without splitting into message.
6. WhatsApp contact commands with no message ('Send message to Suhas Naik').
7. WhatsApp search clearing and session isolation.
8. WhatsApp header mismatch ('Harshith' vs '@VenkataReddyKummitha') strictly blocks send.
9. Spotify readiness verification detects hung window and returns SPOTIFY_NOT_READY without false-positive.
10. Spotify duplicate launch guard prevents repeated launch loops.
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from core.orchestrator import get_orchestrator, Orchestrator, OrchestrationDecisionType, ExecutionMode, ExecutionRoute
from core.pending_interaction import PendingInteraction, get_pending_interaction_manager
from core.fast_router import fast_classify_intent
from core.task_ownership_resolver import get_task_ownership_resolver, OwnershipDecision
from whatsapp.whatsapp_intent_parser import parse_whatsapp_intent, normalize_whatsapp_contact
from actions.app_actions import open_app, verify_active_app, verify_spotify_readiness
from services.automation.whatsapp_automation import WhatsAppAutomation, WhatsAppExecutionResult, WhatsAppState


@pytest.fixture(autouse=True)
def clean_system_state():
    """Cleans orchestrator and pending manager state between tests."""
    pim = get_pending_interaction_manager()
    pim.clear()
    orch = get_orchestrator()
    orch.clear_retryable_task()
    yield
    pim.clear()
    orch.clear_retryable_task()


# ==============================================================================
# 1. CONTROL CENTER TESTS (FAILURE 1 & FAILURE 10)
# ==============================================================================

def test_control_center_text_open_browser_reaches_orchestrator():
    """
    Control Center text command 'Open browser' calls submit_text_command,
    converges into canonical pipeline without AttributeError.
    """
    from ui.controllers.command_controller import CommandController

    with patch("ui.controllers.command_controller.get_unified_pipeline") as mock_get_pipeline:
        mock_pipeline = MagicMock()
        mock_get_pipeline.return_value = mock_pipeline
        controller = CommandController()

        # Verify controller has canonical submit_text_command
        assert hasattr(controller, "submit_text_command")

        controller.submit_text_command("Open browser", metadata={"source": "TEXT_UI"})

        mock_pipeline.submit.assert_called_once()
        args, kwargs = mock_pipeline.submit.call_args
        assert kwargs.get("text") == "Open browser"
        assert kwargs.get("metadata", {}).get("source") == "TEXT_UI"


def test_control_center_text_whatsapp_command_reaches_workflow():
    """
    Control Center text command 'Send message to Suhas Naik saying that I'm late'
    reaches Orchestrator and routes to WhatsApp send workflow.
    """
    orchestrator = get_orchestrator()
    decision = orchestrator.process_turn(
        "Send message to Suhas Naik saying that I'm late",
        source="TEXT_UI"
    )

    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision.intent_type == "whatsapp_send"
    assert decision.source == "TEXT_UI"
    assert len(decision.plan) == 1
    assert decision.plan[0]["contact"] == "Suhas Naik"
    assert "late" in decision.plan[0]["message"].lower()


# ==============================================================================
# 2. RETRY AND GENERIC ACKNOWLEDGEMENT TESTS (FAILURE 2)
# ==============================================================================

def test_retry_with_retryable_failed_task():
    """
    When an active task failed with a retryable action, user input 'retry'
    retries the same task without asking LLM to generate a new plan.
    """
    orchestrator = get_orchestrator()

    # Record a failed retryable action
    eval_res = orchestrator.evaluate_action_result(
        action_result={
            "success": False,
            "error_type": "TIMEOUT",
            "failure_reason": "Operation timed out",
            "recoverable": True,
            "task_id": "task_download_01",
            "goal_id": "goal_download_01",
            "action": {"action": "download_file", "url": "https://example.com/file.zip"}
        },
        retry_count=0,
        max_retries=2
    )
    assert eval_res.retry_allowed is True

    # User says 'retry'
    decision = orchestrator.process_turn("retry", source="VOICE")
    assert decision.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert decision.target_task_id == "task_download_01"
    assert decision.reason == "RETRY_PREVIOUS_FAILED_TASK"


def test_retry_with_no_retryable_task():
    """
    When there is no retryable task available, 'retry' returns a safe conversational
    response stating there is nothing to retry, rather than launching an application.
    """
    orchestrator = get_orchestrator()
    orchestrator.clear_retryable_task()

    decision = orchestrator.process_turn("retry", source="VOICE")
    assert decision.decision_type == OrchestrationDecisionType.CONVERSATION
    assert "nothing available to retry" in (decision.deterministic_response or "").lower()
    assert decision.plan == []


def test_generic_acknowledgement_with_no_active_task():
    """
    When no active task is waiting for confirmation/continuation,
    'Okay, fine, I'll do it.' MUST NOT resurrect historical project tasks or open VS Code.
    """
    orchestrator = get_orchestrator()
    pim = get_pending_interaction_manager()
    pim.clear()

    decision = orchestrator.process_turn("Okay, fine, I'll do it.", source="VOICE")
    assert decision.decision_type == OrchestrationDecisionType.CONVERSATION
    assert decision.plan == []
    assert decision.deterministic_response == "Understood."


def test_generic_acknowledgement_continues_active_confirmation_task():
    """
    When an active task IS waiting for confirmation, generic affirmative phrases ('yes', 'okay', 'fine')
    continue the active task.
    """
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_whatsapp_10",
        task_id="task_whatsapp_10",
        action="whatsapp_send",
        resolved_inputs={"contact": "Harshith", "message": "I will be late"},
        current_state="WAITING_CONFIRMATION",
        waiting_for="CONFIRMATION",
        required_slots=["CONFIRMATION"],
        missing_slots=["CONFIRMATION"]
    )
    pim.register(pi)

    decision = orchestrator.process_turn("yes", source="VOICE")
    assert decision.decision_type == OrchestrationDecisionType.CONTINUE_TASK
    assert decision.target_goal_id == "goal_whatsapp_10"
    assert decision.filled_slots.get("confirmed") is True or decision.filled_slots.get("CONFIRMATION") is True


def test_explicit_new_command_overrides_active_confirmation_task():
    """
    When an active task is waiting for confirmation and user says 'Open Spotify',
    the new command overrides and starts the new Spotify task.
    """
    pim = get_pending_interaction_manager()
    orchestrator = get_orchestrator()

    pi = PendingInteraction(
        goal_id="goal_whatsapp_10",
        task_id="task_whatsapp_10",
        action="whatsapp_send",
        resolved_inputs={"contact": "Harshith", "message": "I will be late"},
        current_state="WAITING_CONFIRMATION",
        waiting_for="CONFIRMATION",
        required_slots=["CONFIRMATION"],
        missing_slots=["CONFIRMATION"]
    )
    pim.register(pi)

    decision = orchestrator.process_turn("Open Spotify", source="VOICE")
    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert "spotify" in decision.command.lower()
    assert decision.target_goal_id != "goal_whatsapp_10"


# ==============================================================================
# 3. WHATSAPP MULTI-WORD CONTACT PARSING (FAILURE 5 & 6)
# ==============================================================================

def test_whatsapp_parsing_suhas_naik_with_message():
    """'Send message to Suhas Naik saying that I'm late.' parses contact as 'Suhas Naik' and message as 'I'm late'."""
    parsed = parse_whatsapp_intent("Send message to Suhas Naik saying that I'm late.")
    assert parsed is not None
    assert parsed["contact"] == "Suhas Naik"
    assert parsed["message"] == "I'm late"


def test_whatsapp_parsing_suhas_naik_no_message():
    """'Send message to Suhas Naik' parses contact as 'Suhas Naik' and empty message without splitting 'Naik'."""
    parsed = parse_whatsapp_intent("Send message to Suhas Naik")
    assert parsed is not None
    assert parsed["contact"] == "Suhas Naik"
    assert parsed["message"] == ""


def test_whatsapp_parsing_harshith():
    """'Send a message to Harshith saying I'm late.' parses contact as 'Harshith'."""
    parsed = parse_whatsapp_intent("Send a message to Harshith saying I'm late.")
    assert parsed is not None
    assert parsed["contact"] == "Harshith"
    assert parsed["message"] == "I'm late"


def test_whatsapp_parsing_rahul_kumar():
    """'Send message to Rahul Kumar saying hello.' parses multi-word contact as 'Rahul Kumar'."""
    parsed = parse_whatsapp_intent("Send message to Rahul Kumar saying hello.")
    assert parsed is not None
    assert parsed["contact"] == "Rahul Kumar"
    assert parsed["message"] == "hello"


def test_whatsapp_parsing_rahul_k():
    """'Send message to Rahul K saying hello.' parses contact as 'Rahul K'."""
    parsed = parse_whatsapp_intent("Send message to Rahul K saying hello.")
    assert parsed is not None
    assert parsed["contact"] == "Rahul K"
    assert parsed["message"] == "hello"


def test_whatsapp_ambiguous_contact_requires_selection():
    """Contact resolver returns AMBIGUOUS_CONTACT when multiple contacts match, asking user to select."""
    from services.automation.whatsapp_contact_resolver import WhatsAppContactResolver, ContactIdentity, ResolutionStatus

    resolver = WhatsAppContactResolver()
    candidates = [
        ContactIdentity(display_name="Rahul Kumar", phone_number="+919876500001"),
        ContactIdentity(display_name="Rahul Sharma", phone_number="+919876500002")
    ]
    res = resolver.resolve("Rahul", candidates)
    assert res.status == ResolutionStatus.AMBIGUOUS
    assert res.selected_contact is None
    assert "multiple" in (res.clarification_question or "").lower() or "which" in (res.clarification_question or "").lower()


# ==============================================================================
# 4. WHATSAPP UI STATE & CHAT SELECTION TESTS (FAILURE 7, 8, 9)
# ==============================================================================

def test_whatsapp_wrong_chat_header_strictly_blocks_send():
    """
    When active chat header in WhatsApp ('@VenkataReddyKummitha') does not match
    expected recipient ('Harshith'), send is strictly BLOCKED.
    """
    automation = WhatsAppAutomation()
    
    # Mock candidate search finding Harshith
    cand = MagicMock()
    cand.display_name = "Harshith"
    cand.normalized_name = "harshith"
    cand.phone_number = "+919876543211"
    cand.phone_source = "local_cache"
    cand.phone_verified = True

    resolution = MagicMock()
    resolution.status.value = "EXACT"
    resolution.selected_contact = cand
    resolution.phone = "+919876543211"
    resolution.alternatives = []

    with patch.object(automation, "focus_whatsapp_window", return_value=(True, 1111)), \
         patch.object(automation, "_activate_and_type_search_live", return_value=True), \
         patch.object(automation, "_open_candidate_live", return_value=True), \
         patch.object(automation, "_get_active_chat_title_live", return_value="@VenkataReddyKummitha"), \
         patch("services.automation.whatsapp_automation.WhatsAppContactResolutionSession.execute_search_session", return_value=(MagicMock(), resolution, {"Harshith": (100, 100)})):

        res = automation._send_via_ui_automation("Harshith", "I am late")
        assert res.success is False
        assert res.verified is False
        assert res.error == "CHAT_HEADER_MISMATCH"
        assert res.verification_status == "CHAT_NOT_VERIFIED"
        assert "BLOCKED" in res.verification_reason


def test_whatsapp_correct_chat_header_verifies_successfully():
    """
    When active chat header in WhatsApp matches expected recipient,
    it transitions cleanly past conversation verification.
    """
    automation = WhatsAppAutomation()

    cand = MagicMock()
    cand.display_name = "Harshith"
    cand.normalized_name = "harshith"
    cand.phone_number = "+919876543211"
    cand.phone_source = "WHATSAPP_VERIFIED"
    cand.phone_verified = True

    resolution = MagicMock()
    resolution.status.value = "EXACT"
    resolution.selected_contact = cand
    resolution.phone = "+919876543211"
    resolution.alternatives = []

    with patch.object(automation, "focus_whatsapp_window", return_value=(True, 1111)), \
         patch.object(automation, "_activate_and_type_search_live", return_value=True), \
         patch.object(automation, "_open_candidate_live", return_value=True), \
         patch.object(automation, "_get_active_chat_title_live", return_value="Harshith"), \
         patch.object(automation, "_find_composer_live", return_value=MagicMock()), \
         patch.object(automation, "_enter_message_live", return_value=True), \
         patch.object(automation, "_find_and_invoke_send_live", return_value=True), \
         patch.object(automation, "_verify_last_sent_message", return_value=True), \
         patch("services.automation.whatsapp_automation.WhatsAppContactResolutionSession.execute_search_session", return_value=(MagicMock(), resolution, {"Harshith": (100, 100)})):

        res = automation._send_via_ui_automation("Harshith", "I am late", phone_verified=True)
        assert res.success is True
        assert res.verified is True
        assert res.verification_status in ("VERIFIED", "MESSAGE_SEND_VERIFIED")


# ==============================================================================
# 5. SPOTIFY READINESS & RECOVERY TESTS (FAILURE 3 & 4)
# ==============================================================================

def test_spotify_hung_window_detected_as_not_ready():
    """
    When Spotify window exists but Win32 IsHungAppWindow indicates it is hung/unresponsive,
    verify_spotify_readiness returns (False, 'SPOTIFY_NOT_READY', None) and open_app does not report success.
    """
    with patch("actions.app_actions.focus_existing_window", return_value=False), \
         patch("actions.app_actions.verify_spotify_readiness", return_value=(False, "SPOTIFY_NOT_READY", None)), \
         patch("os.startfile"):

        res = open_app("spotify")
        assert res.success is False
        assert "not ready" in (res.error or "").lower() or "not ready" in (res.output or "").lower() or "could not verify" in (res.error or "").lower()


def test_spotify_duplicate_launch_guard():
    """
    When Spotify launch is already in progress (SPOTIFY_STARTING),
    a second open_app request does NOT launch another subprocess or protocol instance.
    """
    import actions.app_actions as app_actions

    with app_actions._spotify_lock:
        app_actions._spotify_state = "SPOTIFY_STARTING"
        app_actions._spotify_last_launch_time = time.time()

    with patch("actions.app_actions.verify_spotify_readiness", return_value=(True, "SPOTIFY_READY", 9999)), \
         patch("os.startfile") as mock_startfile:

        res = open_app("spotify")
        # Should succeed because it became ready, but startfile should NOT have been called again!
        assert res.success is True
        mock_startfile.assert_not_called()
