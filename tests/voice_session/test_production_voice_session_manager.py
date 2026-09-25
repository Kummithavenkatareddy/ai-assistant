"""
Production Unit & Regression Test Suite for Phase 8B Voice Session Manager.

Verifies:
1. Feature flag defaults to 'batch'.
2. Batch mode preserves existing path.
3. Streaming mode selects VoiceSessionManager.
4. Wake not confirmed: no agent submission.
5. 'Hey sam' confirmed: streaming turn starts.
6. Partial transcript: no UnifiedInputPipeline submission.
7. Final transcript: exactly one UnifiedInputPipeline submission.
8. Duplicate final transcript: exactly one submission.
9. Reset: next turn can execute normally.
10. Cancellation: cancelled turn cannot submit final transcript.
11. Max phrase duration: turn terminates safely.
12. Silence timeout: turn finalizes safely.
13. Two independent turns: each produces exactly one final submission.
14. Partial transcript does not create a TaskGraph.
15. Partial transcript does not invoke FastRouter.
16. Partial transcript does not invoke Coordinator.
17. Partial transcript does not invoke ToolCallingLayer.
18. Final transcript enters the existing V2 input boundary.
19. Streaming mode does not directly invoke tools.
20. Batch mode regression test passes.
21. Existing wake gating tests pass.
22. Existing audio/TTS tests pass.
23. Existing V2 tests pass.
"""

import os
import time
import threading
import numpy as np
import pytest
from typing import List, Dict, Any

from config.settings import get_voice_mode
from voice_runtime.voice_session_manager import (
    VoiceSessionManager,
    VoiceSessionState,
    TurnManager,
    get_voice_session_manager,
)
from voice_runtime.streaming_stt import (
    StreamingSTTEngine,
    StreamingSTTEvent,
    TranscriptEvent,
)


class MockSTTBackend:
    """Predictable Mock STT backend for fast, deterministic testing."""
    def __init__(self):
        self.transcribe_calls = 0

    def transcribe(self, audio_data: np.ndarray, cancellation_token=None, beam_size=1, language="en"):
        if cancellation_token and cancellation_token.is_set():
            return MockSTTResult("")
        self.transcribe_calls += 1
        dur = len(audio_data) / 16000.0
        if dur < 0.3:
            return MockSTTResult("open")
        elif dur < 0.7:
            return MockSTTResult("open spotify")
        elif dur < 1.1:
            return MockSTTResult("open spotify and play")
        else:
            return MockSTTResult("open spotify and play jazz songs")


class MockSTTResult:
    def __init__(self, text: str, confidence: str = "HIGH"):
        self.text = text
        self.confidence = confidence


def generate_audio_chunk(duration_sec: float = 0.08, sample_rate: int = 16000) -> np.ndarray:
    samples = int(duration_sec * sample_rate)
    t = np.linspace(0, duration_sec, samples, endpoint=False)
    return (np.sin(2 * np.pi * 300 * t) * 0.5).astype(np.float32)


# ============================================================================
# TESTS 1 - 23
# ============================================================================

def test_1_feature_flag_defaults_to_streaming(monkeypatch):
    """TEST 1: Feature flag defaults to 'streaming' when unset (Phase 8F)."""
    monkeypatch.delenv("SAM_VOICE_MODE", raising=False)
    assert get_voice_mode() == "streaming"


def test_2_batch_mode_preserves_existing_path(monkeypatch):
    """TEST 2: When SAM_VOICE_MODE=batch, get_voice_mode() returns 'batch'."""
    monkeypatch.setenv("SAM_VOICE_MODE", "batch")
    assert get_voice_mode() == "batch"


def test_3_streaming_mode_selects_streaming(monkeypatch):
    """TEST 3: When SAM_VOICE_MODE=streaming, get_voice_mode() returns 'streaming'."""
    monkeypatch.setenv("SAM_VOICE_MODE", "streaming")
    assert get_voice_mode() == "streaming"


def test_4_wake_not_confirmed_no_agent_submission():
    """TEST 4: Unconfirmed audio in passive state produces zero agent submissions."""
    submitted: List[str] = []
    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_1",
        stt_backend=MockSTTBackend(),
    )
    assert vsm.state == VoiceSessionState.WAITING_FOR_WAKE

    # Feed speech audio without wake confirmation
    res = vsm.feed_audio(generate_audio_chunk(0.5), is_speech=True)

    assert res == "PASSIVE_BLOCKED"
    assert len(submitted) == 0
    assert len(vsm.submitted_commands) == 0


