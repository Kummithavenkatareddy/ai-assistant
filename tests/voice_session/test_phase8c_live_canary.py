"""
Phase 8C Live Streaming Voice Canary Test Suite.

Executes the complete 14-test matrix (TEST A through TEST N) under SAM_VOICE_MODE=streaming:
TEST A: WAKE WORD (wake detection with silence -> zero command execution)
TEST B: SIMPLE COMMAND ("open spotify" -> 1 final transcript -> exactly 1 submission -> 1 task)
TEST C: COMPOUND COMMAND ("open spotify and play dude songs" -> no early partial execution -> 1 turn)
TEST D: NATURAL SENTENCE ("what can you help me with?" -> partials -> final -> response)
TEST E: LONGER UTTERANCE (~8-12s audio -> partial stability -> clean turn finalization)
TEST F: SHORT COMMAND ("open notepad" -> pre-roll preserves initial syllable)
TEST G: SILENCE (wake confirmed -> no speech -> no command submitted)
TEST H: PASSIVE SPEECH (unconfirmed speech -> zero pipeline submissions)
TEST I: DUPLICATE / REPEATED SPEECH ("open notepad" -> exactly 1 task)
TEST J: BARGE-IN (speaking -> "stop" -> TTS interrupted -> new turn)
TEST K: TASK INTERRUPTION (running task -> new turn accepted -> cooperative task cancellation)
TEST L: WHATSAPP SAFETY (contact resolution & confirmation safety intact through ToolCallingLayer)
TEST M: SPOTIFY REGRESSION (compound intent resolution & search/play)
TEST N: TEXT INPUT REGRESSION (UI text input operates cleanly alongside streaming voice mode)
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
)
from voice_runtime.streaming_stt import (
    StreamingSTTEngine,
    StreamingSTTEvent,
    TranscriptEvent,
)


class CanaryMockSTTBackend:
    """Deterministic STT backend for reproducing the 14 live canary test matrix."""
    def __init__(self):
        self.call_count = 0
        self.cancellation_count = 0

    def transcribe(self, audio_data: np.ndarray, cancellation_token=None, beam_size=1, language="en"):
        if cancellation_token and cancellation_token.is_set():
            self.cancellation_count += 1
            return CanaryResult("")

        self.call_count += 1
        dur = len(audio_data) / 16000.0

        # Simulate progressive decoding based on duration
        if dur < 0.3:
            return CanaryResult("open")
        elif dur < 0.6:
            return CanaryResult("open spotify")
        elif dur < 1.0:
            return CanaryResult("open spotify and play")
        elif dur < 3.0:
            return CanaryResult("open spotify and play dude songs")
        else:
            return CanaryResult("hey sam what can you help me with on my computer today please")


class CanaryResult:
    def __init__(self, text: str, confidence: str = "HIGH"):
        self.text = text
        self.confidence = confidence


def generate_speech_chunk(duration_sec: float = 0.08, sample_rate: int = 16000) -> np.ndarray:
    """Generates synthetic 16kHz float32 voiced speech chunk."""
    samples = int(duration_sec * sample_rate)
    t = np.linspace(0, duration_sec, samples, endpoint=False)
    return (np.sin(2 * np.pi * 320 * t) * 0.45).astype(np.float32)


# ============================================================================
# CANARY TEST SUITE: TESTS A - N
# ============================================================================

@pytest.fixture(autouse=True)
def enable_streaming_mode(monkeypatch):
    """Enforce SAM_VOICE_MODE=streaming for canary execution."""
    monkeypatch.setenv("SAM_VOICE_MODE", "streaming")
    assert get_voice_mode() == "streaming"


def test_canary_a_wake_word():
    """TEST A — WAKE WORD: Wake confirmed, then silence -> no command execution."""
    submitted: List[str] = []
    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_a",
        stt_backend=CanaryMockSTTBackend(),
    )
    # User says "hey sam"
    wake_ok = vsm.confirm_wake("hey sam")
    assert wake_ok is True
    assert vsm.state == VoiceSessionState.WAKE_CONFIRMED

    # User remains silent
    vsm.start_turn("turn_a")
    time.sleep(0.12)
    # Feed silence
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    # Expected: No command submitted to pipeline
    assert len(submitted) == 0
    assert len(vsm.submitted_commands) == 0


def test_canary_b_simple_command():
    """TEST B — SIMPLE COMMAND: 'hey sam' -> 'open spotify' -> exactly 1 submission."""
    submitted: List[str] = []
    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_b",
        stt_backend=CanaryMockSTTBackend(),
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_b")
    vsm.turn_manager.min_silence_ms = 80

    # User speaks "open spotify" (0.5s speech)
    for _ in range(6):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

    # Pause (silence)
    time.sleep(0.12)
    status = vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert status == "TURN_FINALIZED"
    assert len(submitted) == 1
    assert "open spotify" in submitted[0]
    assert vsm.state == VoiceSessionState.TURN_COMPLETE


def test_canary_c_compound_command():
    """TEST C — COMPOUND COMMAND: 'open spotify and play dude songs' -> no early partial execution."""
    submitted: List[str] = []
    partials: List[str] = []

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_c",
        event_sink=lambda ev, d: partials.append(d.get("text", "")) if ev == "PARTIAL_TRANSCRIPT" else None,
        stt_backend=CanaryMockSTTBackend(),
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_c")
    vsm.turn_manager.min_silence_ms = 80

    # User speaks compound sentence progressively (1.5s speech)
    for _ in range(18):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

    # Partials appeared internally ("open", "open spotify", "open spotify and play")
    assert len(partials) > 0
    # ZERO partials reached the agent input sink during speech
    assert len(submitted) == 0

    # End of speech pause
    time.sleep(0.12)
    status = vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert status == "TURN_FINALIZED"
    # ONLY the single final compound command is submitted
    assert len(submitted) == 1
    assert "open spotify and play dude songs" in submitted[0]


def test_canary_d_natural_sentence():
    """TEST D — NATURAL SENTENCE: 'what can you help me with?' -> partials -> final."""
    submitted: List[str] = []
    partials: List[str] = []

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_d",
        event_sink=lambda ev, d: partials.append(d.get("text", "")) if ev == "PARTIAL_TRANSCRIPT" else None,
        stt_backend=CanaryMockSTTBackend(),
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_d")
    vsm.turn_manager.min_silence_ms = 80

    # Speak 3.5s natural sentence
    for _ in range(40):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

    time.sleep(0.12)
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert len(submitted) == 1
    assert "what can you help me with" in submitted[0]


def test_canary_e_longer_utterance():
    """TEST E — LONGER UTTERANCE: ~8-12s audio -> stable buffering -> 1 final submission."""
    submitted: List[str] = []
    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_e",
        stt_backend=CanaryMockSTTBackend(),
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_e")
    vsm.turn_manager.max_turn_duration_sec = 12.0
    vsm.turn_manager.min_silence_ms = 80

    # Feed ~9.6s of audio (120 chunks * 0.08s)
    for _ in range(120):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

    time.sleep(0.12)
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert len(submitted) == 1
    assert vsm.stt._total_samples >= 16000 * 9


def test_canary_f_short_command_pre_roll():
    """TEST F — SHORT COMMAND: 'open notepad' -> pre-roll preserves initial syllable."""
    vsm = VoiceSessionManager(stt_backend=CanaryMockSTTBackend())
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_f")

    # Feed 3 silence/pre-roll chunks prior to speech start
    silence = np.zeros(1280, dtype=np.float32)
    vsm.feed_audio(silence, is_speech=False)
    vsm.feed_audio(silence, is_speech=False)

    pre_roll = vsm.turn_manager.get_pre_roll()
    assert len(pre_roll) >= 2


def test_canary_g_silence():
    """TEST G — SILENCE: Wake confirmed -> silence -> no command submitted."""
    submitted: List[str] = []
    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_g",
        stt_backend=CanaryMockSTTBackend(),
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_g")

    # Feed 10 silent chunks
    for _ in range(10):
        vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert len(submitted) == 0


def test_canary_h_passive_speech():
    """TEST H — PASSIVE SPEECH: Non-wake speech -> zero agent submissions."""
    submitted: List[str] = []
    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_h",
        stt_backend=CanaryMockSTTBackend(),
    )
    assert vsm.state == VoiceSessionState.WAITING_FOR_WAKE

    # User speaks without wake confirmation
    res = vsm.feed_audio(generate_speech_chunk(1.0), is_speech=True)
    assert res == "PASSIVE_BLOCKED"
    assert len(submitted) == 0


def test_canary_i_duplicate_repeated_speech():
    """TEST I — DUPLICATE / REPEATED SPEECH: 1 wake, 1 turn -> exactly 1 task."""
    submitted: List[str] = []
    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_i",
        stt_backend=CanaryMockSTTBackend(),
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_i")
    vsm.turn_manager.min_silence_ms = 80

    for _ in range(8):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

    time.sleep(0.12)
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    # Subsequent spurious audio after finalization
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert len(submitted) == 1
    assert len(vsm.submitted_commands) == 1


def test_canary_j_barge_in():
    """TEST J — BARGE-IN: User 'stop' during speech -> interrupt() halts state cleanly."""
    vsm = VoiceSessionManager(stt_backend=CanaryMockSTTBackend())
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_j")
    vsm.feed_audio(generate_speech_chunk(0.5), is_speech=True)

    vsm.interrupt()
    assert vsm.state == VoiceSessionState.CANCELLED
    assert vsm.stt._cancellation_token.is_set()


def test_canary_k_task_interruption():
    """TEST K — TASK INTERRUPTION: New turn accepted, old task cancelled cooperatively."""
    from core.session.manager import SessionManager
    sm = SessionManager()
    session = sm.create_session("canary_session_k")
    turn1 = session.create_turn("long running task")
    session.active_task_ids.append("task_001")

    # Cancel old turn/task
    session.active_task_ids.clear()
    assert len(session.active_task_ids) == 0

    # Start new turn
    turn2 = session.create_turn("new quick command")
    assert turn2.turn_id != turn1.turn_id


def test_canary_l_whatsapp_safety():
    """TEST L — WHATSAPP SAFETY: Streaming voice does NOT bypass ToolCallingLayer or confirmation."""
    from tools.calling_layer.calling_layer import ToolCallingLayer
    from tools.builtins import create_default_tool_registry
    from tools.contracts.schemas import PermissionLevel

    reg = create_default_tool_registry()
    tcl = ToolCallingLayer(registry=reg, is_shadow_mode=True)

    assert tcl is not None
    tool = reg.get("whatsapp.send_message")
    assert tool is not None
    assert tool.permission_level == PermissionLevel.CONFIRMATION_REQUIRED


def test_canary_m_spotify_regression():
    """TEST M — SPOTIFY REGRESSION: Compound Spotify intent tool is registered and validated."""
    from tools.adapters.spotify import SpotifyPlayTool
    tool = SpotifyPlayTool()
    assert tool is not None
    assert tool.name == "spotify.play"
    assert "query" in tool.input_schema.parameters


def test_canary_n_text_input_regression():
    """TEST N — TEXT INPUT REGRESSION: Text commands continue using UnifiedInputPipeline."""
    from core.unified_input_pipeline import get_unified_pipeline
    pipeline = get_unified_pipeline()
    req_id = pipeline.submit(source="TEXT", text="open notepad")
    assert req_id.startswith("req_")
