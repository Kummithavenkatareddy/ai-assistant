"""Canonical Interaction Package for SAM (Phase 9R-C7).

Unifies input ingestion, session/turn lifecycle, Layer 1/Laya routing,
pending clarifications/confirmations, conversation management, context
assembly/retrieval, and voice coordination under clear single-owner boundaries.
"""

from interaction.input_pipeline import (
    UnifiedInputPipeline,
    PipelineRoutingRecord,
    get_unified_pipeline,
    set_unified_pipeline,
    reset_unified_pipeline,
)
from interaction.sessions import (
    SessionContext,
    TurnContext,
    TaskContext,
    SessionManager,
    get_session_manager,
    reset_session_manager,
)
from interaction.context import (
    ContextManager,
    ContextAssembler,
    get_context_manager,
    reset_context_manager,
    format_context_for_llm,
)
from interaction.pending import (
    PendingInteraction,
    PendingInteractionManager,
    get_pending_interaction_manager,
    reset_pending_interaction_manager,
    ConfirmationManager,
    get_confirmation_manager,
    reset_confirmation_manager,
)
from interaction.routing import (
    InteractionType,
    InteractionDecision,
    Layer1IntentRouter,
    get_layer1_intent_router,
    TaskOwnershipResolver,
    get_task_ownership_resolver,
)
from interaction.conversation import (
    ConversationManager,
    get_conversation_manager,
    reset_conversation_manager,
)

__all__ = [
    "UnifiedInputPipeline",
    "PipelineRoutingRecord",
    "get_unified_pipeline",
    "set_unified_pipeline",
    "reset_unified_pipeline",
    "SessionContext",
    "TurnContext",
    "TaskContext",
    "SessionManager",
    "get_session_manager",
    "reset_session_manager",
    "ContextManager",
    "ContextAssembler",
    "get_context_manager",
    "reset_context_manager",
    "format_context_for_llm",
    "PendingInteraction",
    "PendingInteractionManager",
    "get_pending_interaction_manager",
    "reset_pending_interaction_manager",
    "ConfirmationManager",
    "get_confirmation_manager",
    "reset_confirmation_manager",
    "InteractionType",
    "InteractionDecision",
    "Layer1IntentRouter",
    "get_layer1_intent_router",
    "TaskOwnershipResolver",
    "get_task_ownership_resolver",
    "ConversationManager",
    "get_conversation_manager",
    "reset_conversation_manager",
]
