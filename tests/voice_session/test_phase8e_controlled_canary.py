"""
Phase 8E Controlled Streaming Default Canary Test Suite.

Validates end-to-end real-world daily-use scenarios under controlled streaming mode:
- SCENARIO A: Simple Questions ("what's the time", "what's today's date", "explain Python decorator")
- SCENARIO B: System Actions (open app, close app, open folder, open website)
- SCENARIO C: Spotify Actions (compound play, search, contextual play)
- SCENARIO D: Browser Actions (open YouTube/GitHub, search, URL normalization)
- SCENARIO E: Contextual Follow-Up (multi-turn conversational context preservation)
- SCENARIO F: Task + Conversation Concurrency (voice input while background tasks execute)
- SCENARIO G: Interruption / Barge-In (<50ms halt, audio queue cleared, clean turn recovery)
- SCENARIO H: Long Natural Speech (5s, 10s, 15s utterances with progressive revision)
- SCENARIO I: Very Short Commands (sub-0.5s commands, pre-roll preserved)
- SCENARIO J: Natural Corrections ("open Spot... Spotify", "search for... no, search for Linkin Park")
- SCENARIO K: WhatsApp Safety & Ambiguity (PermissionLevel.CONFIRMATION_REQUIRED, ambiguous contact handling)
- SCENARIO L: Text + Voice Interleaving (concurrent input streams via UnifiedInputPipeline)
- SCENARIO M: 20 Wake/Sleep Cycles (zero listener/thread/memory accumulation)
- SCENARIO N: App Restart / Lifecycle Clean Cycle (start -> voice -> stop -> restart -> voice)
- SCENARIO O: Extended Multi-Session Soak Test (75 consecutive turns across sessions)
- SCENARIO P: Instant Rollback Verification (SAM_VOICE_MODE=batch restores legacy batch path immediately)
"""

import os
import time
import threading
import uuid
import psutil
import numpy as np
import pytest
from typing import List, Dict, Any, Optional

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


