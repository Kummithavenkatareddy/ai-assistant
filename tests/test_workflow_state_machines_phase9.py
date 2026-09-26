import pytest
from core.orchestrator import Orchestrator
from core.workflow_state_machine import (
    WhatsAppWorkflowStateMachine,
    SpotifyWorkflowStateMachine,
    BrowserSearchWorkflowStateMachine,
    WorkflowType,
    InvalidWorkflowTransitionError,
)
from core.pending_interaction import PendingInteractionManager


@pytest.fixture(autouse=True)
def cleanup_pim():
    pim = PendingInteractionManager.get_instance()
    pim.clear()
    yield
    pim.clear()


def test_whatsapp_workflow_full_state_transitions():
    """
    Tests complete WhatsApp state machine progression:
    INIT -> WAITING_FOR_CONTACT -> WAITING_FOR_MESSAGE -> WAITING_CONFIRMATION -> EXECUTING_SEND -> VERIFYING_DELIVERY -> COMPLETED
    """
    orchestrator = Orchestrator()

    # 1. Create with no slots
    wf = orchestrator.create_workflow("WHATSAPP", params={})
    assert wf.current_state == "WAITING_FOR_CONTACT"
    assert wf.waiting_for == "contact"
    assert wf.prompt_question == "Who would you like to message?"

    # 2. Fill contact
    res_contact = orchestrator.continue_workflow(wf, "Rahul")
    assert res_contact["status"] == "CONTINUE"
    assert wf.current_state == "WAITING_FOR_MESSAGE"
    assert wf.waiting_for == "message"
    assert "Rahul" in wf.prompt_question

    # 3. Fill message
    res_msg = orchestrator.continue_workflow(wf, "I'll be home in 10 minutes")
    assert res_msg["status"] == "CONTINUE"
    assert wf.current_state == "WAITING_CONFIRMATION"
    assert wf.waiting_for == "confirmation"
    assert "Send 'I'll be home in 10 minutes' to Rahul" in wf.prompt_question

    # 4. Confirm affirmatively
    res_conf = orchestrator.continue_workflow(wf, "send it")
    assert res_conf["status"] == "CONTINUE"
    assert wf.current_state == "EXECUTING_SEND"

    # 5. Check action payload
    action = wf.get_next_action()
    assert action == {
        "action": "whatsapp_send",
        "contact": "Rahul",
        "message": "I'll be home in 10 minutes",
        "platform": "whatsapp",
    }

    # 6. Verify delivery
    ok, reason = wf.verify_step({"success": True, "verified": True})
    assert ok is True
    assert wf.current_state == "COMPLETED"
    assert wf.is_terminal is True


def test_whatsapp_confirmation_rejected_transitions_to_cancelled():
    """Tests that rejection or cancellation in confirmation state cancels the workflow."""
    orchestrator = Orchestrator()
    wf = orchestrator.create_workflow("WHATSAPP", params={"contact": "Rahul", "message": "Hello"})
    assert wf.current_state == "WAITING_CONFIRMATION"

    res = orchestrator.continue_workflow(wf, "no")
    assert res["status"] == "CANCELLED"
    assert wf.current_state == "CANCELLED"
    assert wf.is_terminal is True


def test_spotify_workflow_state_transitions_and_ui_verification():
    """
    Tests Spotify playback workflow:
    INIT -> LAUNCHING_APP -> VERIFYING_APP_READY -> SEARCHING_TRACK -> TRIGGERING_PLAYBACK -> VERIFYING_PLAYBACK -> COMPLETED
    Ensures process launch alone is NOT assumed to mean playback readiness.
    """
    orchestrator = Orchestrator()

    wf = orchestrator.create_workflow("SPOTIFY", params={"query": "Believer by Imagine Dragons"})
    assert isinstance(wf, SpotifyWorkflowStateMachine)
    assert wf.current_state == "LAUNCHING_APP"

    # Step 1 action: Launch App
    action = wf.get_next_action()
    assert action == {"action": "open_app", "target": "spotify"}

    # Process launched -> Move to verifying UI readiness
    wf.on_app_launched()
    assert wf.current_state == "VERIFYING_APP_READY"

    # Verification: Process alive but window/player NOT ready -> must fail!
    wf_fail = SpotifyWorkflowStateMachine(query="Test Song")
    wf_fail.on_app_launched()
    ready_fail = wf_fail.verify_app_ready(window_ready=True, player_ready=False)
    assert ready_fail is False
    assert wf_fail.current_state == "FAILED"
    assert wf_fail.error == "SPOTIFY_UI_NOT_READY"

    # Verification: Both window and player ready -> Proceeds to search track
    ready_ok = wf.verify_app_ready(window_ready=True, player_ready=True)
    assert ready_ok is True
    assert wf.current_state == "SEARCHING_TRACK"

    # Step 2 action: Search Track
    search_action = wf.get_next_action()
    assert search_action == {"action": "spotify_search", "query": "Believer by Imagine Dragons"}

    # Search completed -> Move to playback trigger
    wf.transition_to("TRIGGERING_PLAYBACK", reason="SEARCH_COMPLETED")
    assert wf.current_state == "TRIGGERING_PLAYBACK"

    # Step 3 action: Play
    play_action = wf.get_next_action()
    assert play_action == {"action": "spotify_play", "query": "Believer by Imagine Dragons"}

    wf.on_playback_triggered()
    assert wf.current_state == "VERIFYING_PLAYBACK"

    # Step 4: Verify playback
    play_ok = wf.verify_playback(is_playing=True)
    assert play_ok is True
    assert wf.current_state == "COMPLETED"


