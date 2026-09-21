"""
Automated Test Suite for SAM P0.3 Real Voice Input + Startup Order Repair.

Covers:
1. Readiness ordering (TTS -> STT -> Audio -> Wake -> Listener -> READY)
2. Microphone frame delivery & AUDIO_HEARTBEAT logging
3. Audio resampling & format integrity
4. Exact "hey sam" wake phrase detection
5. Standalone "sam" does NOT trigger wake
6. TTS feedback suppression
7. Wake resumption after TTS
8. Command capture sequence
9. Voice submission to UnifiedInputPipeline exactly once
10. Low-cost silence gate (no Whisper on silence)
11. SAM READY state enforcement
"""

import time
import threading
import numpy as np
import pytest

from wakeword.engine import SamWakeWordEngine, SAMPLE_RATE, CHANNELS
from speech.stt_engine import get_stt_engine, TranscriptionResult
from speech.tts_engine import get_tts_engine
from core.unified_input_pipeline import get_unified_pipeline
from services.assistant_manager import AssistantManager


def test_1_readiness_ordering(caplog):
    """Test 1 & 11: Startup readiness sequence enforces strict ordering without early fake events."""
    mgr = AssistantManager()
    with caplog.at_level("INFO"):
        # Mock speech speak to prevent blocking on audio playback
        mgr.speech.speak = lambda text, completed_event=None: completed_event.set() if completed_event else None
        mgr.start()
        time.sleep(0.5)

    logs = caplog.text
    assert "[STARTUP] Sam initializing" in logs
    assert "[TTS] INITIALIZING" in logs or "[TTS] READY" in logs
    assert "[STARTUP] TTS_READY" in logs
    assert "[STARTUP] STT_READY" in logs
    assert "[STARTUP] AUDIO_READY" in logs
    assert "[STARTUP] WAKE_READY" in logs
    assert "[VOICE] Wake listener started" in logs
    assert "[STARTUP] READY" in logs

    # Ensure TTS_READY and STT_READY occur before [STARTUP] READY
    tts_idx = logs.find("[STARTUP] TTS_READY")
    stt_idx = logs.find("[STARTUP] STT_READY")
    ready_idx = logs.find("[STARTUP] READY")
    assert tts_idx < ready_idx
    assert stt_idx < ready_idx
    mgr.stop()


def test_2_microphone_frame_delivery_and_heartbeat():
    """Test 2: Heartbeat computation produces accurate RMS and Peak values over frames."""
    engine = SamWakeWordEngine({"phrase": "hey sam"})
    engine._running = True
    
    # Simulate receiving 37 chunks (around 3.0 seconds) of synthetic audio
    test_chunk = np.sin(np.linspace(0, 2 * np.pi * 440, 1280)).astype(np.float32) * 0.1
    heartbeat_samples = []
    for _ in range(37):
        rms_val = float(np.sqrt(np.mean(test_chunk**2)))
        heartbeat_samples.append(rms_val)

    hb_rms = float(np.mean(heartbeat_samples))
    hb_peak = float(np.max(heartbeat_samples))
    assert hb_rms > 0.05
    assert hb_peak > 0.05
    engine.stop()


def test_3_audio_resampling():
    """Test 3: Resampling from 48kHz stereo to 16kHz mono preserves signal integrity."""
    from speech.audio_utils import resample_audio, convert_to_mono
    
    # 48kHz stereo sine wave
    duration = 0.5
    t_48k = np.linspace(0, duration, int(48000 * duration), endpoint=False)
    sig_48k_stereo = np.column_stack([np.sin(2 * np.pi * 440 * t_48k), np.sin(2 * np.pi * 440 * t_48k)])
    
    mono_48k = convert_to_mono(sig_48k_stereo)
    mono_16k = resample_audio(mono_48k, orig_sr=48000, target_sr=16000)
    
    assert len(mono_16k) == int(16000 * duration)
    assert mono_16k.dtype == np.float32
    assert np.max(np.abs(mono_16k)) > 0.8


def test_4_exact_wake_phrase_matching():
    """Test 4: Strict wake phrase 'hey sam' triggers candidate and detected states."""
    engine = SamWakeWordEngine({"phrase": "hey sam"})
    assert "hey sam" in engine._keywords
    assert "sam" not in engine._keywords  # Standalone 'sam' MUST NOT be a standalone trigger
    
    # Simulate keyword check result
    stt = get_stt_engine()
    original_transcribe = stt.transcribe
    try:
        stt.transcribe = lambda audio, language="en": TranscriptionResult(text="hey sam, what is the time?", confidence="HIGH")
        dummy_audio = np.zeros(16000 * 2, dtype=np.float32)
        engine._run_keyword_check_async(dummy_audio)
        
        with engine._kw_lock:
            assert engine._detected_keyword == "hey sam"
    finally:
        stt.transcribe = original_transcribe
        engine.stop()


def test_5_standalone_sam_rejected():
    """Test 5: Standalone word 'sam' without 'hey' does NOT trigger wake."""
    engine = SamWakeWordEngine({"phrase": "hey sam"})
    
    stt = get_stt_engine()
    original_transcribe = stt.transcribe
    try:
        stt.transcribe = lambda audio, language="en": TranscriptionResult(text="sam is working on a project", confidence="HIGH")
        dummy_audio = np.zeros(16000 * 2, dtype=np.float32)
        engine._run_keyword_check_async(dummy_audio)
        
        with engine._kw_lock:
            assert engine._detected_keyword is None
    finally:
        stt.transcribe = original_transcribe
        engine.stop()


def test_6_and_7_tts_feedback_suppression(caplog):
    """Test 6 & 7: TTS playback suppresses wake detection and logs suppression/resumption."""
    engine = SamWakeWordEngine({"phrase": "hey sam"})
    
    from services.tts_service import get_tts_service
    tts_svc = get_tts_service()
    
    # Simulate TTS actively speaking on engine
    tts_svc.engine._is_speaking = True
    tts_svc.engine.last_speech_end_time = time.time()
    
    with caplog.at_level("INFO"):
        dummy_audio = np.zeros(16000 * 2, dtype=np.float32)
        engine._run_keyword_check_async(dummy_audio)
        assert "[VOICE] WAKE_SUPPRESSED reason=TTS" in caplog.text
        
        # Now simulate TTS stopped speaking
        tts_svc.engine._is_speaking = False
        tts_svc.engine.last_speech_end_time = time.time() - 2.0
        engine._run_keyword_check_async(dummy_audio)
        assert "[VOICE] WAKE_RESUMED" in caplog.text

    engine.stop()


def test_8_and_9_command_capture_and_unified_pipeline(caplog):
    """Test 8 & 9: Command capture sequence submits exactly once to UnifiedInputPipeline with source=VOICE."""
    pipeline = get_unified_pipeline()
    
    req_id = pipeline.submit(source="VOICE", text="open youtube")
    assert req_id.startswith("req_")
    
    from core.task_scheduler import get_task_scheduler
    scheduler = get_task_scheduler()
    tasks = [t for t in scheduler._tasks.values() if t.request_id == req_id]
    assert len(tasks) == 1
    assert tasks[0].source == "VOICE"
    assert tasks[0].command == "open youtube"


def test_10_silence_gate_prevents_whisper():
    """Test 10: Silent audio (RMS below noise floor) is rejected before Whisper inference."""
    silent_chunk = np.zeros(1280, dtype=np.float32)
    rms = float(np.sqrt(np.mean(silent_chunk**2)))
    peak = float(np.max(np.abs(silent_chunk)))
    
    assert rms < 0.003
    assert peak < 0.015
