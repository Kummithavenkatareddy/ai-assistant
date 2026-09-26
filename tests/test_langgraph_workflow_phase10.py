import pytest
from core.orchestrator import Orchestrator, OrchestrationDecisionType, ExecutionRoute, ExecutionMode
from core.langgraph_workflow import LangGraphWhatsAppWorkflow, HAS_LANGGRAPH
from core.pending_interaction import PendingInteractionManager


@pytest.fixture(autouse=True)
def cleanup_pim():
    pim = PendingInteractionManager.get_instance()
    pim.clear()
    yield
    pim.clear()


def test_1_simple_commands_never_require_langgraph():
    """
    TEST 1: Simple deterministic commands (e.g. open browser, open word)
    must NEVER require LangGraph and execute directly via SamHarness.
    """
    orchestrator = Orchestrator()

    for cmd in ["open browser", "open word", "open spotify", "open chrome"]:
        dec = orchestrator.process_turn(cmd)
        assert dec.decision_type == OrchestrationDecisionType.NEW_TASK
        assert dec.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
        assert dec.execution_mode == ExecutionMode.DIRECT
        assert dec.delegate == "SamHarness"


def test_2_conversation_never_requires_langgraph():
    """
    TEST 2: Conversational queries (e.g. Q&A, chat, time, general questions)
    must NEVER require LangGraph and route to ConversationManager.
    """
    orchestrator = Orchestrator()

    for query in ["what time is it", "tell me about Python decorators", "how are you doing", "what is the weather today"]:
        dec = orchestrator.process_turn(query)
        assert dec.decision_type == OrchestrationDecisionType.CONVERSATION
        assert dec.execution_route == ExecutionRoute.CONVERSATION
        assert dec.execution_mode == ExecutionMode.CONVERSATIONAL
        assert dec.delegate == "ConversationManager"


def test_3_complex_workflow_enters_langgraph():
    """
    TEST 3: Complex multi-step task (WhatsApp messaging) successfully enters
    LangGraph workflow and executes explicit graph transitions.
    """
    orchestrator = Orchestrator()

    wf = orchestrator.create_workflow("WHATSAPP", params={}, use_langgraph=True)
    assert isinstance(wf, LangGraphWhatsAppWorkflow)
    assert wf.current_state == "WAITING_FOR_CONTACT"
    assert wf.waiting_for == "contact"
    assert wf.prompt_question == "Who would you like to message?"


def test_4_workflow_state_persists_correctly():
    """
    TEST 4: LangGraph workflow state, slots, and missing slot tracking persist correctly across turns.
    """
    orchestrator = Orchestrator()

    wf = orchestrator.create_workflow("WHATSAPP", params={}, use_langgraph=True)
    assert wf.current_state == "WAITING_FOR_CONTACT"

    # Fill contact
    res1 = orchestrator.continue_workflow(wf, "Rahul")
    assert res1["status"] == "CONTINUE"
    assert wf.current_state == "WAITING_FOR_MESSAGE"
    assert wf.waiting_for == "message"
    assert wf.state["contact"] == "Rahul"

    # Fill message
    res2 = orchestrator.continue_workflow(wf, "Meeting at 5 PM")
    assert res2["status"] == "CONTINUE"
    assert wf.current_state == "WAITING_CONFIRMATION"
    assert wf.waiting_for == "confirmation"
    assert wf.state["message"] == "Meeting at 5 PM"

    # Check action payload on confirmation
    res3 = orchestrator.continue_workflow(wf, "send it")
    assert res3["status"] == "CONTINUE"
    assert wf.current_state == "EXECUTING_SEND"
    action = wf.get_next_action()
    assert action == {
        "action": "whatsapp_send",
        "contact": "Rahul",
        "message": "Meeting at 5 PM",
        "platform": "whatsapp",
    }


def test_5_interruption_and_resumption_works():
    """
    TEST 5: Tests that interruption pauses LangGraph workflow and resumption restores state.
    """
    orchestrator = Orchestrator()

    wf = orchestrator.create_workflow("WHATSAPP", params={"contact": "Rahul"}, use_langgraph=True)
    assert wf.current_state == "WAITING_FOR_MESSAGE"

    # User interrupts
    orchestrator.interrupt_workflow(wf)
    assert wf.current_state == "INTERRUPTED"
    assert wf.state["interrupted"] is True

    # Orchestrator resumes
    orchestrator.resume_workflow(wf)
    assert wf.current_state == "WAITING_FOR_MESSAGE"
    assert wf.state["interrupted"] is False


def test_6_cancellation_works():
    """
    TEST 6: Cancellation cleanly stops LangGraph workflow and clears active task context.
    """
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    wf = orchestrator.create_workflow("WHATSAPP", params={"contact": "Rahul", "message": "Hi"}, use_langgraph=True)
    assert wf.current_state == "WAITING_CONFIRMATION"
    assert pim.get_active() is not None

    res = orchestrator.continue_workflow(wf, "cancel")
    assert res["status"] == "CANCELLED"
    assert wf.current_state == "CANCELLED"
    assert wf.is_terminal is True
    assert pim.get_active() is None


def test_7_verification_controls_transitions():
    """
    TEST 7: Verification outcome authoritatively controls whether LangGraph transitions
    to COMPLETED (on verified success) or FAILED (on verification failure).
    """
    # 7a. Verified success -> COMPLETED
    wf_ok = LangGraphWhatsAppWorkflow(contact="Rahul", message="Hello", require_confirmation=False)
    assert wf_ok.current_state == "EXECUTING_SEND"
    ok, msg = wf_ok.verify_step({"success": True, "verified": True})
    assert ok is True
    assert wf_ok.current_state == "COMPLETED"

    # 7b. Failed verification -> FAILED
    wf_fail = LangGraphWhatsAppWorkflow(contact="Rahul", message="Hello", require_confirmation=False)
    assert wf_fail.current_state == "EXECUTING_SEND"
    fail_ok, fail_msg = wf_fail.verify_step({"success": True, "verified": False, "failure_reason": "DELIVERY_UNVERIFIED"})
    assert fail_ok is False
    assert wf_fail.current_state == "FAILED"
    assert "DELIVERY_UNVERIFIED" in wf_fail.state["error"]


def test_8_workflow_completion_releases_task_ownership():
    """
    TEST 8: On LangGraph workflow completion, task ownership is immediately released.
    """
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    wf = orchestrator.create_workflow("WHATSAPP", params={"contact": "Rahul", "message": "Hi"}, use_langgraph=True)
    assert pim.get_active() is not None

    # Confirm and execute
    orchestrator.continue_workflow(wf, "yes")
    assert wf.current_state == "EXECUTING_SEND"

    # Step verification completes workflow
    wf.verify_step({"success": True, "verified": True})
    assert wf.current_state == "COMPLETED"

    # Active pending interaction is completely cleared and released
    assert pim.get_active() is None
    active_ctx = orchestrator.get_active_task_context()
    assert active_ctx is None