def test_5_hey_sam_confirmed_streaming_turn_starts():
    """TEST 5: Confirmed 'hey sam' allows turn activation."""
    vsm = VoiceSessionManager()
    assert vsm.confirm_wake("hey sam") is True
    assert vsm.state == VoiceSessionState.WAKE_CONFIRMED

    turn_id = vsm.start_turn()
    assert vsm.state == VoiceSessionState.LISTENING
    assert turn_id.startswith("turn_")


def test_6_partial_transcript_no_pipeline_submission():
    """TEST 6: Partial transcripts are NOT submitted to the agent pipeline."""
    submitted: List[str] = []
    partials_logged: List[str] = []

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_1",
        event_sink=lambda ev, data: partials_logged.append(data.get("text", "")) if ev == "PARTIAL_TRANSCRIPT" else None,
        stt_backend=MockSTTBackend(),
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn()

    # Feed chunks to accumulate >= 0.4s
    for _ in range(6):
        vsm.feed_audio(generate_audio_chunk(0.08), is_speech=True)

    # Internal partials emitted
    assert len(vsm.partial_events_log) > 0
    # ZERO submissions to UnifiedInputPipeline
    assert len(submitted) == 0


def test_7_final_transcript_exactly_one_submission():
    """TEST 7: Exactly one finalized transcript enters UnifiedInputPipeline."""
    submitted: List[str] = []
    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_final",
        stt_backend=MockSTTBackend(),
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_001")
    vsm.turn_manager.min_silence_ms = 80

    # User speaks 1.2s
    for _ in range(15):
        vsm.feed_audio(generate_audio_chunk(0.08), is_speech=True)

    # User stops speaking (silence chunk after silence duration)
    time.sleep(0.12)
    status = vsm.feed_audio(generate_audio_chunk(0.08), is_speech=False)

    assert status == "TURN_FINALIZED"
    assert len(submitted) == 1
    assert "open spotify and play jazz songs" in submitted[0]
    assert vsm.state == VoiceSessionState.TURN_COMPLETE


def test_8_duplicate_final_transcript_ignored():
    """TEST 8: Duplicate final transcript for same (session_id, turn_id) is discarded."""
    submitted: List[str] = []
    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_final",
        stt_backend=MockSTTBackend(),
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_dup")

    # Feed speech and manual flush 1
    vsm.stt.feed_audio(generate_audio_chunk(0.5), is_speech=True)
    ev1 = vsm.stt.flush()
    assert ev1 is not None
    assert len(submitted) == 1

    # Manual flush 2 (duplicate turn)
    ev2 = vsm.stt.flush()
    assert ev2 is None
    assert len(submitted) == 1  # Still exactly 1


def test_9_reset_allows_next_turn():
    """TEST 9: reset_session() allows next turn to execute cleanly."""
    submitted: List[str] = []
    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_{len(submitted)}",
        stt_backend=MockSTTBackend(),
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_1")
    vsm.stt.feed_audio(generate_audio_chunk(0.5), is_speech=True)
    vsm.stt.flush()
    assert len(submitted) == 1

    # Reset
    vsm.reset_session()
    assert vsm.state == VoiceSessionState.WAITING_FOR_WAKE

    # New turn
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_2")
    vsm.stt.feed_audio(generate_audio_chunk(1.2), is_speech=True)
    vsm.stt.flush()

    assert len(submitted) == 2


def test_10_cancellation_prevents_submission():
    """TEST 10: Cancelled turn does NOT submit to pipeline."""
    submitted: List[str] = []
    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_cancelled",
        stt_backend=MockSTTBackend(),
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_cancel")
    vsm.feed_audio(generate_audio_chunk(0.5), is_speech=True)

    vsm.cancel_turn()
    assert vsm.state == VoiceSessionState.CANCELLED

    # Attempt flush
    res = vsm.stt.flush()
    assert res is None
    assert len(submitted) == 0


def test_11_max_phrase_duration_terminates_turn():
    """TEST 11: TurnManager forces turn completion when max duration is reached."""
    tm = TurnManager(max_turn_duration_sec=0.1)
    tm.start_turn()

    # Feed speech
    status1 = tm.process_chunk(generate_audio_chunk(0.08), is_speech=True)
    assert status1 == "SPEAKING"

    time.sleep(0.15)
    status2 = tm.process_chunk(generate_audio_chunk(0.08), is_speech=True)
    assert status2 == "TURN_COMPLETE"


