"""
Unit tests for services/vision/ and services/wakeword/.
"""

from unittest.mock import MagicMock, patch
from services.vision.ambiguity_resolver import AmbiguityResolver
from services.wakeword.supervisor import WakeWordSupervisor


def test_ambiguity_resolver_single_candidate():
    """Verify single candidate produces no ambiguity."""
    candidates = [MagicMock(label="Chrome icon", confidence=0.98, bbox=(10, 10, 50, 50))]
    resolution = AmbiguityResolver.resolve(candidates, "Chrome")
    assert resolution is None


def test_ambiguity_resolver_multiple_candidates():
    """Verify multiple distinct candidates trigger question generation."""
    candidates = [
        MagicMock(label="Top Chrome", confidence=0.9, bbox=(10, 10, 50, 50), to_dict=lambda: {"name": "Top"}),
        MagicMock(label="Bottom Chrome", confidence=0.88, bbox=(10, 500, 50, 540), to_dict=lambda: {"name": "Bottom"})
    ]
    resolution = AmbiguityResolver.resolve(candidates, "Chrome")
    assert resolution is not None
    assert "Chrome" in resolution.question


def test_wakeword_supervisor_initialization():
    """Verify WakeWordSupervisor initializes and exposes status."""
    sup = WakeWordSupervisor(target=lambda: None)
    assert sup is not None
    assert sup.status == "STOPPED"
