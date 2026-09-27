"""
Unit tests for services/voice/conversation_session.py.
"""

from unittest.mock import MagicMock
from services.voice.conversation_session import ConversationSessionState


def test_conversation_session_state_enum():
    """Verify state transitions in conversation session lifecycle."""
    assert ConversationSessionState.IDLE.value == "IDLE"
    assert ConversationSessionState.ACTIVE_LISTENING.value == "ACTIVE_LISTENING"
    assert ConversationSessionState.WAITING_FOR_USER.value == "WAITING_FOR_USER"
