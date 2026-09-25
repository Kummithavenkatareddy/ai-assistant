"""
Unit tests for Phase 8A Isolated Streaming STT & Conversational Voice Session Prototype.

Tests cover:
TEST 1: Streaming chunks arrive incrementally.
TEST 2: Partial transcript events are generated/handled.
TEST 3: Partial transcript does NOT enter agent input.
TEST 4: Final transcript enters agent input exactly once.
TEST 5: Duplicate FINAL_TRANSCRIPT is ignored.
TEST 6: reset() clears the current turn.
TEST 7: A new turn after reset works correctly.
TEST 8: Cancellation prevents finalization from reaching the agent.
TEST 9: Wake gate blocks input before wake confirmation.
TEST 10: Wake confirmation enables the active session.
TEST 11: Passive speech after session timeout does not enter the agent.
TEST 12: The prototype does not directly call tools, scheduler, Coordinator, ActionExecutor, or LLM.
TEST 13: User starts a second turn after the first final transcript.
TEST 14: Interruption state can be represented without modifying production TTS/audio output.
"""

import time
import threading
import numpy as np
import pytest
from typing import Dict, Any, List

from voice_runtime.prototypes.streaming_stt import (
    VoiceSessionState,
    StreamingSTTEvent,
    TranscriptEvent,
    StreamingSTTEngine,
    TurnManager,
    ContinuousVoiceSession,
)


class MockSTTBackend:
    """Deterministic Mock STT engine providing simulated progressive transcripts."""
    def __init__(self):
        self.call_count = 0
        self.transcription_log: List[int] = []

    def transcribe(self, audio_data: np.ndarray, cancellation_token=None, language="en"):
        if cancellation_token and cancellation_token.is_set():
            return MockResult("")

        self.call_count += 1
        samples = len(audio_data)
        self.transcription_log.append(samples)

        # Produce progressive transcripts based on audio duration
        duration_sec = samples / 16000.0
        if duration_sec < 0.3:
            return MockResult("open")
        elif duration_sec < 0.6:
            return MockResult("open spotify")
        elif duration_sec < 1.0:
            return MockResult("open spotify and play")
        else:
            return MockResult("open spotify and play jazz music")


class MockResult:
    def __init__(self, text: str, confidence: str = "HIGH"):
        self.text = text
        self.confidence = confidence


def generate_audio_chunk(duration_sec: float = 0.08, sample_rate: int = 16000) -> np.ndarray:
    """Generates synthetic 16kHz float32 audio chunk."""
    samples = int(duration_sec * sample_rate)
    t = np.linspace(0, duration_sec, samples, endpoint=False)
    # Sine wave representing voiced speech
    return (np.sin(2 * np.pi * 300 * t) * 0.5).astype(np.float32)


# ============================================================================
# TESTS
# ============================================================================

def test_1_streaming_chunks_arrive_incrementally():
    """TEST 1: Streaming chunks arrive incrementally and accumulate in buffer."""
    engine = StreamingSTTEngine(stt_engine=MockSTTBackend(), partial_interval_samples=1600)
    engine.start(turn_id="turn_001")

    chunk_1 = generate_audio_chunk(0.08)  # 1280 samples
    chunk_2 = generate_audio_chunk(0.08)  # 1280 samples

    engine.feed_audio(chunk_1)
    assert engine._total_samples == 1280
    assert len(engine._buffer) == 1

    engine.feed_audio(chunk_2)
    assert engine._total_samples == 2560
    assert len(engine._buffer) == 2


def test_2_partial_transcript_events_generated():
    """TEST 2: Partial transcript events are generated and dispatched to callback."""
    partials_received: List[str] = []
    backend = MockSTTBackend()

    engine = StreamingSTTEngine(
        stt_engine=backend,
        partial_interval_samples=1280,
        on_partial=lambda ev: partials_received.append(ev.text),
    )
    engine.start(turn_id="turn_002")

    # Feed chunks to accumulate >= 0.3s (4800 samples)
    for _ in range(4):
        engine.feed_audio(generate_audio_chunk(0.08), is_speech=True)

    assert len(partials_received) > 0
    assert "open" in partials_received[0]


