"""
P0.11 — debug_tts: Progressive Subsystem Isolation Test

Calls the SAME production TTS service used by Sam, but progressively 
enables/disables subsystems to isolate which one kills audio.

Isolation levels:
  Level 1: TTS engine only (no services, no wake, no mic)
  Level 2: TTS via TTSService singleton (same as live Sam, no wake/mic)
  Level 3: TTS + AudioDeviceManager shared instance
  Level 4: TTS + WakeWordService started
  Level 5: Full AssistantManager.start() (complete live Sam)

Run this script INSTEAD of Sam's main.py.
If Level 1-2 are audible but Level 4-5 are silent,
the problem is in the wake/mic interaction.
"""

import os
import sys
import time
import threading

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from logs.logger import logger

TEST_SENTENCE = "Hello. This is Sam."


def level_1_tts_only():
    """Level 1: Fresh KokoroTTS engine. No services, no wake, no mic."""
    print("\n" + "=" * 60)
    print("  LEVEL 1: TTS ENGINE ONLY")
    print("  (No services, no wake engine, no microphone)")
    print("=" * 60)
    
    from speech.tts_engine import KokoroTTS
    
    tts = KokoroTTS(
        model_path="models/kokoro/kokoro-v1.0.onnx",
        voices_path="models/kokoro/voices-v1.0.bin",
        voice="af_heart"
    )
    
    completed = threading.Event()
    t0 = time.time()
    logger.info("[DEBUG_TTS][L1] Speaking via fresh KokoroTTS engine...")
    tts.speak(TEST_SENTENCE, completed)
    completed.wait(timeout=30.0)
    elapsed = (time.time() - t0) * 1000
    
    result = "AUDIBLE" if completed.is_set() and not tts._interrupted.is_set() else "SILENT/INTERRUPTED"
    print(f"  Result: {result}")
    print(f"  Elapsed: {elapsed:.0f}ms")
    print(f"  Interrupted: {tts._interrupted.is_set()}")
    print(f"  Completed: {completed.is_set()}")
    
    tts.stop()
    return result


def level_2_tts_service():
    """Level 2: TTSService singleton (same object live Sam uses). No wake/mic."""
    print("\n" + "=" * 60)
    print("  LEVEL 2: TTS SERVICE SINGLETON")
    print("  (Same singleton as live Sam, no wake/mic)")
    print("=" * 60)
    
    from services.tts_service import get_tts_service
    
    tts_svc = get_tts_service()
    engine = tts_svc.engine
    
    # Clear any stale interrupt state
    engine._interrupted.clear()
    
    completed = threading.Event()
    t0 = time.time()
    logger.info("[DEBUG_TTS][L2] Speaking via TTSService singleton...")
    tts_svc.speak(TEST_SENTENCE, completed)
    completed.wait(timeout=30.0)
    elapsed = (time.time() - t0) * 1000
    
    result = "AUDIBLE" if completed.is_set() and not engine._interrupted.is_set() else "SILENT/INTERRUPTED"
    print(f"  Result: {result}")
    print(f"  Elapsed: {elapsed:.0f}ms")
    print(f"  Interrupted: {engine._interrupted.is_set()}")
    print(f"  Completed: {completed.is_set()}")
    print(f"  Worker alive: {engine._worker_thread.is_alive() if engine._worker_thread else False}")
    
    return result


def level_3_tts_plus_audio_manager():
    """Level 3: TTSService + AudioDeviceManager shared instance initialized."""
    print("\n" + "=" * 60)
    print("  LEVEL 3: TTS SERVICE + AUDIO DEVICE MANAGER")
    print("  (Shared PyAudio instance, no wake/mic)")
    print("=" * 60)
    
    from services.tts_service import get_tts_service
    from speech.audio_utils import AudioDeviceManager
    
    # Force AudioDeviceManager to resolve devices (same as live Sam startup)
    p = AudioDeviceManager.get_pyaudio()
    input_dev = AudioDeviceManager.get_input_device(caller="debug_tts_L3", purpose="diagnostic")
    output_dev = AudioDeviceManager.get_output_device(p, caller="debug_tts_L3", purpose="diagnostic")
    
    print(f"  Input device:  {input_dev.name} (idx={input_dev.device_index}, api={input_dev.hostapi})")
    print(f"  Output device: {output_dev.name} (idx={output_dev.device_index}, api={output_dev.hostapi})")
    
    tts_svc = get_tts_service()
    engine = tts_svc.engine
    engine._interrupted.clear()
    
    completed = threading.Event()
    t0 = time.time()
    logger.info("[DEBUG_TTS][L3] Speaking via TTSService + AudioDeviceManager...")
    tts_svc.speak(TEST_SENTENCE, completed)
    completed.wait(timeout=30.0)
    elapsed = (time.time() - t0) * 1000
    
    result = "AUDIBLE" if completed.is_set() and not engine._interrupted.is_set() else "SILENT/INTERRUPTED"
    print(f"  Result: {result}")
    print(f"  Elapsed: {elapsed:.0f}ms")
    print(f"  Interrupted: {engine._interrupted.is_set()}")
    
    return result