def test_browser_search_workflow_state_transitions():
    """
    Tests Browser search workflow:
    INIT -> LAUNCHING_BROWSER -> VERIFYING_BROWSER_READY -> NAVIGATING_OR_SEARCHING -> VERIFYING_PAGE_LOAD -> COMPLETED
    """
    orchestrator = Orchestrator()

    wf = orchestrator.create_workflow("BROWSER_SEARCH", params={"query": "weather in Bengaluru"})
    assert isinstance(wf, BrowserSearchWorkflowStateMachine)
    assert wf.current_state == "LAUNCHING_BROWSER"

    wf.on_browser_launched()
    assert wf.current_state == "VERIFYING_BROWSER_READY"

    ready = wf.verify_browser_ready(browser_ready=True)
    assert ready is True
    assert wf.current_state == "NAVIGATING_OR_SEARCHING"

    nav_action = wf.get_next_action()
    assert nav_action == {"action": "browser_search", "query": "weather in Bengaluru"}

    wf.on_navigation_attempted()
    assert wf.current_state == "VERIFYING_PAGE_LOAD"

    loaded = wf.verify_page_load(page_loaded=True)
    assert loaded is True
    assert wf.current_state == "COMPLETED"


def test_workflow_interruption_and_resumption():
    """Tests interrupting and resuming an active workflow."""
    orchestrator = Orchestrator()

    wf = orchestrator.create_workflow("WHATSAPP", params={"contact": "Rahul"})
    assert wf.current_state == "WAITING_FOR_MESSAGE"

    # User interrupts
    orchestrator.interrupt_workflow(wf)
    assert wf.current_state == "INTERRUPTED"

    # Sam resumes
    orchestrator.resume_workflow(wf)
    assert wf.current_state == "WAITING_FOR_MESSAGE"

    # Workflow can continue normally
    res = orchestrator.continue_workflow(wf, "See you soon")
    assert res["status"] == "CONTINUE"
    assert wf.current_state == "WAITING_CONFIRMATION"


def test_invalid_state_transitions_raise_error():
    """Tests that attempting invalid/illegal transitions raises InvalidWorkflowTransitionError."""
    wf = WhatsAppWorkflowStateMachine(contact="Rahul")
    assert wf.current_state == "WAITING_FOR_MESSAGE"

    # Cannot jump directly from WAITING_FOR_MESSAGE to EXECUTING_SEND without filling message/confirmation
    with pytest.raises(InvalidWorkflowTransitionError):
        wf.transition_to("EXECUTING_SEND")

    # Cannot transition directly to COMPLETED from WAITING_FOR_MESSAGE
    with pytest.raises(InvalidWorkflowTransitionError):
        wf.complete()

    # Cannot transition from terminal COMPLETED state to EXECUTING_SEND
    wf.current_state = "COMPLETED"
    with pytest.raises(InvalidWorkflowTransitionError):
        wf.transition_to("EXECUTING_SEND")


def test_pending_interaction_synchronization_with_workflow_state():
    """Tests that PendingInteraction accurately reflects workflow state without competing router issues."""
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    wf = orchestrator.create_workflow("WHATSAPP", params={})
    assert wf.current_state == "WAITING_FOR_CONTACT"

    pending = pim.get_active()
    assert pending is not None
    assert pending.waiting_for == "contact"
    assert pending.missing_slots == ["contact", "message"]

    # Provide contact
    orchestrator.continue_workflow(wf, "Suhas")
    pending_updated = pim.get_active()
    assert pending_updated is not None
    assert pending_updated.waiting_for == "message"
    assert pending_updated.missing_slots == ["message"]
    assert pending_updated.known_entities["contact"] == "Suhas"

    # Cancel workflow
    orchestrator.cancel_workflow(wf)
    assert pim.get_active() is None