def test_3_partial_transcript_does_not_enter_agent_input():
    """TEST 3: Partial transcripts do NOT enter agent input sink."""
    agent_submissions: List[str] = []
    backend = MockSTTBackend()

    session = ContinuousVoiceSession(
        agent_input_sink=lambda text, meta: agent_submissions.append(text) or "req_123",
        stt_backend=backend,
    )
    session.confirm_wake("hey sam")

    # Feed several chunks creating partials
    for _ in range(5):
        session.feed_audio(generate_audio_chunk(0.08), is_speech=True)

    # Partial events are recorded internally
    assert len(session.partial_events_received) > 0

    # CRITICAL: Agent input sink MUST NOT have received any partial text
    assert len(agent_submissions) == 0


def test_4_final_transcript_enters_agent_input_exactly_once():
    """TEST 4: Final transcript enters agent input exactly once upon turn completion."""
    agent_submissions: List[str] = []
    backend = MockSTTBackend()

    session = ContinuousVoiceSession(
        agent_input_sink=lambda text, meta: agent_submissions.append(text) or "req_final_1",
        stt_backend=backend,
    )
    session.confirm_wake("hey sam")
    session.turn_manager.min_silence_ms = 100  # fast test silence

    # 1. User speaks for 1.2 seconds
    for _ in range(15):
        session.feed_audio(generate_audio_chunk(0.08), is_speech=True)

    # 2. User stops speaking (silence chunk)
    time.sleep(0.12)  # exceed min_silence_ms
    res = session.feed_audio(generate_audio_chunk(0.08), is_speech=False)

    assert res == "TURN_FINALIZED"
    assert len(agent_submissions) == 1
    assert "open spotify and play jazz music" in agent_submissions[0]
    assert session.state == VoiceSessionState.PROCESSING


def test_5_duplicate_final_transcript_is_ignored():
    """TEST 5: Duplicate FINAL_TRANSCRIPT calls are ignored."""
    finals_received: List[str] = []
    backend = MockSTTBackend()

    engine = StreamingSTTEngine(
        stt_engine=backend,
        on_final=lambda ev: finals_received.append(ev.text),
    )
    engine.start(turn_id="turn_005")
    engine.feed_audio(generate_audio_chunk(0.5), is_speech=True)

    # First flush
    ev1 = engine.flush()
    assert ev1 is not None
    assert len(finals_received) == 1

    # Second flush (duplicate)
    ev2 = engine.flush()
    assert ev2 is None
    assert len(finals_received) == 1  # Still exactly 1


def test_6_reset_clears_current_turn():
    """TEST 6: reset() clears buffer and state cleanly."""
    engine = StreamingSTTEngine(stt_engine=MockSTTBackend())
    engine.start(turn_id="turn_006")
    engine.feed_audio(generate_audio_chunk(0.5), is_speech=True)

    assert engine._total_samples > 0
    assert len(engine._buffer) > 0

    engine.reset()
    assert engine._total_samples == 0
    assert len(engine._buffer) == 0
    assert engine._is_active is False


def test_7_new_turn_after_reset_works_correctly():
    """TEST 7: A new turn after reset operates cleanly."""
    backend = MockSTTBackend()
    finals_received: List[str] = []

    engine = StreamingSTTEngine(
        stt_engine=backend,
        on_final=lambda ev: finals_received.append(ev.text),
    )

    # Turn 1
    engine.start("turn_A")
    engine.feed_audio(generate_audio_chunk(0.2), is_speech=True)
    engine.flush()
    assert len(finals_received) == 1

    # Reset
    engine.reset()

    # Turn 2
    engine.start("turn_B")
    engine.feed_audio(generate_audio_chunk(1.2), is_speech=True)
    ev = engine.flush()

    assert ev is not None
    assert len(finals_received) == 2
    assert "open spotify and play jazz music" in finals_received[1]


def test_8_cancellation_prevents_finalization_reaching_agent():
    """TEST 8: Cancellation prevents finalization from reaching the agent."""
    agent_submissions: List[str] = []
    backend = MockSTTBackend()

    session = ContinuousVoiceSession(
        agent_input_sink=lambda text, meta: agent_submissions.append(text) or "req_cancelled",
        stt_backend=backend,
    )
    session.confirm_wake("hey sam")

    # Feed speech
    for _ in range(5):
        session.feed_audio(generate_audio_chunk(0.08), is_speech=True)

    # Cancel session mid-turn
    session.stt.cancel()

    # Attempt flush
    res = session.stt.flush()
    assert res is None
    assert len(agent_submissions) == 0