def level_4_tts_plus_wake():
    """Level 4: TTSService + WakeWordService started."""
    print("\n" + "=" * 60)
    print("  LEVEL 4: TTS SERVICE + WAKE WORD SERVICE")
    print("  (Wake engine actively listening)")
    print("=" * 60)
    
    from services.tts_service import get_tts_service
    from services.wake_word_service import WakeWordService
    from speech.audio_utils import AudioDeviceManager
    
    # Start wake word service (same as live Sam does)
    wake = WakeWordService()
    resolved_mic = AudioDeviceManager.get_input_device(caller="debug_tts_L4", purpose="diagnostic")
    wake_started = wake.start(audio_device=resolved_mic)
    print(f"  Wake word service started: {wake_started}")
    
    # Give wake engine time to initialize
    time.sleep(1.0)
    
    tts_svc = get_tts_service()
    engine = tts_svc.engine
    engine._interrupted.clear()
    
    completed = threading.Event()
    t0 = time.time()
    logger.info("[DEBUG_TTS][L4] Speaking via TTSService + WakeWordService...")
    tts_svc.speak(TEST_SENTENCE, completed)
    completed.wait(timeout=30.0)
    elapsed = (time.time() - t0) * 1000
    
    result = "AUDIBLE" if completed.is_set() and not engine._interrupted.is_set() else "SILENT/INTERRUPTED"
    print(f"  Result: {result}")
    print(f"  Elapsed: {elapsed:.0f}ms")
    print(f"  Interrupted: {engine._interrupted.is_set()}")
    
    # Stop wake
    wake.stop()
    
    return result


def run_progressive_isolation():
    """Runs all isolation levels and reports which one first causes silence."""
    results = {}
    
    print("\n" + "#" * 60)
    print("  P0.11 — debug_tts PROGRESSIVE ISOLATION")
    print("  Sentence: \"" + TEST_SENTENCE + "\"")
    print("  Listen carefully to your speakers after each level.")
    print("#" * 60)
    
    # Level 1
    results["L1_TTS_ONLY"] = level_1_tts_only()
    input("\n  Press ENTER after confirming whether Level 1 was audible...")
    time.sleep(1.0)
    
    # Level 2
    results["L2_TTS_SERVICE"] = level_2_tts_service()
    input("\n  Press ENTER after confirming whether Level 2 was audible...")
    time.sleep(1.0)
    
    # Level 3
    results["L3_TTS_AUDIO_MGR"] = level_3_tts_plus_audio_manager()
    input("\n  Press ENTER after confirming whether Level 3 was audible...")
    time.sleep(1.0)
    
    # Level 4
    results["L4_TTS_WAKE"] = level_4_tts_plus_wake()
    input("\n  Press ENTER after confirming whether Level 4 was audible...")
    
    # Report
    print("\n" + "=" * 60)
    print("  PROGRESSIVE ISOLATION RESULTS")
    print("=" * 60)
    for level, result in results.items():
        marker = " <-- FIRST SILENCE" if result != "AUDIBLE" and all(
            results[k] == "AUDIBLE" for k in list(results.keys())[:list(results.keys()).index(level)]
        ) else ""
        print(f"  {level:<25} {result}{marker}")
    print("=" * 60)
    
    # Identify first failure
    for level, result in results.items():
        if result != "AUDIBLE":
            print(f"\n  FIRST FAILURE: {level}")
            print(f"  This subsystem causes silence when enabled.")
            break
    else:
        print("\n  ALL LEVELS AUDIBLE — investigate other runtime interactions.")


if __name__ == "__main__":
    run_progressive_isolation()
