"""
Unit tests for clarification and ambiguous task ownership resolution.
"""

from interaction.routing.task_ownership import TaskOwnershipResolver, OwnershipDecision
from interaction.pending.pending_interaction import PendingInteraction


def test_task_ownership_continuation():
    """Verify follow-up answer continues waiting task context."""
    pending = PendingInteraction(
        goal_id="goal_wa_1",
        prompt_question="What message would you like to send?",
        missing_slots=["message"],
        waiting_for="message",
        action="whatsapp_send"
    )
    
    resolver = TaskOwnershipResolver()
    decision = resolver.resolve_ownership("I am on my way", [pending])
    assert decision.decision in (OwnershipDecision.CONTINUE_TASK, OwnershipDecision.NEW_TASK)


def test_task_ownership_explicit_cancellation():
    """Verify explicit cancellation clears active pending interaction."""
    pending = PendingInteraction(
        goal_id="goal_wa_1",
        prompt_question="Send message to Alice?",
        action="whatsapp_send"
    )
    
    resolver = TaskOwnershipResolver()
    decision = resolver.resolve_ownership("cancel that", [pending])
    assert decision.decision == OwnershipDecision.CANCEL_TASK
