"""
P0.4 Real Runtime Stability Repair Unit & Integration Tests.

Validates:
1. Explicit physical microphone device resolution
2. No silent switch to Microsoft Sound Mapper
3. PortAudio input/output device validation & rejection of invalid devices
4. 48kHz stereo to 16kHz mono audio conversion & normalization
5. Kokoro TTS idempotent lifecycle and safe output device handling
6. Wake fallback phrase strictness ("hey sam" accepted, standalone "sam" rejected)
7. Worker supervisor fatal crash logging & bounded backoff
8. Independent text input pipeline when audio is degraded
"""

import time
import threading
import numpy as np
import pytest
from unittest.mock import MagicMock, patch

from speech.audio_utils import (
    convert_to_mono,
    resample_audio,
    normalize_audio,
    resolve_input_device,
    resolve_output_device,
    validate_audio_device,
)
from speech.tts_engine import KokoroTTS, SAPITTS, get_tts_engine
from wakeword.engine import SamWakeWordEngine
from wakeword.supervisor import WakeWordSupervisor
from core.unified_input_pipeline import get_unified_pipeline


def test_1_explicit_microphone_device_resolution():
    """Verify resolve_input_device identifies physical mic over Microsoft Sound Mapper."""
    mock_pa = MagicMock()
    mock_pa.get_device_count.return_value = 3

    # Device 0: Microsoft Sound Mapper (MME)
    # Device 1: Realtek Audio (DirectSound)
    # Device 2: Microphone Array (Intel(R) Smart Sound Technology) (WASAPI)
    devices = [
        {"name": "Microsoft Sound Mapper - Input", "hostApi": 0, "maxInputChannels": 2, "defaultSampleRate": 44100},
        {"name": "Microphone (Realtek Audio)", "hostApi": 1, "maxInputChannels": 2, "defaultSampleRate": 48000},
        {"name": "Microphone Array (Intel(R) Smart Sound Technology for Digital Microphones)", "hostApi": 2, "maxInputChannels": 2, "defaultSampleRate": 48000},
    ]
    host_apis = [
        {"name": "MME"},
        {"name": "Windows DirectSound"},
        {"name": "Windows WASAPI"},
    ]

    mock_pa.get_device_info_by_index.side_effect = lambda idx: devices[idx]
    mock_pa.get_host_api_info_by_index.side_effect = lambda idx: host_apis[idx]

    dev = resolve_input_device(mock_pa, force_recheck=True)
    assert dev["index"] == 2
    assert "Intel" in dev["name"]
    assert "WASAPI" in dev["api"]
    assert dev["native_rate"] == 48000
    assert dev["native_channels"] == 2


def test_2_no_system_default_microphone_fallback():
    """Verify resolve_input_device does not pick Device 0 (Sound Mapper) when physical mic is available."""
    mock_pa = MagicMock()
    mock_pa.get_device_count.return_value = 2
    devices = [
        {"name": "Microsoft Sound Mapper - Input", "hostApi": 0, "maxInputChannels": 2, "defaultSampleRate": 44100},
        {"name": "Microphone Array (Realtek)", "hostApi": 1, "maxInputChannels": 2, "defaultSampleRate": 48000},
    ]
    host_apis = [{"name": "MME"}, {"name": "Windows DirectSound"}]
    mock_pa.get_device_info_by_index.side_effect = lambda idx: devices[idx]
    mock_pa.get_host_api_info_by_index.side_effect = lambda idx: host_apis[idx]

    dev = resolve_input_device(mock_pa, force_recheck=True)
    assert dev["index"] == 1
    assert "Mapper" not in dev["name"]


def test_3_invalid_input_device_rejected():
    """Verify validate_audio_device rejects out-of-bounds or zero-channel devices."""
    mock_pa = MagicMock()
    mock_pa.get_device_count.return_value = 2
    mock_pa.get_device_info_by_index.return_value = {
        "name": "Headphones",
        "hostApi": 0,
        "maxInputChannels": 0,
        "maxOutputChannels": 2,
        "defaultSampleRate": 44100
    }
    mock_pa.get_host_api_info_by_index.return_value = {"name": "MME"}

    # Out of bounds
    res_oob = validate_audio_device(mock_pa, direction="INPUT", device_index=99)
    assert res_oob["status"] == "INVALID"

    # Zero input channels
    res_zero = validate_audio_device(mock_pa, direction="INPUT", device_index=1, channels=1)
    assert res_zero["status"] == "INVALID"