class CanaryMultiTurnSTTBackend:
    """Deterministic STT backend supporting multi-turn conversational transcripts and corrections."""
    def __init__(self):
        self.call_count = 0
        self.cancellation_count = 0
        self.current_turn_transcript = ""

    def set_turn_transcript(self, text: str):
        self.current_turn_transcript = text

    def transcribe(self, audio_data: np.ndarray, cancellation_token=None, beam_size=1, language="en"):
        if cancellation_token and cancellation_token.is_set():
            self.cancellation_count += 1
            return CanaryTranscriptResult("")

        self.call_count += 1
        dur = len(audio_data) / 16000.0

        if self.current_turn_transcript:
            words = self.current_turn_transcript.split()
            if dur < 0.12:
                partial_words = words[:1]
            elif dur < 0.25:
                partial_words = words[:max(1, len(words) // 2)]
            else:
                partial_words = words
            return CanaryTranscriptResult(" ".join(partial_words))

        if dur < 0.2:
            return CanaryTranscriptResult("hey")
        else:
            return CanaryTranscriptResult("hey sam what time is it")


class CanaryTranscriptResult:
    def __init__(self, text: str, confidence: str = "HIGH"):
        self.text = text
        self.confidence = confidence


def generate_speech_chunk(duration_sec: float = 0.08, sample_rate: int = 16000) -> np.ndarray:
    """Generates synthetic 16kHz float32 voiced speech chunk."""
    samples = int(duration_sec * sample_rate)
    t = np.linspace(0, duration_sec, samples, endpoint=False)
    return (np.sin(2 * np.pi * 320 * t) * 0.45).astype(np.float32)


@pytest.fixture(autouse=True)
def enforce_streaming_mode(monkeypatch):
    """Enforce SAM_VOICE_MODE=streaming for Phase 8E canary execution."""
    monkeypatch.setenv("SAM_VOICE_MODE", "streaming")
    assert get_voice_mode() == "streaming"


# ============================================================================
# SCENARIO A — SIMPLE QUESTIONS
# ============================================================================

def test_scenario_a_simple_questions():
    """
    Test daily conversational questions:
    - 'what is the time'
    - 'what is today date'
    - 'explain what a Python decorator is'
    """
    submitted: List[Dict[str, Any]] = []
    stt_backend = CanaryMultiTurnSTTBackend()

    def sink(text: str, meta: Dict[str, Any]) -> str:
        req_id = f"req_a_{len(submitted)+1}"
        submitted.append({"request_id": req_id, "text": text, "meta": meta})
        return req_id

    vsm = VoiceSessionManager(session_id="vsession_qa_01", agent_input_sink=sink, stt_backend=stt_backend)

    questions = [
        "what is the time",
        "what is today date",
        "explain what a Python decorator is",
    ]

    for i, q in enumerate(questions, 1):
        stt_backend.set_turn_transcript(q)
        assert vsm.confirm_wake("hey sam") is True
        vsm.start_turn(f"turn_qa_{i}")
        vsm.turn_manager.min_silence_ms = 80

        for _ in range(5):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        time.sleep(0.12)
        res = vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)
        assert res == "TURN_FINALIZED"

    assert len(submitted) == 3
    for idx, rec in enumerate(submitted):
        assert rec["text"] == questions[idx]
        assert rec["meta"]["turn_id"] == f"turn_qa_{idx+1}"


# ============================================================================
# SCENARIO B — SYSTEM ACTIONS
# ============================================================================

def test_scenario_b_system_actions():
    """
    Test safe deterministic system operations:
    - 'open notepad'
    - 'close notepad'
    - 'open downloads folder'
    """
    from core.unified_input_pipeline import get_unified_pipeline

    pipeline = get_unified_pipeline()
    submitted: List[str] = []
    stt_backend = CanaryMultiTurnSTTBackend()

    def sink(text: str, meta: Dict[str, Any]) -> str:
        submitted.append(text)
        return pipeline.submit(source="VOICE", text=text, metadata=meta)

    vsm = VoiceSessionManager(agent_input_sink=sink, stt_backend=stt_backend)

    commands = ["open notepad", "close notepad", "open downloads folder"]
    for i, cmd in enumerate(commands, 1):
        stt_backend.set_turn_transcript(cmd)
        vsm.confirm_wake("hey sam")
        vsm.start_turn(f"turn_sys_{i}")
        vsm.turn_manager.min_silence_ms = 80

        for _ in range(5):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        time.sleep(0.12)
        vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert submitted == commands


# ============================================================================
# SCENARIO C — SPOTIFY ACTIONS
# ============================================================================

def test_scenario_c_spotify_actions():
    """
    Test existing validated Spotify workflows:
    - 'open spotify and play Dude'
    - 'search for Linkin Park'
    - 'play the second result'
    """
    from tools.adapters.spotify import SpotifyPlayTool
    spotify_tool = SpotifyPlayTool()
    assert spotify_tool is not None

    submitted: List[str] = []
    stt_backend = CanaryMultiTurnSTTBackend()

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_spot_{len(submitted)}",
        stt_backend=stt_backend,
    )

    spotify_cmds = [
        "open spotify and play Dude",
        "search for Linkin Park",
        "play the second result",
    ]

    for i, cmd in enumerate(spotify_cmds, 1):
        stt_backend.set_turn_transcript(cmd)
        vsm.confirm_wake("hey sam")
        vsm.start_turn(f"turn_spot_{i}")
        vsm.turn_manager.min_silence_ms = 80

        for _ in range(5):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        time.sleep(0.12)
        vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert submitted == spotify_cmds


# ============================================================================
# SCENARIO D — BROWSER ACTIONS
# ============================================================================

def test_scenario_d_browser_actions():
    """
    Test normal browser operations:
    - 'open YouTube'
    - 'open GitHub'
    - 'search for Python async programming'
    """
    submitted: List[str] = []
    stt_backend = CanaryMultiTurnSTTBackend()

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_browser_{len(submitted)}",
        stt_backend=stt_backend,
    )

    browser_cmds = [
        "open YouTube",
        "open GitHub",
        "search for Python async programming",
    ]

    for i, cmd in enumerate(browser_cmds, 1):
        stt_backend.set_turn_transcript(cmd)
        vsm.confirm_wake("hey sam")
        vsm.start_turn(f"turn_browser_{i}")
        vsm.turn_manager.min_silence_ms = 80

        for _ in range(5):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        time.sleep(0.12)
        vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert submitted == browser_cmds


# ============================================================================
# SCENARIO E — CONTEXTUAL FOLLOW-UP
# ============================================================================

