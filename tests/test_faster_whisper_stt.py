"""
Unit tests for Faster-Whisper STT Engine (Section 31).
"""

import time
import threading
import numpy as np
import pytest
from speech.stt_engine import FasterWhisperSTT, TranscriptionResult, get_stt_engine


def test_stt_initialization_and_health_check():
    """Verifies STT engine initializes and reports health correctly."""
    stt = FasterWhisperSTT(model_size="tiny.en")
    health = stt.health_check()
    assert health["provider"] == "faster_whisper"
    assert health["model"] == "tiny.en"


def test_stt_empty_and_silence_audio():
    """Verifies empty and silent audio returns empty transcript with LOW confidence."""
    stt = FasterWhisperSTT(model_size="tiny.en")

    # Empty array
    res_empty = stt.transcribe(np.array([], dtype=np.float32))
    assert res_empty.text == ""

    # Silence (1.0s of pure zeros)
    silence = np.zeros(16000, dtype=np.float32)
    res_silence = stt.transcribe(silence)
    assert res_silence.text == "" or res_silence.no_speech_prob > 0.4


def test_stt_cancellation_token():
    """Verifies cancellation token aborts transcription gracefully."""
    stt = FasterWhisperSTT(model_size="tiny.en")
    cancel_token = threading.Event()
    cancel_token.set()  # Already cancelled

    dummy_audio = np.sin(np.linspace(0, 100, 16000)).astype(np.float32)
    res = stt.transcribe(dummy_audio, cancellation_token=cancel_token)
    assert res.text == ""


def test_stt_multiple_commands_queue():
    """Verifies multiple audio chunks can be transcribed without crashing."""
    stt = FasterWhisperSTT(model_size="tiny.en")

    audio1 = np.zeros(8000, dtype=np.float32)
    audio2 = np.zeros(8000, dtype=np.float32)

    res1 = stt.transcribe(audio1)
    res2 = stt.transcribe(audio2)

    assert isinstance(res1, TranscriptionResult)
    assert isinstance(res2, TranscriptionResult)
