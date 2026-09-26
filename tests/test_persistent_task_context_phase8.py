import time
import pytest
from core.orchestrator import (
    Orchestrator,
    OrchestrationDecisionType,
    ExecutionRoute,
    ExecutionMode,
)
from core.task_context import TaskContext
from core.pending_interaction import PendingInteraction, PendingInteractionManager


@pytest.fixture(autouse=True)
def cleanup_pim():
    pim = PendingInteractionManager.get_instance()
    pim.clear()
    yield
    pim.clear()


def test_inspect_active_task_answers_all_eight_questions():
    """
    Tests that Orchestrator.inspect_active_task answers:
    1. What task is active?
    2. What is it waiting for?
    3. Does this input belong to it?
    4. What execution route should continue?
    5. Is the task still valid?
    6. Can it be resumed?
    7. Has ownership expired?
    8. Should a new task supersede it?
    """
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    # 1. No active task
    info_none = orchestrator.inspect_active_task()
    assert info_none["active_task_id"] is None
    assert info_none["is_valid"] is False
    assert info_none["can_resume"] is False
    assert info_none["has_ownership_expired"] is False

    # 2. Register an active task waiting for a contact
    pending = PendingInteraction(
        goal_id="goal_whatsapp_123",
        task_id="task_whatsapp_123",
        action="whatsapp_send",
        question="Who would you like to message?",
        missing_slots=["contact"],
        required_slots=["contact", "message"],
        known_entities={"message": "I will be late"},
        current_state="WAITING_FOR_USER",
        waiting_for="contact",
    )
    pim.register(pending)

    # 1. What task is active?
    info = orchestrator.inspect_active_task()
    assert info["active_task_id"] == "task_whatsapp_123"
    assert info["goal_id"] == "goal_whatsapp_123"
    assert info["task_type"] == "whatsapp_send"

    # 2. What is it waiting for?
    assert info["waiting_for"] == "contact"
    assert info["missing_slots"] == ["contact"]

    # 3. Does this input belong to it?
    belongs_valid, filled, reason = orchestrator.evaluate_task_ownership("Rahul", pim.get_active())
    assert belongs_valid is True
    assert filled == {"contact": "Rahul"}

    belongs_invalid, _, _ = orchestrator.evaluate_task_ownership("open word", pim.get_active())
    assert belongs_invalid is False

    # 4. What execution route should continue?
    assert info["execution_route"] == ExecutionRoute.WORKFLOW.value
    assert info["execution_mode"] == ExecutionMode.PLANNED.value

    # 5. Is the task still valid?
    assert info["is_valid"] is True

    # 6. Can it be resumed?
    assert info["can_resume"] is True

    # 7. Has ownership expired?
    assert info["has_ownership_expired"] is False

    # 8. Should a new task supersede it?
    supersede_cmd, reason_cmd = orchestrator.should_supersede("open word")
    assert supersede_cmd is True
    assert "NEW_COMMAND" in reason_cmd

    supersede_cont, reason_cont = orchestrator.should_supersede("Rahul")
    assert supersede_cont is False
    assert "VALID_CONTINUATION" in reason_cont


def test_task_context_serialization_and_recovery():
    """Tests full serialization, deserialization, and recovery roundtrip."""
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    original_ctx = TaskContext(
        task_id="task_calc_999",
        goal_id="goal_calc_999",
        session_id="session_abc",
        task_type="calculator",
        current_state="WAITING_FOR_USER",
        current_step="expression_input",
        waiting_for="expression",
        original_request="Calculate something for me",
        prompt_question="What expression would you like to calculate?",
        required_slots=["expression"],
        missing_slots=["expression"],
        known_entities={"mode": "standard"},
        execution_route="WORKFLOW",
        execution_mode="PLANNED",
    )

    serialized = orchestrator.serialize_task_context(original_ctx)
    assert serialized["task_id"] == "task_calc_999"
    assert serialized["waiting_for"] == "expression"
    assert serialized["session_id"] == "session_abc"

    recovered_ctx = orchestrator.deserialize_task_context(serialized)
    assert recovered_ctx.task_id == original_ctx.task_id
    assert recovered_ctx.goal_id == original_ctx.goal_id
    assert recovered_ctx.waiting_for == "expression"
    assert recovered_ctx.is_valid is True
    assert recovered_ctx.can_resume is True

    # Restore into active interaction manager
    orchestrator.restore_task_context(recovered_ctx)
    active = orchestrator.get_active_task_context(session_id="session_abc")
    assert active is not None
    assert active.task_id == "task_calc_999"
    assert active.missing_slots == ["expression"]


def test_expired_task_context_releases_ownership():
    """Tests that expired task contexts are marked invalid and automatically released."""
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    # Create an expired pending interaction
    pending = PendingInteraction(
        goal_id="goal_expired_1",
        task_id="task_expired_1",
        question="Are you still there?",
        missing_slots=["confirmation"],
        created_at=time.time() - 400.0,
        expires_at=time.time() - 100.0,
    )
    pim.register(pending)

    active_ctx = orchestrator.get_active_task_context()
    assert active_ctx is None

    info = orchestrator.inspect_active_task()
    assert info["is_valid"] is False
    assert info["active_task_id"] is None


def test_terminal_state_task_contexts_are_not_resumable():
    """Tests that completed, failed, or cancelled contexts cannot be resumed."""
    terminal_states = ["COMPLETED", "SUCCEEDED", "FAILED", "CANCELLED", "SESSION_ENDED"]
    for term_state in terminal_states:
        ctx = TaskContext(
            task_id=f"task_{term_state.lower()}",
            goal_id=f"goal_{term_state.lower()}",
            current_state=term_state,
        )
        assert ctx.is_valid is False
        assert ctx.can_resume is False


def test_no_orphaned_pending_interactions_on_new_command_process():
    """
    Tests that when an unrelated new command is processed, it executes cleanly
    and does not corrupt or orphan the task ownership flow.
    """
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    pending = PendingInteraction(
        goal_id="goal_pending_active",
        task_id="task_pending_active",
        question="Which contact would you like to message?",
        missing_slots=["contact"],
        waiting_for="contact",
    )
    pim.register(pending)

    # Process independent new command "open browser"
    decision = orchestrator.process_turn("open browser")
    assert decision.decision_type == OrchestrationDecisionType.NEW_TASK
    assert decision.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert decision.filled_slots == {}


def test_cancellation_releases_task_context_cleanly():
    """Tests that user cancellation cleans up active task context completely."""
    orchestrator = Orchestrator()
    pim = PendingInteractionManager.get_instance()

    pending = PendingInteraction(
        goal_id="goal_to_cancel",
        task_id="task_to_cancel",
        question="Confirm sending?",
        missing_slots=["confirmation"],
        waiting_for="confirmation",
    )
    pim.register(pending)

    decision = orchestrator.process_turn("cancel")
    assert decision.decision_type == OrchestrationDecisionType.CANCEL_TASK
    assert decision.target_goal_id == "goal_to_cancel"

    # Verify context is released
    active_after = orchestrator.get_active_task_context()
    assert active_after is None
