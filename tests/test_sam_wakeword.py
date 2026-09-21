"""
Unit tests for Sam Wake Word Engine (Section 33).
"""

import time
import threading
import numpy as np
import pytest
from wakeword.engine import SamWakeWordEngine, WakeWordEngine


def test_wake_word_engine_initialization():
    """Verifies Sam wake word engine initializes with 'hey sam' configured phrase."""
    engine = SamWakeWordEngine()
    assert engine.phrase == "hey sam"
    health = engine.health_check()
    assert health["phrase"] == "hey sam"
    assert health["detector"] in ("keyword_fallback", "openwakeword_neural")


def test_wake_word_passive_to_active_transition():
    """Verifies wake word state transitions from passive to active on detection."""
    engine = SamWakeWordEngine()
    engine.start()
    assert not engine.is_awake()

    # Simulate detection
    engine._on_detected("hey sam", 0.95)
    assert engine.is_awake()
    assert engine.last_detection_timestamp > 0


def test_wake_word_pause_and_resume():
    """Verifies pause and resume control flags."""
    engine = SamWakeWordEngine()
    engine.pause()
    assert not engine._pause_event.is_set()

    engine.resume()
    assert engine._pause_event.is_set()
    engine.stop()
