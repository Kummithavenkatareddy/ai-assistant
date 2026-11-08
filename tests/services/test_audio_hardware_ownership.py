"""
Tests for Audio Hardware Exclusivity and Ownership Invariants via AudioLockManager.
Verifies:
- Single physical microphone owner invariant via AudioLockManager.
- Rejection of competing audio capture threads.
"""

import pytest
from services.audio.audio_lock import (
    acquire_microphone,
    acquire_microphone_lock,
    release_microphone_lock,
    get_current_microphone_owner,
)


class TestAudioHardwareOwnership:
    """Verifies strict single-owner microphone exclusivity invariants."""

    def test_single_owner_audio_lock_prevents_competing_threads(self):
        # 1. Primary owner acquires microphone
        acquired = acquire_microphone_lock(owner="AudioInputRuntime", timeout=2.0)
        assert acquired is True
        assert get_current_microphone_owner() == "AudioInputRuntime"

        # 2. Competing component attempts to open microphone simultaneously
        competing_acquired = acquire_microphone_lock(owner="CompetingCaptureThread", timeout=0.1)
        assert competing_acquired is False

        # 3. Context manager raises TimeoutError if device is held
        with pytest.raises(TimeoutError) as exc_info:
            with acquire_microphone(owner="CompetingEngine", timeout=0.1):
                pass
        assert "AudioInputRuntime" in str(exc_info.value)

        # 4. Release ownership cleanly
        release_microphone_lock(owner="AudioInputRuntime")

