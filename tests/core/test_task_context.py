"""
Unit tests for core/task_context.py and core/task_context_index.py.
"""

from core.task_context import TaskContext
from interaction.sessions.context import TurnContext


def test_task_context_lifecycle():
    """Verify TaskContext creation, slot filling, and expiration checks."""
    ctx = TaskContext(
        task_id="task_001",
        goal_id="goal_001",
        action="whatsapp_send",
        required_slots=["recipient", "message"],
        missing_slots=["recipient", "message"],
        current_state="WAITING_FOR_USER"
    )
    assert ctx.is_valid is True
    assert "recipient" in ctx.missing_slots

    # Update slot
    ctx.missing_slots.remove("recipient")
    ctx.resolved_inputs["recipient"] = "Alice"
    assert "recipient" not in ctx.missing_slots
    assert ctx.resolved_inputs["recipient"] == "Alice"


def test_turn_context_creation():
    """Verify TurnContext captures turn metadata and user input."""
    tc = TurnContext(
        session_id="sess_123",
        turn_id="turn_456",
        user_input="open notepad"
    )
    assert tc.session_id == "sess_123"
    assert tc.turn_id == "turn_456"
    assert tc.user_input == "open notepad"
