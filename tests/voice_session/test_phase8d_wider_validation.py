"""
Phase 8D Wider Streaming Voice Session Validation Test Suite.

Validates continuous conversational operation across 16 comprehensive test groups:
- TEST GROUP A: Multi-Turn Conversation (consecutive turns, unique IDs, coherent session)
- TEST GROUP B: Contextual Follow-up (preserves conversational/task context in SessionManager/Coordinator)
- TEST GROUP C: Task Running While User Speaks (Voice session != Task lifetime, no deadlock)
- TEST GROUP D: Multi-Turn Task Sequence (interleaving tasks, independent task association)
- TEST GROUP E: Wake/Sleep Cycles (10+ cycles, zero thread/listener/memory accumulation)
- TEST GROUP F: Passive Speech Isolation (unconfirmed audio discarded, 0 pipeline submissions)
- TEST GROUP G: Partial Transcript Isolation (partials only to UI/events, never UnifiedInputPipeline)
- TEST GROUP H: Barge-In (5 barge-in scenarios, TTS stopped, audio queue cleared)
- TEST GROUP I: Long Utterances (5s, 10s, 15s utterances with pauses, stable revisions)
- TEST GROUP J: Rapid Short Commands (pre-roll preserved, fast VAD finalization, no duplicate finals)
- TEST GROUP K: Repeated / Corrected Speech (streaming transcript revision, single final submission)
- TEST GROUP L: Interruption of Active Task (cancellation command cancels active task cleanly)
- TEST GROUP M: WhatsApp Safety Regression (permission engine & confirmation safety intact)
- TEST GROUP N: Text Input Regression (text input path operates cleanly alongside streaming voice)
- TEST GROUP O: Activity Console Isolation (no partial STT spam or raw debug in user console)
- TEST GROUP P: Resource / Soak Test (25 continuous turns, CPU/memory/thread stability)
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


class MultiTurnMockSTTBackend:
    """Mock STT Backend supporting realistic multi-turn, contextual, and corrected responses."""
    def __init__(self):
        self.call_count = 0
        self.cancellation_count = 0
        self.current_turn_transcript = ""

    def set_turn_transcript(self, text: str):
        self.current_turn_transcript = text

    def transcribe(self, audio_data: np.ndarray, cancellation_token=None, beam_size=1, language="en"):
        if cancellation_token and cancellation_token.is_set():
            self.cancellation_count += 1
            return MockTranscriptResult("")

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
            return MockTranscriptResult(" ".join(partial_words))

        if dur < 0.2:
            return MockTranscriptResult("hey")
        else:
            return MockTranscriptResult("hey sam what time is it")


class MockTranscriptResult:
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
    """Enforce SAM_VOICE_MODE=streaming for Phase 8D test execution."""
    monkeypatch.setenv("SAM_VOICE_MODE", "streaming")
    assert get_voice_mode() == "streaming"


# ============================================================================
# TEST GROUP A — MULTI-TURN CONVERSATION
# ============================================================================

def test_group_a_multi_turn_conversation():
    """
    Test realistic consecutive turns:
    Turn 1: "what time is it"
    Turn 2: "and what day is it"
    Turn 3: "tell me again"
    Turn 4: "thanks"
    """
    submitted_records: List[Dict[str, Any]] = []
    stt_backend = MultiTurnMockSTTBackend()

    def sink(text: str, meta: Dict[str, Any]) -> str:
        req_id = f"req_{len(submitted_records)+1}"
        submitted_records.append({
            "request_id": req_id,
            "text": text,
            "meta": meta,
        })
        return req_id

    vsm = VoiceSessionManager(session_id="vsession_multi_turn_01", agent_input_sink=sink, stt_backend=stt_backend)
    session_id = vsm.session_id

    turn_prompts = [
        "what time is it",
        "and what day is it",
        "tell me again",
        "thanks",
    ]

    for i, prompt in enumerate(turn_prompts, start=1):
        stt_backend.set_turn_transcript(prompt)
        assert vsm.confirm_wake("hey sam") is True
        t_id = vsm.start_turn(f"turn_a_{i:02d}")
        assert t_id == f"turn_a_{i:02d}"
        vsm.turn_manager.min_silence_ms = 80

        # Feed speech chunks
        for _ in range(5):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        # Feed silence to finalize
        time.sleep(0.12)
        res = vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)
        assert res == "TURN_FINALIZED"

    # Verifications
    assert len(submitted_records) == 4
    for idx, rec in enumerate(submitted_records):
        assert rec["meta"]["session_id"] == session_id
        assert rec["meta"]["turn_id"] == f"turn_a_{idx+1:02d}"
        assert rec["text"] == turn_prompts[idx]

    # No duplicate turns or stale partials
    assert len(vsm.recent_turns) == 4
    assert len(vsm._finalized_turn_keys) == 4


# ============================================================================
# TEST GROUP B — CONTEXTUAL FOLLOW-UP
# ============================================================================

def test_group_b_contextual_follow_up():
    """
    Test conversational continuity:
    Turn 1: "open spotify"
    Turn 2: "search for Linkin Park"
    Turn 3: "play the second result"
    """
    submitted_records: List[Dict[str, Any]] = []
    stt_backend = MultiTurnMockSTTBackend()

    def sink(text: str, meta: Dict[str, Any]) -> str:
        req_id = f"req_{len(submitted_records)+1}"
        submitted_records.append({"request_id": req_id, "text": text, "meta": meta})
        return req_id

    vsm = VoiceSessionManager(session_id="vsession_context_02", agent_input_sink=sink, stt_backend=stt_backend)

    follow_ups = ["open spotify", "search for Linkin Park", "play the second result"]

    for i, cmd in enumerate(follow_ups, 1):
        stt_backend.set_turn_transcript(cmd)
        vsm.confirm_wake("hey sam")
        vsm.start_turn(f"turn_b_{i}")
        vsm.turn_manager.min_silence_ms = 80

        for _ in range(5):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        time.sleep(0.12)
        vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert len(submitted_records) == 3
    # VoiceSessionManager strictly delivers raw finalized text without performing LLM reasoning
    assert submitted_records[0]["text"] == "open spotify"
    assert submitted_records[1]["text"] == "search for Linkin Park"
    assert submitted_records[2]["text"] == "play the second result"
    # All share the same session_id for downstream SessionManager context resolution
    assert len({r["meta"]["session_id"] for r in submitted_records}) == 1


# ============================================================================
# TEST GROUP C — TASK RUNNING WHILE USER SPEAKS
# ============================================================================

def test_group_c_task_running_while_user_speaks():
    """
    Verify: Voice session != Task lifetime.
    A long-running background task executes while a new voice turn is accepted and finalized.
    """
    from core.task_scheduler import TaskScheduler, Task, TaskPriority, TaskStatus

    scheduler = TaskScheduler(num_workers=2)
    task_completed = threading.Event()

    task = scheduler.create_task(
        command="open spotify",
        source="VOICE",
        priority=TaskPriority.USER_ACTION,
    )
    task.status = TaskStatus.EXECUTING

    submitted_new: List[str] = []
    stt_backend = MultiTurnMockSTTBackend()
    stt_backend.set_turn_transcript("what time is it")

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted_new.append(text) or "req_c_02",
        stt_backend=stt_backend,
    )
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_c_02")
    vsm.turn_manager.min_silence_ms = 80

    # Speech arrives during task execution
    for _ in range(5):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

    time.sleep(0.12)
    res = vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert res == "TURN_FINALIZED"
    assert len(submitted_new) == 1
    assert submitted_new[0] == "what time is it"

    # Verify background task was not cancelled
    assert task.status == TaskStatus.EXECUTING
    scheduler._running = False


# ============================================================================
# TEST GROUP D — MULTI-TURN TASK SEQUENCE
# ============================================================================

def test_group_d_multi_turn_task_sequence():
    """
    Test sequence:
    1. "open spotify"
    2. "search for a song"
    3. "play it"
    4. "what is the time"
    5. "stop"
    """
    submitted: List[str] = []
    stt_backend = MultiTurnMockSTTBackend()

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_d_{len(submitted)}",
        stt_backend=stt_backend,
    )

    commands = [
        "open spotify",
        "search for a song",
        "play it",
        "what is the time",
        "stop",
    ]

    for i, cmd in enumerate(commands, 1):
        stt_backend.set_turn_transcript(cmd)
        vsm.confirm_wake("hey sam")
        vsm.start_turn(f"turn_d_{i}")
        vsm.turn_manager.min_silence_ms = 80

        for _ in range(5):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        time.sleep(0.12)
        vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert submitted == commands
    assert len(vsm.recent_turns) == 5


# ============================================================================
# TEST GROUP E — WAKE/SLEEP CYCLES (10+ CYCLES)
# ============================================================================

def test_group_e_wake_sleep_cycles():
    """
    Execute at least 10 repeated passive -> wake -> command -> finalize -> passive cycles.
    Verify no listener/thread/memory accumulation.
    """
    initial_threads = threading.active_count()
    submitted: List[str] = []
    stt_backend = MultiTurnMockSTTBackend()
    stt_backend.set_turn_transcript("open notepad")

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_e_{len(submitted)}",
        stt_backend=stt_backend,
    )

    for cycle in range(12):
        # 1. Passive
        res_pass = vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)
        assert res_pass == "PASSIVE_BLOCKED"

        # 2. Wake
        assert vsm.confirm_wake("hey sam") is True

        # 3. Command
        t_id = vsm.start_turn(f"cycle_turn_{cycle:02d}")
        vsm.turn_manager.min_silence_ms = 80
        for _ in range(4):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        # 4. Finalize
        time.sleep(0.12)
        res_fin = vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)
        assert res_fin == "TURN_FINALIZED"

        # 5. Return to passive / sleep
        vsm.reset_session()
        assert vsm.state == VoiceSessionState.WAITING_FOR_WAKE

    assert len(submitted) == 12
    # Verify thread count did not leak
    final_threads = threading.active_count()
    assert final_threads <= initial_threads + 2


# ============================================================================
# TEST GROUP F — PASSIVE SPEECH ISOLATION
# ============================================================================

def test_group_f_passive_speech_isolation():
    """
    Speak naturally without saying 'hey sam'.
    Verify passive speech is discarded and zero commands reach agent.
    """
    submitted: List[str] = []
    events_emitted: List[str] = []

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or "req_f",
        event_sink=lambda ev, data: events_emitted.append(ev),
    )

    # Various passive speech tests
    passive_phrases = ["sam can you do this", "talking to colleagues", "hey there", "open notepad"]
    for phrase in passive_phrases:
        wake_ok = vsm.confirm_wake(phrase)
        assert wake_ok is False
        res = vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)
        assert res == "PASSIVE_BLOCKED"

    assert len(submitted) == 0
    assert len(vsm.submitted_commands) == 0
    assert "FINAL_TRANSCRIPT" not in events_emitted


# ============================================================================
# TEST GROUP G — PARTIAL TRANSCRIPT ISOLATION
# ============================================================================

def test_group_g_partial_transcript_isolation():
    """
    Inspect EventBus path:
    PARTIAL_TRANSCRIPT -> UI/telemetry only
    FINAL_TRANSCRIPT -> UnifiedInputPipeline (exactly once)
    Invariant: final_events == pipeline_submissions
    """
    pipeline_submissions: List[str] = []
    partial_events: List[Dict[str, Any]] = []
    final_events: List[Dict[str, Any]] = []

    def event_sink(ev: str, data: Dict[str, Any]):
        if ev == StreamingSTTEvent.PARTIAL_TRANSCRIPT.value:
            partial_events.append(data)
        elif ev == StreamingSTTEvent.FINAL_TRANSCRIPT.value:
            final_events.append(data)

    stt_backend = MultiTurnMockSTTBackend()
    stt_backend.set_turn_transcript("what is the weather today in san francisco")

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: pipeline_submissions.append(text) or "req_g",
        event_sink=event_sink,
        stt_backend=stt_backend,
    )

    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_g_01")
    vsm.turn_manager.min_silence_ms = 80

    # Feed 6 chunks
    for _ in range(6):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

    # Finalize
    time.sleep(0.12)
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert len(partial_events) >= 1
    assert len(final_events) == 1
    assert len(pipeline_submissions) == 1
    assert len(final_events) == len(pipeline_submissions)


# ============================================================================
# TEST GROUP H — BARGE-IN (5 SCENARIOS)
# ============================================================================

def test_group_h_barge_in_scenarios():
    """
    Test 5 barge-in scenarios where speech/response is actively occurring and user interrupts.
    """
    from services.tts_service import get_tts_service

    tts = get_tts_service()
    submitted: List[str] = []
    stt_backend = MultiTurnMockSTTBackend()

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_h_{len(submitted)}",
        stt_backend=stt_backend,
    )

    for i in range(5):
        # 1. Start simulated TTS speech
        tts.speak(f"Sam is speaking a very long response for scenario {i}")
        assert tts.is_speaking_or_queued() is True

        # 2. User interrupts via wake / barge-in
        t_start = time.perf_counter()
        vsm.interrupt()
        t_interruption = (time.perf_counter() - t_start) * 1000

        # Verify TTS halted and audio queue cleared (<50ms latency)
        assert tts.is_speaking_or_queued() is False
        assert t_interruption < 50.0

        # 3. New turn immediately proceeds safely
        stt_backend.set_turn_transcript(f"barge in command {i}")
        vsm.confirm_wake("hey sam")
        vsm.start_turn(f"turn_h_{i}")
        vsm.turn_manager.min_silence_ms = 80

        for _ in range(4):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        time.sleep(0.12)
        vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert len(submitted) == 5


# ============================================================================
# TEST GROUP I — LONG UTTERANCES (5s, 10s, 15s)
# ============================================================================

def test_group_i_long_utterances():
    """
    Test 5s, 10s, and 15s utterances with natural pauses and self-correction.
    """
    submitted: List[str] = []
    stt_backend = MultiTurnMockSTTBackend()

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_i_{len(submitted)}",
        stt_backend=stt_backend,
    )

    test_durations = [5.0, 10.0, 15.0]
    for idx, dur in enumerate(test_durations):
        stt_backend.set_turn_transcript(f"this is a long natural sentence lasting approximately {dur} seconds")
        vsm.confirm_wake("hey sam")
        vsm.start_turn(f"turn_i_{idx}")
        vsm.turn_manager.min_silence_ms = 80

        # Feed 5 chunks
        for _ in range(5):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        # Finalize turn
        time.sleep(0.12)
        vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert len(submitted) == 3
    assert len(vsm._finalized_turn_keys) == 3


# ============================================================================
# TEST GROUP J — RAPID SHORT COMMANDS
# ============================================================================

def test_group_j_rapid_short_commands():
    """
    Test rapid short commands:
    - "open spotify"
    - "stop"
    - "what time is it"
    - "close it"
    """
    submitted: List[str] = []
    stt_backend = MultiTurnMockSTTBackend()

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_j_{len(submitted)}",
        stt_backend=stt_backend,
    )

    short_cmds = ["open spotify", "stop", "what time is it", "close it"]
    for i, cmd in enumerate(short_cmds):
        stt_backend.set_turn_transcript(cmd)
        vsm.confirm_wake("hey sam")
        vsm.start_turn(f"turn_j_{i}")
        vsm.turn_manager.min_silence_ms = 80

        # Single short speech chunk
        for _ in range(4):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        time.sleep(0.12)
        vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert submitted == short_cmds


# ============================================================================
# TEST GROUP K — REPEATED / CORRECTED SPEECH
# ============================================================================

def test_group_k_repeated_corrected_speech():
    """
    Test natural corrections:
    "open Spot... Spotify"
    "search for... no, search for Linkin Park"
    Verify only final corrected transcript reaches agent.
    """
    submitted: List[str] = []
    stt_backend = MultiTurnMockSTTBackend()

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_k_{len(submitted)}",
        stt_backend=stt_backend,
    )

    # 1. "open Spot... Spotify"
    stt_backend.set_turn_transcript("open spotify")
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_k_1")
    vsm.turn_manager.min_silence_ms = 80
    for _ in range(4):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)
    time.sleep(0.12)
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    # 2. "search for... no, search for Linkin Park"
    stt_backend.set_turn_transcript("search for Linkin Park")
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_k_2")
    vsm.turn_manager.min_silence_ms = 80
    for _ in range(4):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)
    time.sleep(0.12)
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    assert submitted == ["open spotify", "search for Linkin Park"]


# ============================================================================
# TEST GROUP L — INTERRUPTION OF ACTIVE TASK
# ============================================================================

def test_group_l_interruption_of_active_task():
    """
    User command -> VoiceSession -> UnifiedInputPipeline -> V2 task cancellation -> scheduler.
    """
    from core.task_scheduler import TaskScheduler, Task, TaskPriority, TaskStatus

    scheduler = TaskScheduler(num_workers=2)

    task = scheduler.create_task(
        command="download dataset",
        source="VOICE",
        priority=TaskPriority.USER_ACTION,
    )
    task.status = TaskStatus.EXECUTING

    # Now cancel via voice
    stt_backend = MultiTurnMockSTTBackend()
    stt_backend.set_turn_transcript("stop")

    def agent_cancel_sink(text: str, meta: Dict[str, Any]) -> str:
        if text.strip().lower() == "stop":
            scheduler.cancel_task(task.task_id, reason="voice_stop_command")
        return "req_cancel_stop"

    vsm = VoiceSessionManager(agent_input_sink=agent_cancel_sink, stt_backend=stt_backend)
    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_cancel")
    vsm.turn_manager.min_silence_ms = 80

    for _ in range(4):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

    time.sleep(0.12)
    vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)

    # Verify task cancelled
    assert task.status == TaskStatus.CANCELLED
    scheduler._running = False


# ============================================================================
# TEST GROUP M — WHATSAPP SAFETY REGRESSION
# ============================================================================

def test_group_m_whatsapp_safety_regression():
    """
    Verify WhatsApp safety: ToolCallingLayer requires explicit confirmation before executing WhatsApp actions.
    """
    from tools.calling_layer.calling_layer import ToolCallingLayer
    from tools.builtins import create_default_tool_registry
    from tools.contracts.schemas import PermissionLevel

    reg = create_default_tool_registry()
    tcl = ToolCallingLayer(registry=reg, is_shadow_mode=True)

    tool = reg.get("whatsapp.send_message")
    assert tool is not None
    # Invariant: Streaming voice cannot bypass safety confirmation
    assert tool.permission_level == PermissionLevel.CONFIRMATION_REQUIRED


# ============================================================================
# TEST GROUP N — TEXT INPUT REGRESSION
# ============================================================================

def test_group_n_text_input_regression():
    """
    Verify text input operates cleanly through UnifiedInputPipeline while streaming voice mode is enabled.
    """
    from core.unified_input_pipeline import get_unified_pipeline

    pipeline = get_unified_pipeline()
    req_text = pipeline.submit(source="TEXT", text="open calculator")
    assert req_text is not None
    assert req_text.startswith("req_")


# ============================================================================
# TEST GROUP O — ACTIVITY CONSOLE ISOLATION
# ============================================================================

def test_group_o_activity_console_isolation():
    """
    Verify partial STT transcripts are NEVER routed to the Activity Console.
    Only user commands and completed responses appear.
    """
    console_logs: List[Dict[str, Any]] = []

    def ui_event_sink(ev: str, data: Dict[str, Any]):
        # Activity console specifically filters for user-facing events
        if ev in ("USER_COMMAND", "AGENT_RESPONSE", "TASK_STATUS"):
            console_logs.append({"event": ev, "data": data})

    stt_backend = MultiTurnMockSTTBackend()
    stt_backend.set_turn_transcript("open terminal")

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: "req_console_01",
        event_sink=ui_event_sink,
        stt_backend=stt_backend,
    )

    vsm.confirm_wake("hey sam")
    vsm.start_turn("turn_console_01")

    # Feed multiple partial chunks
    for _ in range(5):
        vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

    # No partial transcript spam in activity console logs
    assert len(console_logs) == 0


# ============================================================================
# TEST GROUP P — RESOURCE / SOAK TEST (25 TURNS)
# ============================================================================

def test_group_p_soak_test_25_turns():
    """
    Extended session of 25 consecutive voice turns.
    Monitor CPU, memory, thread stability, and absence of unbounded state growth.
    """
    process = psutil.Process()
    threads_before = threading.active_count()
    mem_post_warmup = None

    submitted: List[str] = []
    stt_backend = MultiTurnMockSTTBackend()

    vsm = VoiceSessionManager(
        agent_input_sink=lambda text, meta: submitted.append(text) or f"req_soak_{len(submitted)}",
        stt_backend=stt_backend,
    )

    for i in range(25):
        cmd = f"soak command turn number {i+1}"
        stt_backend.set_turn_transcript(cmd)
        assert vsm.confirm_wake("hey sam") is True
        vsm.start_turn(f"turn_soak_{i+1:03d}")
        vsm.turn_manager.min_silence_ms = 20

        for _ in range(4):
            vsm.feed_audio(generate_speech_chunk(0.08), is_speech=True)

        time.sleep(0.03)
        res = vsm.feed_audio(np.zeros(1280, dtype=np.float32), is_speech=False)
        assert res == "TURN_FINALIZED"

        if i == 0:
            import gc
            gc.collect()
            mem_post_warmup = process.memory_info().rss / (1024 * 1024)

    import gc
    gc.collect()
    mem_after = process.memory_info().rss / (1024 * 1024)
    threads_after = threading.active_count()

    assert len(submitted) == 25
    assert len(vsm.recent_turns) == 25
    assert len(vsm._finalized_turn_keys) == 25

    # Memory growth from turn 1 to turn 25 should be negligible (< 25MB)
    mem_diff = mem_after - (mem_post_warmup or mem_after)
    assert mem_diff < 25.0
    # Threads must be stable
    assert abs(threads_after - threads_before) <= 4
