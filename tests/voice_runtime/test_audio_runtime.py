"""
Unit tests for AudioRuntime and AudioOutput lifecycle.
"""

import numpy as np
import pytest
from voice_runtime.audio_runtime import AudioRuntime
from voice_runtime.runtime_state import AudioDeviceStatus


def test_audio_runtime_initialization():
    runtime = AudioRuntime()
    status = runtime.get_speaker_status()
    assert isinstance(status, AudioDeviceStatus)
    assert status.is_active is True
    assert status.device_index >= 0
    runtime.shutdown()


def test_audio_runtime_pcm_conversion():
    runtime = AudioRuntime()
    # Test mono-to-stereo int16 conversion without crashing
    short_silence = np.zeros(2400, dtype=np.float32)
    # Output playback with zero amplitude
    result = runtime.play(short_silence, sample_rate=24000, channels=2, request_id="TEST-SILENCE", blocking=True)
    assert result is True
    runtime.shutdown()
