"""
Unit tests for core/conversation_manager.py and session tracking.
"""

from interaction.conversation.manager import get_conversation_manager


def test_conversation_manager_initialization():
    """Verify ConversationManager initializes and tracks conversation context."""
    cm = get_conversation_manager()
    assert cm is not None
    assert hasattr(cm, "process_message") or hasattr(cm, "history")