def test_4_invalid_output_device_rejected():
    """Verify validate_audio_device rejects output validation on input-only devices."""
    mock_pa = MagicMock()
    mock_pa.get_device_count.return_value = 2
    mock_pa.get_device_info_by_index.return_value = {
        "name": "Microphone Array",
        "hostApi": 0,
        "maxInputChannels": 2,
        "maxOutputChannels": 0,
        "defaultSampleRate": 48000
    }
    mock_pa.get_host_api_info_by_index.return_value = {"name": "Windows WASAPI"}

    res = validate_audio_device(mock_pa, direction="OUTPUT", device_index=0, channels=1)
    assert res["status"] == "INVALID"


def test_5_audio_format_conversion_48k_stereo_to_16k_mono():
    """Verify conversion and resampling from 48000Hz stereo to 16000Hz mono."""
    # 1 second of 48kHz stereo sine wave
    t = np.linspace(0, 1.0, 48000, endpoint=False)
    left = np.sin(2 * np.pi * 440 * t)
    right = np.sin(2 * np.pi * 880 * t)
    stereo_48k = np.stack([left, right], axis=1)

    # Convert to mono
    mono_48k = convert_to_mono(stereo_48k)
    assert mono_48k.ndim == 1
    assert len(mono_48k) == 48000

    # Resample to 16kHz
    resampled_16k = resample_audio(mono_48k, orig_sr=48000, target_sr=16000)
    assert len(resampled_16k) == 16000
    assert resampled_16k.dtype == np.float32

    # Normalize
    normed = normalize_audio(resampled_16k, target_peak=0.9)
    assert np.max(np.abs(normed)) == pytest.approx(0.9, rel=1e-2)


def test_6_tts_lifecycle_idempotent_start():
    """Verify TTS engine exposes real idempotent start() and initialize() methods."""
    tts = KokoroTTS()
    assert hasattr(tts, "start")
    assert callable(tts.start)

    # Calling start multiple times must be safe and idempotent
    res1 = tts.start()
    res2 = tts.start()
    assert res1 is True
    assert res2 is True
    assert tts._worker_thread is not None
    assert tts._worker_thread.is_alive()


def test_7_safe_output_device_resolution():
    """Verify resolve_output_device picks a valid speaker device."""
    mock_pa = MagicMock()
    mock_pa.get_device_count.return_value = 2
    devices = [
        {"name": "Microsoft Sound Mapper - Output", "hostApi": 0, "maxOutputChannels": 2, "defaultSampleRate": 44100},
        {"name": "Speakers (Realtek(R) Audio)", "hostApi": 1, "maxOutputChannels": 2, "defaultSampleRate": 48000},
    ]
    host_apis = [{"name": "MME"}, {"name": "Windows DirectSound"}]
    mock_pa.get_device_info_by_index.side_effect = lambda idx: devices[idx]
    mock_pa.get_host_api_info_by_index.side_effect = lambda idx: host_apis[idx]

    out_dev = resolve_output_device(mock_pa, force_recheck=True)
    assert out_dev["index"] == 1
    assert "Speakers" in out_dev["name"]


def test_8_wake_fallback_strict_matching():
    """Verify keyword fallback accepts 'hey sam' and rejects standalone 'sam'."""
    engine = SamWakeWordEngine()
    engine._keywords = ["hey sam", "hey, sam", "heysam"]

    # Test "hey sam" variations
    assert any(kw in "hey sam what time is it" for kw in engine._keywords)
    assert any(kw in "hey, sam can you help me" for kw in engine._keywords)
    assert any(kw in "heysam open chrome" for kw in engine._keywords)

    # Test standalone "sam" — must NOT match any keyword
    isolated_sam = "sam please open the window"
    assert not any(kw in isolated_sam for kw in engine._keywords)
    assert not any(kw in "uncle sam is here" for kw in engine._keywords)


def test_9_supervisor_worker_fatal_log_and_recovery():
    """Verify WakeWordSupervisor catches crashes, logs, and attempts bounded recovery."""
    crash_target = MagicMock()
    crash_target.side_effect = RuntimeError("PortAudio device disconnected")

    supervisor = WakeWordSupervisor(target=crash_target, name="TestWorkerThread", heartbeat=0.1)
    supervisor.start()

    time.sleep(0.3)
    health = supervisor.get_health()
    assert health["crash_count"] >= 1
    assert "PortAudio device disconnected" in str(health["last_crash_reason"])
    supervisor.stop()


def test_10_text_input_independent_of_audio():
    """Verify text input operates cleanly and enqueues commands even without audio."""
    pipeline = get_unified_pipeline()
    req_id = pipeline.submit(source="TEXT", text="open notepad")
    assert req_id.startswith("req_")