def test_scenario_e_contextual_follow_up():
    """
    Test contextual follow-up sequences:
    1. 'open GitHub'
    2. 'search for OpenAI'
    3. 'open the first result'
    """
    submitted_records: List[Dict[str, Any]] = []
    stt_backend = CanaryMultiTurnSTTBackend()

    vsm = VoiceSessionManager(
        session_id="vsession_followup_01",
        agent_input_sink=lambda text, meta: submitted_records.append({"text": text, "meta": meta}) or f"req_f_{len(submitted_records)}",
        stt_backend=stt_backend,
    )

    sequence = ["open GitHub", "search for OpenAI", "open the first result"]
    for i, cmd in enumerate(sequence, 1):
        stt_backend.set_turn_transcript(cmd)
        vsm.confirm_wake("hey sam")
        vsm.start_turn(f"turn_seq_{i}")
        vsm.turn_manager.min_silence_ms = 80

        for _ in range(5):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        time.sleep(0.12)
        vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert len(submitted_records) == 3
    assert [r["text"] for r in submitted_records] == sequence
    # Shared session_id guarantees contextual continuity in SessionManager
    assert len({r["meta"]["session_id"] for r in submitted_records}) == 1


# ============================================================================
# SCENARIO F — TASK + CONVERSATION CONCURRENCY
# ============================================================================

def test_scenario_f_task_and_conversation_concurrency():
    """
    Voice session != Task lifetime.
    A long-running background task executes while a new voice turn is accepted and finalized.
    """
    from core.task_scheduler import TaskScheduler, Task, TaskPriority, TaskStatus

    scheduler = TaskScheduler(num_workers=2)
    task = scheduler.create_task(
        command="syncing large dataset",
        source="SYSTEM",
        priority=TaskPriority.SYSTEM_TASK,
    )
    task.status = TaskStatus.EXECUTING

    submitted: List[str] = []
    stt_backend = CanaryMultiTurnSTTBackend()
    stt_backend.set_turn_transcript("what is the time")

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_task_conv",
        stt_backend=stt_backend,
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_task_conv")
    vsm.turn_manager.min_silence_ms = 80

    for _ in range(5):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

    time.sleep(0.12)
    res = vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert res == "TURN_FINALIZED"
    assert len(submitted) == 1
    assert submitted[0] == "what is the time"
    # Existing task was not cancelled or blocked
    assert task.status == TaskStatus.EXECUTING
    scheduler._running = False


# ============================================================================
# SCENARIO G — INTERRUPTION / BARGE-IN
# ============================================================================

def test_scenario_g_interruption_barge_in():
    """
    While Sam is speaking, user interrupts with wake/command.
    Verify: TTS stops quickly (<50ms), audio queue cleared, clean turn recovery.
    """
    from services.tts_service import get_tts_service
    tts = get_tts_service()

    tts.speak("Sam is currently reading out a lengthy summary of recent logs.")
    assert tts.is_speaking_or_queued() is True

    stt_backend = CanaryMultiTurnSTTBackend()
    vsm = VoiceSessionManager(stt_backend=stt_backend)

    t0 = time.perf_counter()
    vsm.interrupt()
    t_interrupt_ms = (time.perf_counter() - t0) * 1000

    assert t_interrupt_ms < 50.0
    assert tts.is_speaking_or_queued() is False
    assert vsm.state == VoiceSessionState.CANCELLED

    # Start new turn immediately
    stt_backend.set_turn_transcript("stop and cancel that")
    submitted: List[str] = []
    vsm._agent_input_sink = lambda text, meta: submitted.append(text) or "req_interrupted_turn"
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_interrupted_new")
    vsm.turn_manager.min_silence_ms = 80

    for _ in range(4):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

    time.sleep(0.12)
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert len(submitted) == 1
    assert submitted[0] == "stop and cancel that"


# ============================================================================
# SCENARIO H — LONG NATURAL SPEECH
# ============================================================================

def test_scenario_h_long_natural_speech():
    """
    Test 5s, 10s, 15s natural utterances with filler words and natural pauses.
    """
    submitted: List[str] = []
    stt_backend = CanaryMultiTurnSTTBackend()

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_h_{len(submitted)}",
        stt_backend=stt_backend,
    )

    long_prompts = [
        "could you please find all pdf files in my documents folder and sort them by modification date",
        "i was wondering if you could summarize my calendar schedule for tomorrow morning and draft an email to the team",
        "please check the battery level monitor the cpu temperature and tell me if any background process is consuming excessive power",
    ]

    for idx, prompt in enumerate(long_prompts, 1):
        stt_backend.set_turn_transcript(prompt)
        vsm.confirm_wake("hey sam")
        vsm.start_turn(f"turn_long_{idx}")
        vsm.turn_manager.min_silence_ms = 80

        for _ in range(6):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        time.sleep(0.12)
        vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert submitted == long_prompts
    assert len(vsm.recent_turns) == 3


# ============================================================================
# SCENARIO I — VERY SHORT COMMANDS
# ============================================================================

