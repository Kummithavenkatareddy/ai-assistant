"""
Canonical Layer-1 Voice Interaction Contracts and Router for Sam / Buddy.
core/interaction/
"""

from contracts.decision_routing import InteractionType, InteractionDecision
from interaction.routing.layer1_router import (
    Layer1IntentRouter,
    get_layer1_intent_router,
    reset_layer1_intent_router,
)
from interaction.routing.laya_classifier import (
    LayaIntentClassifier,
    LayaDecisionResult,
    get_laya_classifier,
    reset_laya_classifier,
)
from interaction.routing.pending_resolver import (
    PendingInteractionResolver,
    get_pending_interaction_resolver,
    reset_pending_interaction_resolver,
)

__all__ = [
    "InteractionType",
    "InteractionDecision",
    "Layer1IntentRouter",
    "get_layer1_intent_router",
    "reset_layer1_intent_router",
    "LayaIntentClassifier",
    "LayaDecisionResult",
    "get_laya_classifier",
    "reset_laya_classifier",
    "PendingInteractionResolver",
    "get_pending_interaction_resolver",
    "reset_pending_interaction_resolver",
]

from interaction.routing.task_ownership import (
    OwnershipDecision,
    OwnershipResolutionResult,
    TaskOwnershipResolver,
    get_task_ownership_resolver,
)  # noqa: F401
