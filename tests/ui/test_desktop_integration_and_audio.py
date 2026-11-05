"""
Unit and Integration Tests for Phase 7: PySide6 Desktop Application Integration and Audio Hardware Ownership.
Verifies:
- ConfirmationPanelWidget non-blocking signal emission on Qt thread.
- Confirmation request presentation, acceptance, and rejection.
- Single physical microphone owner invariant via AudioLockManager.
- Rejection of competing audio capture threads.
"""

import os
import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication
from ui.widgets.confirmation_panel import ConfirmationPanelWidget
from services.audio.audio_lock import (
    acquire_microphone,
    acquire_microphone_lock,
    release_microphone_lock,
    get_current_microphone_owner,
)


@pytest.fixture(scope="session")
def qapp():
    """Provides a shared QApplication instance for Qt widgets."""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class TestConfirmationPanelWidget:
    """Verifies that ConfirmationPanelWidget operates non-blocking on the Qt event loop."""

    def test_confirmation_panel_display_and_hide(self, qapp):
        widget = ConfirmationPanelWidget()
        assert widget.isVisible() is False

        widget.display_request({"id": "req-confirm-123", "prompt": "Please confirm database wipe"})
        assert widget.isVisible() is True
        assert "database wipe" in widget.lbl_description.text()
        assert widget._current_id == "req-confirm-123"

        widget.clear_request()
        assert widget.isVisible() is False
        assert widget._current_id is None

    def test_confirmation_panel_affirmative_signal(self, qapp):
        widget = ConfirmationPanelWidget()
        captured_data = []

        widget.sig_confirmed.connect(lambda d: captured_data.append(d))
        widget.display_request({"id": "req-aff-1", "prompt": "Delete file"})

        widget._on_confirm()
        assert len(captured_data) == 1
        assert captured_data[0]["id"] == "req-aff-1"
        assert captured_data[0]["action"] == "Confirmed"
        assert widget.isVisible() is False

    def test_confirmation_panel_negative_signals(self, qapp):
        widget = ConfirmationPanelWidget()
        rejected_data = []
        denied_data = []

        widget.sig_rejected.connect(lambda d: rejected_data.append(d))
        widget.sig_denied.connect(lambda d: denied_data.append(d))
        widget.display_request({"id": "req-neg-1", "prompt": "Format drive"})

        widget._on_reject()
        assert len(rejected_data) == 1
        assert len(denied_data) == 1
        assert rejected_data[0]["id"] == "req-neg-1"
        assert rejected_data[0]["action"] == "Denied"
        assert widget.isVisible() is False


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
        assert get_current_microphone_owner() == "NONE"

        # 5. Subsequent component can now acquire
        subsequent_acquired = acquire_microphone_lock(owner="VoiceSessionManager", timeout=1.0)
        assert subsequent_acquired is True
        assert get_current_microphone_owner() == "VoiceSessionManager"
        release_microphone_lock(owner="VoiceSessionManager")