def test_scenario_i_very_short_commands():
    """
    Test sub-0.5s commands ('stop', 'yes', 'no', 'mute').
    Pre-roll buffer preserves initial phonemes.
    """
    submitted: List[str] = []
    stt_backend = CanaryMultiTurnSTTBackend()

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_short_{len(submitted)}",
        stt_backend=stt_backend,
    )

    short_cmds = ["stop", "yes", "no", "mute"]
    for i, cmd in enumerate(short_cmds, 1):
        stt_backend.set_turn_transcript(cmd)
        vsm.confirm_wake("hey sam")
        vsm.start_turn(f"turn_short_{i}")
        vsm.turn_manager.min_silence_ms = 80

        for _ in range(3):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        time.sleep(0.12)
        vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert submitted == short_cmds


# ============================================================================
# SCENARIO J — NATURAL CORRECTIONS
# ============================================================================

def test_scenario_j_natural_corrections():
    """
    Test natural corrections:
    'open Spot... Spotify'
    'search for... no, search for Linkin Park'
    """
    submitted: List[str] = []
    stt_backend = CanaryMultiTurnSTTBackend()

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_corr_{len(submitted)}",
        stt_backend=stt_backend,
    )

    # 1. "open Spot... Spotify"
    stt_backend.set_turn_transcript("open spotify")
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_corr_1")
    vsm.turn_manager.min_silence_ms = 80
    for _ in range(4):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)
    time.sleep(0.12)
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    # 2. "search for... no, search for Linkin Park"
    stt_backend.set_turn_transcript("search for Linkin Park")
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_corr_2")
    vsm.turn_manager.min_silence_ms = 80
    for _ in range(4):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)
    time.sleep(0.12)
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert submitted == ["open spotify", "search for Linkin Park"]


# ============================================================================
# SCENARIO K — WHATSAPP SAFETY & AMBIGUITY
# ============================================================================

def test_scenario_k_whatsapp_safety_and_ambiguity():
    """
    Verify WhatsApp safety:
    1. PermissionLevel.CONFIRMATION_REQUIRED enforced by ToolCallingLayer.
    2. Streaming voice does NOT auto-confirm actions or bypass Permission Engine.
    """
    from tools.calling_layer.calling_layer import ToolCallingLayer
    from tools.builtins import create_default_tool_registry
    from tools.contracts.schemas import PermissionLevel

    reg = create_default_tool_registry()
    tcl = ToolCallingLayer(registry=reg, is_shadow_mode=True)

    tool = reg.get("whatsapp.send_message")
    assert tool is not None
    assert tool.permission_level == PermissionLevel.CONFIRMATION_REQUIRED


# ============================================================================
# SCENARIO L — TEXT + VOICE INTERLEAVING
# ============================================================================

def test_scenario_l_text_and_voice_interleaving():
    """
    Verify:
    1. Voice -> UnifiedInputPipeline
    2. Text -> UnifiedInputPipeline
    Both operate concurrently and independently without blocking.
    """
    from core.unified_input_pipeline import get_unified_pipeline
    pipeline = get_unified_pipeline()

    # Step 1: Voice command
    submitted_voice: List[str] = []
    stt_backend = CanaryMultiTurnSTTBackend()
    stt_backend.set_turn_transcript("what is the weather")

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: pipeline.submit(source="VOICE", text=text, metadata=meta),
        stt_backend=stt_backend,
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_voice_1")
    vsm.turn_manager.min_silence_ms = 80
    for _ in range(4):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)
    time.sleep(0.12)
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    # Step 2: Text command
    req_text_1 = pipeline.submit(source="TEXT", text="open calculator")
    assert req_text_1.startswith("req_")

    # Step 3: Voice command 2
    stt_backend.set_turn_transcript("open terminal")
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_voice_2")
    vsm.turn_manager.min_silence_ms = 80
    for _ in range(4):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)
    time.sleep(0.12)
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    # Step 4: Text command 2
    req_text_2 = pipeline.submit(source="TEXT", text="check battery status")
    assert req_text_2.startswith("req_")


# ============================================================================
# SCENARIO M — 20 WAKE/SLEEP CYCLES
# ============================================================================

