"""Canonical Conversation Manager package (Phase 9R-C7)."""

from interaction.conversation.manager import (
    ConversationManager,
    get_conversation_manager,
    reset_conversation_manager,
)

__all__ = ["ConversationManager", "get_conversation_manager", "reset_conversation_manager"]
