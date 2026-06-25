import pytest
import time
import threading
from unittest.mock import patch, MagicMock

from core.request_context import request_scope, get_request_id, generate_request_id
from speech.audio_lock import acquire_microphone, audio_device_lock
from wakeword.diagnostics import get_diagnostics, WakeWordDiagnostics
from wakeword.supervisor import WakeWordSupervisor

def test_request_context():
    # Test request scope generates and propagates request IDs
    assert get_request_id() is None
    
    with request_scope() as rid1:
        assert rid1 is not None
        assert get_request_id() == rid1
        
        # Test nested scopes reuse the parent ID
        with request_scope() as rid2:
            assert rid2 == rid1
            assert get_request_id() == rid1
            
        # Outer scope still has original ID
        assert get_request_id() == rid1
        
    assert get_request_id() is None

def test_audio_lock_mutual_exclusion():
    # Make sure lock is not held
    if audio_device_lock.locked():
        audio_device_lock.release()

    with acquire_microphone("TestOwner1"):
        assert audio_device_lock.locked()
        
        # Another request should timeout
        with pytest.raises(TimeoutError):
            with acquire_microphone("TestOwner2", timeout=0.1):
                pass
                
    assert not audio_device_lock.locked()

def test_wakeword_diagnostics():
    # Create fresh diagnostics to avoid pollution from global state
    diag = WakeWordDiagnostics()
    diag.record_audio_frame(0.0005)  # silent frame
    diag.record_audio_frame(0.05)    # non-silent
    diag.record_neural_check("hey_jarvis", 0.8, 0.5)  # detection
    diag.record_neural_check("hey_jarvis", 0.4, 0.5)  # near miss
    diag.record_neural_check("hey_jarvis", 0.1, 0.5)  # below
    diag.record_fallback_check("hey buddy", "buddy")  # fallback detection
    diag.record_detection_latency(120.0)
    
    report = diag.get_report()
    assert report["audio"]["silent_frames"] == 1
    assert report["audio"]["frames_total"] == 2
    assert report["audio"]["silent_pct"] == 50.0
    assert report["neural"]["detections"] == 1
    assert report["neural"]["near_misses"] == 1
    assert report["fallback"]["detections"] == 1
    assert report["latency"]["last_ms"] == 120.0

def test_supervisor_crash_detection():
    run_count = 0
    
    def dummy_target():
        nonlocal run_count
        run_count += 1
        raise ValueError("Simulated crash")
        
    supervisor = WakeWordSupervisor(dummy_target, name="TestLoopThread", heartbeat=0.05)
    
    try:
        supervisor.start()
        # Wait enough time for thread to run, crash, and monitor loop to check
        time.sleep(0.3)
    finally:
        supervisor.stop()
            
    health = supervisor.get_health()
    assert health["crash_count"] > 0
    assert "Simulated crash" in health["last_crash_reason"]