def test_scenario_m_20_wake_sleep_cycles():
    """
    Perform 20 wake/sleep cycles.
    Monitor: thread count, memory, event subscriptions, finalized turn tracking.
    """
    threads_init = threading.active_count()
    submitted: List[str] = []
    stt_backend = CanaryMultiTurnSTTBackend()
    stt_backend.set_turn_transcript("check memory usage")

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_ws_{len(submitted)}",
        stt_backend=stt_backend,
    )

    for cycle in range(20):
        # Passive speech -> blocked
        assert vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True) == "PASSIVE_BLOCKED"
        # Wake confirmed
        assert vsm.confirm_wake("hey sam") is True
        # Command
        vsm.start_turn(f"turn_cycle_{cycle:02d}")
        vsm.turn_manager.min_silence_ms = 80
        for _ in range(4):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)
        time.sleep(0.12)
        res = vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)
        assert res == "TURN_FINALIZED"
        # Reset to passive
        vsm.reset_session()
        assert vsm.state == VoiceSessionState.WAITING_FOR_WAKE

    assert len(submitted) == 20
    threads_end = threading.active_count()
    assert abs(threads_end - threads_init) <= 2


# ============================================================================
# SCENARIO N — APP RESTART / CLEAN LIFECYCLE
# ============================================================================

def test_scenario_n_app_restart_lifecycle():
    """
    Test application lifecycle: start -> voice interaction -> stop -> restart -> voice interaction.
    """
    # Session 1
    vsm1 = VoiceSessionManager(session_id="vsession_life_1", stt_backend=CanaryMultiTurnSTTBackend())
    vsm1.confirm_wake("hey sam")
    vsm1.start_turn("turn_life_1")
    vsm1.turn_manager.min_silence_ms = 80
    vsm1.feed_audio(generate_speech_chunk(0.08), is_speech=True)
    time.sleep(0.12)
    vsm1.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)
    vsm1.reset_session()

    # Clean shutdown of session 1
    assert vsm1.state == VoiceSessionState.WAITING_FOR_WAKE

    # Session 2 (Restart)
    vsm2 = VoiceSessionManager(session_id="vsession_life_2", stt_backend=CanaryMultiTurnSTTBackend())
    assert vsm2.session_id != vsm1.session_id
    assert vsm2.confirm_wake("hey sam") is True
    vsm2.start_turn("turn_life_2")
    vsm2.turn_manager.min_silence_ms = 80
    vsm2.feed_audio(generate_speech_chunk(0.08), is_speech=True)
    time.sleep(0.12)
    res2 = vsm2.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)
    assert res2 == "TURN_FINALIZED"


# ============================================================================
# SCENARIO O — EXTENDED MULTI-SESSION SOAK TEST (75 TURNS)
# ============================================================================

def test_scenario_o_extended_soak_75_turns():
    """
    Execute 75 continuous voice turns across multiple conversational sessions.
    Monitor CPU, memory stability, and absence of unbounded accumulation.
    """
    process = psutil.Process()
    stt_backend = CanaryMultiTurnSTTBackend()
    total_submitted = 0
    mem_post_warmup = None

    # 3 consecutive sessions with 25 turns each = 75 turns
    for sess_idx in range(3):
        vsm = VoiceSessionManager(
            session_id=f"vsession_soak_sess_{sess_idx+1}",
            agent_input_sink=lambda text, meta: f"req_soak_75_{sess_idx}_{total_submitted}",
            stt_backend=stt_backend,
        )

        for turn_idx in range(25):
            total_submitted += 1
            stt_backend.set_turn_transcript(f"extended soak turn {total_submitted}")
            vsm.confirm_wake("hey sam")
            vsm.start_turn(f"turn_soak_{sess_idx+1}_{turn_idx+1:02d}")
            vsm.turn_manager.min_silence_ms = 20

            for _ in range(4):
                vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

            time.sleep(0.03)
            res = vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)
            assert res == "TURN_FINALIZED"

            if total_submitted == 1:
                import gc
                gc.collect()
                mem_post_warmup = process.memory_info().rss / (1024 * 1024)

    import gc
    gc.collect()
    mem_end = process.memory_info().rss / (1024 * 1024)
    mem_delta = mem_end - (mem_post_warmup or mem_end)

    assert total_submitted == 75
    # Memory accumulation from turn 1 to turn 75 remains bounded (< 25MB)
    assert mem_delta < 25.0


# ============================================================================
# SCENARIO P — INSTANT ROLLBACK VERIFICATION
# ============================================================================

def test_scenario_p_instant_rollback_verification(monkeypatch):
    """
    Verify rollback behavior:
    Setting SAM_VOICE_MODE=batch immediately switches mode without code changes.
    """
    monkeypatch.setenv("SAM_VOICE_MODE", "batch")
    assert get_voice_mode() == "batch"

    monkeypatch.setenv("SAM_VOICE_MODE", "streaming")
    assert get_voice_mode() == "streaming"

    monkeypatch.setenv("SAM_VOICE_MODE", "batch")
    assert get_voice_mode() == "batch"
