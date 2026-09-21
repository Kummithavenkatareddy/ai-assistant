"""
Unit tests for TTSRuntime lifecycle and state transitions.
"""

import time
import pytest
from voice_runtime.tts_runtime import TTSRuntime
from voice_runtime.runtime_state import TTSState


def test_tts_runtime_state_transitions():
    tts = TTSRuntime()
    assert tts.get_state() == TTSState.IDLE
    assert tts.is_speaking() is False
    tts.shutdown()


def test_tts_runtime_suppression_and_queue():
    tts = TTSRuntime()
    req_id = tts.speak("Test suppression speech", request_id="TEST-SUPPRESS")
    assert req_id == "TEST-SUPPRESS"
    assert tts.is_speaking_or_queued() is True
    # Test stop/interrupt
    tts.stop()
    assert tts.get_state() == TTSState.INTERRUPTED
    tts.shutdown()