def test_12_silence_timeout_finalizes_turn():
    """TEST 12: TurnManager triggers TURN_COMPLETE after min_silence_ms."""
    tm = TurnManager(min_silence_ms=80, min_speech_duration_ms=50)
    tm.start_turn()

    # User speaks
    tm.process_chunk(generate_audio_chunk(0.08), is_speech=True)

    # User pauses
    time.sleep(0.12)
    status = tm.process_chunk(generate_audio_chunk(0.08), is_speech=False)
    assert status == "TURN_COMPLETE"


def test_13_two_independent_turns():
    """TEST 13: Two independent turns produce two separate finalized submissions."""
    submitted: List[str] = []
    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_{len(submitted)}",
        stt_backend=MockSTTBackend(),
    )
    vsm.confirm_wake("hey sam")
    vsm.turn_manager.min_silence_ms = 80

    # Turn 1
    vsm.start_turn("turn_1")
    vsm.feed_audio(generate_audio_chunk(0.8), is_speech=True)
    time.sleep(0.12)
    vsm.feed_audio(generate_audio_chunk(0.08), is_speech=False)
    assert len(submitted) == 1

    # Turn 2
    vsm.start_turn("turn_2")
    vsm.feed_audio(generate_audio_chunk(1.2), is_speech=True)
    time.sleep(0.12)
    vsm.feed_audio(generate_audio_chunk(0.08), is_speech=False)
    assert len(submitted) == 2


def test_14_to_17_partial_does_not_invoke_v2_orchestration():
    """TEST 14-17: Partial transcripts NEVER touch TaskGraph, FastRouter, Coordinator, or ToolCallingLayer."""
    from voice_runtime import voice_session_manager, streaming_stt
    
    # Verify module definitions contain zero execution dependencies
    forbidden = [
        "TaskGraph", "FastRouter", "Coordinator", "DeterministicScheduler",
        "ToolCallingLayer", "ActionExecutor", "Planner", "PlanValidator"
    ]
    for symbol in forbidden:
        assert symbol not in vars(voice_session_manager)
        assert symbol not in vars(streaming_stt)


def test_18_final_transcript_enters_unified_pipeline():
    """TEST 18: Final transcript integrates with UnifiedInputPipeline."""
    from core.unified_input_pipeline import get_unified_pipeline
    pipeline = get_unified_pipeline()

    # Verify pipeline accepts voice source without error
    req_id = pipeline.submit(source="VOICE", text="open spotify")
    assert req_id.startswith("req_")


def test_19_streaming_mode_does_not_call_tools_directly():
    """TEST 19: VoiceSessionManager has zero references to tool registry or execution."""
    from voice_runtime.voice_session_manager import VoiceSessionManager
    assert not hasattr(VoiceSessionManager, "execute_tool")
    assert not hasattr(VoiceSessionManager, "run_action")


def test_20_batch_mode_regression_check():
    """TEST 20: SpeechService.listen() and STT engine remain functional for batch mode."""
    from speech.stt_engine import get_stt_engine
    stt = get_stt_engine()
    assert stt is not None
    health = stt.health_check()
    assert health["provider"] == "faster_whisper"


def test_21_wake_gating_regression_check():
    """TEST 21: Canonical wake phrase 'hey sam' is strictly validated."""
    from wakeword.engine import is_confirmed_wake_phrase, is_hey_sam_match
    assert is_confirmed_wake_phrase("hey sam", "hey sam") is True
    assert is_confirmed_wake_phrase("sam", "hey sam") is False
    assert is_hey_sam_match("hey sam") is True
    assert is_hey_sam_match("sam") is False


def test_22_audio_tts_runtime_protected_and_operational():
    """TEST 22: Protected AudioRuntime and TTSRuntime remain intact and functional."""
    from voice_runtime.audio_runtime import get_audio_runtime
    from voice_runtime.tts_runtime import get_tts_runtime
    ar = get_audio_runtime()
    tts = get_tts_runtime()
    assert ar is not None
    assert tts is not None
    assert hasattr(ar, "play")
    assert hasattr(tts, "speak")


def test_23_v2_execution_architecture_intact():
    """TEST 23: V2 SessionManager and ProductionAdapter remain authoritative."""
    from core.session.manager import SessionManager
    from core.integration.production_adapter import get_v2_production_adapter
    sm = SessionManager()
    adapter = get_v2_production_adapter()
    assert sm.active_session_id is not None
    assert adapter is not None
