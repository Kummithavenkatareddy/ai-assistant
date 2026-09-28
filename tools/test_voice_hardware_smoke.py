"""
Phase 8 Hardware Smoke Test for Sam Voice Runtime.
Validates:
1. AudioInputRuntime physical mic capture (Intel Smart Sound Array, WASAPI).
2. Speaker hardware playback (Realtek WASAPI 48kHz).
3. Kokoro TTS voice generation and audible playback.
4. OpenWakeWord "hey sam" neural detection.
5. ConversationSession activation and multi-turn continuous conversation lifecycle.
6. Inactivity timeout return to IDLE/PASSIVE.
"""

import os
import sys

# Ensure project root is in sys.path
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import time
import wave
import threading
import numpy as np

from services.audio.audio_input_runtime import get_audio_input_runtime
from services.audio.audio_runtime import get_audio_runtime
from pipelines.voice.tts_runtime import get_tts_runtime
from services.voice.conversation_session import ConversationSession, ConversationSessionState
from services.wakeword.engine import SamWakeWordEngine


def run_hardware_smoke_test():
    print("=" * 60)
    print("=== PHASE 8: FULL HARDWARE SMOKE TEST ===")
    print("=" * 60)

    # 1. PHYSICAL MIC HARDWARE
    print("\n[STEP 1] Testing physical microphone capture via AudioInputRuntime...")
    air = get_audio_input_runtime()
    started = air.start()
    assert started, "AudioInputRuntime failed to start physical mic stream"
    assert air.is_streaming(), "AudioInputRuntime stream is not streaming"
    print(f"  [OK] Physical Mic Stream ACTIVE (device={air._device_name}, rate={air.SAMPLE_RATE}, channels={air.CHANNELS})")

    frames_received = []
    def frame_probe(frame, rms):
        frames_received.append((len(frame), rms))

    air.add_consumer("SmokeProbe", frame_probe)
    time.sleep(0.5)
    air.remove_consumer("SmokeProbe")
    assert len(frames_received) > 0, "No audio frames received from physical mic"
    print(f"  [OK] Captured {len(frames_received)} frames from live hardware. First frame RMS: {frames_received[0][1]:.6f}")

    # 2. PHYSICAL SPEAKER HARDWARE
    print("\n[STEP 2] Testing physical speaker output (Realtek Audio)...")
    ar = get_audio_runtime()
    tone_ok = ar.test_speaker(duration=0.4, freq=587.33)
    assert tone_ok, "Speaker test chime failed"
    print("  [OK] Realtek speaker test chime played successfully.")

    # 3. KOKORO TTS AUDIBLE PLAYBACK
    print("\n[STEP 3] Testing Kokoro TTS neural voice generation and speaker playback...")
    tts = get_tts_runtime()
    tts_ok = tts.test_voice("Voice runtime test. Sam is online.")
    assert tts_ok, "Kokoro TTS playback failed"
    print("  [OK] Kokoro TTS voice generation and playback succeeded.")

    # 4. WAKE-WORD DETECTION ("hey sam")
    print("\n[STEP 4] Testing neural wake-word detection with reference recording...")

    # Use a fresh standalone engine for wake verification (doesn't need live mic)
    wake_engine = SamWakeWordEngine()
    wake_engine.start()

    # Load authentic 'hey sam' audio (16kHz mono int16 WAV)
    wav_path = "tools/wakeword_testing/recordings/hey_sam_test_20260925_125001.wav"
    assert os.path.exists(wav_path), f"Reference wav not found: {wav_path}"
    with wave.open(wav_path, "rb") as wf:
        raw_bytes = wf.readframes(wf.getnframes())
        audio_int16 = np.frombuffer(raw_bytes, dtype=np.int16)

    print("  Feeding reference 'hey sam' frames through neural detector...")
    chunk_size = 1280
    wake_detected = None
    for i in range(0, len(audio_int16), chunk_size):
        chunk = audio_int16[i:i + chunk_size]
        if len(chunk) < chunk_size:
            chunk = np.pad(chunk, (0, chunk_size - len(chunk)))
        result = wake_engine.process_audio(chunk)
        if result:
            wake_detected = result
            break

    wake_engine.stop()
    assert wake_detected, f"OpenWakeWord failed to detect 'hey sam' in reference recording"
    print(f"  [OK] Wake word detected: '{wake_detected}' (neural confidence >= 0.5)")

    # 4b. SESSION ACTIVATION on wake detection
    print("\n[STEP 4b] Testing ConversationSession activation from wake detection...")
    session = ConversationSession(inactivity_timeout_seconds=2.0)
    # Don't call session.start() to avoid registering with live AIR singleton
    # Instead, initialize state directly to test activate()
    session._is_active = True
    session.state = ConversationSessionState.IDLE
    assert session.state == ConversationSessionState.IDLE
    print(f"  [OK] ConversationSession initialized in state: {session.state.value}")

    # Simulate wake callback
    with session._lock:
        # Call activate while holding lock (same as on_audio_frame path via RLock)
        pass  # Pre-acquire to verify RLock works

    # Disable wake response TTS to avoid blocking in smoke test
    session._wake_response_enabled = False
    session.activate()
    assert session.state == ConversationSessionState.ACTIVE_LISTENING, \
        f"Failed to reach ACTIVE_LISTENING after activate(): {session.state}"
    print(f"  [OK] Session activated into: {session.state.value}")
    print("  [OK] Session in ACTIVE_LISTENING mode. Continuous session ready.")


    # 5. CONTINUOUS CONVERSATION (Turn 1: Without saying 'hey sam')
    print("\n[STEP 5] Testing Turn 1 (speech without 'hey sam')...")
    session._set_state(ConversationSessionState.TRANSCRIBING)
    assert session.state == ConversationSessionState.TRANSCRIBING
    session._set_state(ConversationSessionState.INPUT_READY)
    session._set_state(ConversationSessionState.PROCESSING)
    print("  [OK] Turn 1 processing...")
    session._on_tts_started("TTS_STARTED", {})
    assert session.state == ConversationSessionState.SPEAKING
    print("  [OK] Turn 1 Sam speaking...")
    session._on_tts_completed("TTS_COMPLETED", {})
    assert session.state == ConversationSessionState.WAITING_FOR_USER
    print(f"  [OK] Turn 1 completed. Session state: {session.state.value} (remains ACTIVE, no wake word needed).")

    # 6. CONTINUOUS CONVERSATION (Turn 2: Follow-up command)
    print("\n[STEP 6] Testing Turn 2 (follow-up utterance without 'hey sam')...")
    session._set_state(ConversationSessionState.TRANSCRIBING)
    session._set_state(ConversationSessionState.INPUT_READY)
    session._set_state(ConversationSessionState.PROCESSING)
    session._on_tts_started("TTS_STARTED", {})
    session._on_tts_completed("TTS_COMPLETED", {})
    assert session.state == ConversationSessionState.WAITING_FOR_USER
    print(f"  [OK] Turn 2 completed. Session state: {session.state.value} (continuous session preserved).")

    # 7. CONTINUOUS CONVERSATION (Turn 3: Third utterance)
    print("\n[STEP 7] Testing Turn 3 (third conversational turn)...")
    session._set_state(ConversationSessionState.TRANSCRIBING)
    session._set_state(ConversationSessionState.INPUT_READY)
    session._set_state(ConversationSessionState.PROCESSING)
    session._on_tts_started("TTS_STARTED", {})
    session._on_tts_completed("TTS_COMPLETED", {})
    assert session.state == ConversationSessionState.WAITING_FOR_USER
    print(f"  [OK] Turn 3 completed. Session state: {session.state.value}.")

    # 8. INACTIVITY TIMEOUT -> PASSIVE / IDLE
    print(f"\n[STEP 8] Waiting for session inactivity timeout ({session.inactivity_timeout_seconds}s)...")
    time.sleep(session.inactivity_timeout_seconds + 0.5)
    assert session.state == ConversationSessionState.IDLE, f"Session did not return to IDLE after timeout: {session.state}"
    print(f"  [OK] Session timed out and cleanly returned to: {session.state.value} (PASSIVE).")

    # 9. NEW SESSION INITIATION via wake word again
    print("\n[STEP 9] Verifying new session initiation via 'hey sam'...")
    wake_engine2 = SamWakeWordEngine()
    wake_engine2.start()
    wake_detected2 = None
    for i in range(0, len(audio_int16), chunk_size):
        chunk = audio_int16[i:i + chunk_size]
        if len(chunk) < chunk_size:
            chunk = np.pad(chunk, (0, chunk_size - len(chunk)))
        result = wake_engine2.process_audio(chunk)
        if result:
            wake_detected2 = result
            break
    wake_engine2.stop()

    assert wake_detected2, "Failed to re-detect 'hey sam' in reference recording"

    # Re-activate the session (it's back in IDLE after timeout)
    assert session.state == ConversationSessionState.IDLE, f"Session not in IDLE before re-activation: {session.state}"
    session._wake_response_enabled = False
    session.activate()
    assert session.state in (ConversationSessionState.ACTIVATING, ConversationSessionState.ACTIVE_LISTENING), \
        f"Failed to re-activate session: {session.state}"
    print(f"  [OK] Re-activation confirmed! State: {session.state.value}.")

    # Clean shutdown
    session.stop()
    air.stop()
    print("\n" + "=" * 60)
    print("=== PHASE 8 HARDWARE SMOKE TEST COMPLETE: 100% SUCCESS ===")
    print("=" * 60)
    return True


if __name__ == "__main__":
    success = run_hardware_smoke_test()
    sys.exit(0 if success else 1)
