"""
Canonical Layer-1 Voice Interaction Contracts for Sam / Buddy.

Backward-compatible re-export wrapper; canonical definitions live in
contracts.decision_routing to preserve runtime-neutral contracts.
"""

from contracts.decision_routing import InteractionType, InteractionDecision

__all__ = ["InteractionType", "InteractionDecision"]
