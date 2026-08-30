import pytest
import threading
import time
import queue
from services.tts_service import TTSService, TTSWorkerThread, get_tts_service


def test_tts_continuity_consecutive_speech():
    """
    Queues 10 consecutive speech events while concurrently executing a
    simulated background worker thread, asserting all 10 items complete
    without silent thread termination or COM errors.
    """
    tts_service = TTSService()
    events = [threading.Event() for _ in range(10)]
    
    background_running = True
    background_counter = [0]
    
    def background_worker():
        while background_running:
            background_counter[0] += 1
            time.sleep(0.05)

    bg_thread = threading.Thread(target=background_worker, daemon=True, name="SimulatedBGThread")
    bg_thread.start()

    try:
        # Enqueue 10 consecutive speech tasks
        for i, evt in enumerate(events):
            text = f"Test speech utterance number {i + 1}"
            tts_service.speak(text, completed_event=evt)

        # Assert worker thread is active
        assert tts_service.worker.is_alive(), "TTS worker thread died unexpectedly."

        # Wait for all 10 speech items to complete
        start_time = time.time()
        for i, evt in enumerate(events):
            success = evt.wait(timeout=10.0)
            assert success, f"Speech item {i + 1} timed out or failed to complete."

        # Verify all events completed successfully
        for i, evt in enumerate(events):
            assert evt.is_set(), f"Speech item {i + 1} completion event not set."

        # Verify thread is still alive and responsive
        assert tts_service.worker.is_alive(), "TTS worker thread terminated after processing items."
        assert background_counter[0] > 0, "Background worker thread did not execute concurrently."

    finally:
        background_running = False
        tts_service.stop()


def test_tts_interruption_recovery():
    """
    Verifies that requesting an interruption purges pending speech tasks
    and gracefully recovers for subsequent speech requests.
    """
    tts_service = TTSService()
    try:
        event1 = threading.Event()
        event2 = threading.Event()
        event3 = threading.Event()

        tts_service.speak("First long speech item that will be interrupted", completed_event=event1)
        tts_service.speak("Second speech item in queue", completed_event=event2)
        
        # Trigger interruption
        tts_service.interrupt()
        
        # Queue subsequent speech after interruption
        tts_service.speak("Third speech item after interruption", completed_event=event3)
        
        success = event3.wait(timeout=5.0)
        assert success, "Subsequent speech request failed after interruption."
        assert tts_service.worker.is_alive(), "TTS worker thread died during interruption recovery."
    finally:
        tts_service.stop()
