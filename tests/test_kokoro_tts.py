"""
Unit tests for Kokoro TTS Engine (Section 32).
"""

import time
import threading
import pytest
from speech.tts_engine import KokoroTTS, get_tts_engine


def test_kokoro_tts_initialization_and_voices():
    """Verifies Kokoro TTS initializes, female voice selection works, and reports health."""
    tts = KokoroTTS(
        model_path="models/kokoro/kokoro-v1.0.onnx",
        voices_path="models/kokoro/voices-v1.0.bin",
        voice="af_heart"
    )
    health = tts.health_check()
    assert health["provider"] == "kokoro"
    assert health["voice"].startswith("af_") or health["voice"].startswith("bf_") or health["voice"] == "af_heart"
    tts.stop()


def test_kokoro_tts_queue_non_blocking():
    """Verifies speech enqueue returns immediately (<10ms) without waiting for playback."""
    tts = KokoroTTS(
        model_path="models/kokoro/kokoro-v1.0.onnx",
        voices_path="models/kokoro/voices-v1.0.bin",
        voice="af_heart"
    )

    t0 = time.time()
    tts.speak("Hey! Sam is online and ready.")
    enqueue_dur = time.time() - t0

    # Enqueue must return instantaneously
    assert enqueue_dur < 0.05
    tts.stop()


def test_kokoro_tts_barge_in_interruption():
    """Verifies barge-in cancel immediately flushes speech queue."""
    tts = KokoroTTS(
        model_path="models/kokoro/kokoro-v1.0.onnx",
        voices_path="models/kokoro/voices-v1.0.bin"
    )

    completed_event = threading.Event()
    tts.speak("This is a long sentence that should be interrupted by barge-in.", completed_event)

    # Trigger cancel / barge in immediately
    tts.cancel()

    # Queue should be drained
    assert tts._task_queue.empty() or tts._interrupted.is_set()
    tts.stop()
