"""
Unit tests for services/audio/ and audio hardware exclusivity.
"""

from services.audio.audio_lock import acquire_microphone, acquire_microphone_lock, release_microphone_lock


def test_audio_hardware_lock_exclusivity():
    """Verify single-owner audio lock acquisition and release."""
    acquired = acquire_microphone_lock(owner="TestOwner", timeout=1.0)
    assert acquired is True

    # Attempt reacquisition from competing owner
    assert acquire_microphone_lock(owner="CompetingOwner", timeout=0.1) is False

    # Release
    release_microphone_lock(owner="TestOwner")
    assert acquire_microphone_lock(owner="CompetingOwner", timeout=0.5) is True
    release_microphone_lock(owner="CompetingOwner")
