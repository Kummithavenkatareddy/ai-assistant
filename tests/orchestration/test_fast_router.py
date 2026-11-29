"""
Canonical fast addressing & Layer-1 intent classification tests (migrated from core/fast_router.py).
"""

from interaction.routing.layer1_router import normalize_addressing, get_layer1_intent_router, InteractionType


def test_addressing_normalization():
    """Verify addressing prefixes are stripped cleanly."""
    assert normalize_addressing("hey sam open chrome") == "open chrome"
    assert normalize_addressing("sam, play jazz") == "play jazz"
    assert normalize_addressing("open calculator") == "open calculator"


def test_canonical_deterministic_classification():
    """Verify fast classification of common commands vs chat via Layer1IntentRouter."""
    router = get_layer1_intent_router()
    res_app = router.classify("open chrome")
    assert res_app.interaction_type == InteractionType.TASK

    res_chat = router.classify("who are you")
    assert res_chat.interaction_type == InteractionType.CHAT