def test_9_wake_gate_blocks_input_before_wake():
    """TEST 9: Wake gate blocks audio input before wake confirmation."""
    agent_submissions: List[str] = []
    backend = MockSTTBackend()

    session = ContinuousVoiceSession(
        agent_input_sink=lambda text, meta: agent_submissions.append(text) or "req_blocked",
        stt_backend=backend,
    )
    # Session is in WAITING_FOR_WAKE
    assert session.state == VoiceSessionState.WAITING_FOR_WAKE

    # User speaks without wake word
    status = session.feed_audio(generate_audio_chunk(0.5), is_speech=True)

    assert status == "PASSIVE_BLOCKED"
    assert len(agent_submissions) == 0
    assert len(session.submitted_agent_commands) == 0


def test_10_wake_confirmation_enables_active_session():
    """TEST 10: Wake confirmation unlocks the active session."""
    session = ContinuousVoiceSession()
    assert session.state == VoiceSessionState.WAITING_FOR_WAKE

    # Invalid wake word
    assert session.confirm_wake("computer") is False
    assert session.state == VoiceSessionState.WAITING_FOR_WAKE

    # Valid wake word
    assert session.confirm_wake("hey sam") is True
    assert session.state == VoiceSessionState.LISTENING


def test_11_passive_speech_after_timeout_does_not_enter_agent():
    """TEST 11: Passive speech after session timeout does not enter the agent."""
    agent_submissions: List[str] = []
    backend = MockSTTBackend()

    session = ContinuousVoiceSession(
        session_timeout_sec=0.1,  # short timeout for test
        agent_input_sink=lambda text, meta: agent_submissions.append(text) or "req_timeout",
        stt_backend=backend,
    )
    session.confirm_wake("hey sam")
    assert session.state == VoiceSessionState.LISTENING

    # Wait for session timeout
    time.sleep(0.15)

    # Feed speech after timeout
    status = session.feed_audio(generate_audio_chunk(0.5), is_speech=True)

    assert status == "PASSIVE_BLOCKED"
    assert session.state == VoiceSessionState.WAITING_FOR_WAKE
    assert len(agent_submissions) == 0


def test_12_prototype_does_not_call_execution_layers():
    """TEST 12: Prototype does not directly call tools, scheduler, Coordinator, or LLMs."""
    # Verify by inspecting class dependencies
    from voice_runtime.prototypes import streaming_stt
    module_dict = vars(streaming_stt)

    # Ensure forbidden execution components are NOT imported or called
    forbidden = [
        "ToolCallingLayer", "DeterministicScheduler", "FastRouter",
        "Coordinator", "ExecutiveAgent", "TaskScheduler", "ActionExecutor"
    ]
    for symbol in forbidden:
        assert symbol not in module_dict, f"Violation: {symbol} found in voice prototype."


def test_13_user_starts_second_turn_after_first():
    """TEST 13: User can start a second conversational turn in the same active session."""
    agent_submissions: List[str] = []
    backend = MockSTTBackend()

    session = ContinuousVoiceSession(
        session_timeout_sec=10.0,
        agent_input_sink=lambda text, meta: agent_submissions.append(text) or f"req_{len(agent_submissions)}",
        stt_backend=backend,
    )
    session.confirm_wake("hey sam")
    session.turn_manager.min_silence_ms = 50

    # Turn 1
    session.feed_audio(generate_audio_chunk(1.2), is_speech=True)
    time.sleep(0.06)
    session.feed_audio(generate_audio_chunk(0.08), is_speech=False)  # triggers turn 1 finalization
    assert len(agent_submissions) == 1

    # Start Turn 2
    session.start_listening_turn()
    assert session.state == VoiceSessionState.LISTENING

    session.feed_audio(generate_audio_chunk(1.2), is_speech=True)
    time.sleep(0.06)
    session.feed_audio(generate_audio_chunk(0.08), is_speech=False)  # triggers turn 2 finalization

    assert len(agent_submissions) == 2
    assert session.turn_count == 2
    assert len(session.recent_turns) == 2


def test_14_interruption_state_representation():
    """TEST 14: Interruption state is represented cleanly without affecting production TTS."""
    session = ContinuousVoiceSession()
    session.confirm_wake("hey sam")
    session.feed_audio(generate_audio_chunk(0.5), is_speech=True)

    session.interrupt()
    assert session.state == VoiceSessionState.INTERRUPTED
    assert session.stt._cancellation_token.is_set()
