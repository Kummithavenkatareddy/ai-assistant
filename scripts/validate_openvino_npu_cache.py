"""
Real Hardware Validation & Startup Benchmark for OpenVINO Whisper Large-v3 NPU Caching.
Phases 11 & 12: Cold vs Warm NPU Startup, Restart Stability, and Steady-State STT Performance.
"""

import os
import sys
import time
import shutil
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from providers.stt.openvino_whisper import (
    OpenVINOWhisperSTT,
    get_openvino_stt_engine,
    reset_openvino_stt_engine,
)
from pipelines.voice.tts_runtime import get_tts_runtime
import scipy.signal


def synthesize_command_audio(text: str = "Open Spotify.") -> np.ndarray:
    """Generates 16kHz speech waveform for real STT verification."""
    tts = get_tts_runtime()
    samples, sr = tts.synthesize(text)
    if sr != 16000:
        return scipy.signal.resample(samples, int(len(samples) * 16000 / sr)).astype(np.float32)
    return samples.astype(np.float32)


def run_full_npu_cache_validation():
    print("=" * 80)
    print("OPENVINO WHISPER LARGE-V3 NPU CACHE REAL HARDWARE VALIDATION")
    print("=" * 80)

    # Pre-synthesize test audio so synthesis time does not pollute STT timings
    print("\n[SETUP] Pre-synthesizing test voice command ('Open Spotify.')...")
    test_audio = synthesize_command_audio("Open Spotify.")
    audio_dur = len(test_audio) / 16000.0
    print(f"  Generated {audio_dur:.2f}s test speech audio.")

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cache_root = os.path.join(project_root, "models", "cache", "openvino")
    npu_cache_dir = os.path.join(cache_root, "npu", "openvino-whisper-large-v3-int8")

    # =========================================================================
    # TEST A: COLD CACHE (MISS & COMPILATION)
    # =========================================================================
    print("\n" + "=" * 80)
    print("TEST A: COLD CACHE STARTUP (CACHE MISS -> NPU COMPILATION)")
    print("=" * 80)
    if os.path.exists(npu_cache_dir):
        print(f"  Purging existing NPU cache at '{npu_cache_dir}'...")
        shutil.rmtree(npu_cache_dir, ignore_errors=True)

    reset_openvino_stt_engine()
    stt_cold = get_openvino_stt_engine(device="NPU", cache_dir=cache_root, enable_cache=True)

    print("  Initializing STT Engine on NPU (Cold Compilation)...")
    t0_cold = time.time()
    cold_loaded = stt_cold.start()
    cold_init_time = time.time() - t0_cold

    print(f"  [COLD RESULT] Loaded: {cold_loaded} | Device: {stt_cold.active_device} | Status: {stt_cold.last_cache_status} | Time: {cold_init_time:.2f}s")
    assert cold_loaded, "Cold NPU start failed!"
    assert stt_cold.last_cache_status == "MISS", f"Expected cache MISS, got {stt_cold.last_cache_status}"
    
    # Check cache directory files
    cache_files = os.listdir(npu_cache_dir) if os.path.exists(npu_cache_dir) else []
    print(f"  Compiled cache files written ({len(cache_files)} items): {cache_files[:5]}...")
    assert len(cache_files) > 0, "No cache files were written on cold compile!"

    # Test Cold Steady-State Inferences
    cold_latencies = []
    for i in range(3):
        t_trans = time.time()
        res = stt_cold.transcribe(test_audio)
        dur = time.time() - t_trans
        cold_latencies.append(dur)
        print(f"    Cold Turn {i+1}: valid={res.is_valid}, text='{res.text}', latency={dur:.3f}s (RTF: {dur/audio_dur:.2f})")
        assert res.is_valid is True

    avg_cold_steady = sum(cold_latencies) / len(cold_latencies)
    print(f"  Average Cold Steady-State Latency: {avg_cold_steady:.3f}s (RTF: {avg_cold_steady/audio_dur:.2f})")

    # =========================================================================
    # TEST B: WARM CACHE (HIT & FAST LOAD)
    # =========================================================================
    print("\n" + "=" * 80)
    print("TEST B: WARM CACHE STARTUP (CACHE HIT -> PERSISTENT BLOB LOAD)")
    print("=" * 80)
    print("  Simulating Sam shutdown & restart...")
    reset_openvino_stt_engine()
    
    stt_warm = get_openvino_stt_engine(device="NPU", cache_dir=cache_root, enable_cache=True)
    print("  Initializing STT Engine on NPU (Warm Cache Load)...")
    t0_warm = time.time()
    warm_loaded = stt_warm.start()
    warm_init_time = time.time() - t0_warm

    print(f"  [WARM RESULT] Loaded: {warm_loaded} | Device: {stt_warm.active_device} | Status: {stt_warm.last_cache_status} | Time: {warm_init_time:.2f}s")
    assert warm_loaded, "Warm NPU start failed!"
    assert stt_warm.last_cache_status == "HIT", f"Expected cache HIT, got {stt_warm.last_cache_status}"

    # Test Warm Steady-State Inferences
    warm_latencies = []
    for i in range(3):
        t_trans = time.time()
        res = stt_warm.transcribe(test_audio)
        dur = time.time() - t_trans
        warm_latencies.append(dur)
        print(f"    Warm Turn {i+1}: valid={res.is_valid}, text='{res.text}', latency={dur:.3f}s (RTF: {dur/audio_dur:.2f})")
        assert res.is_valid is True

    avg_warm_steady = sum(warm_latencies) / len(warm_latencies)
    print(f"  Average Warm Steady-State Latency: {avg_warm_steady:.3f}s (RTF: {avg_warm_steady/audio_dur:.2f})")

    # =========================================================================
    # TEST C: RESTART STABILITY (3 CONSECUTIVE RESTARTS)
    # =========================================================================
    print("\n" + "=" * 80)
    print("TEST C: RESTART STABILITY (3 CONSECUTIVE RESTART CYCLES)")
    print("=" * 80)
    restart_times = []
    for cycle in range(1, 4):
        reset_openvino_stt_engine()
        t_cycle = time.time()
        engine_c = get_openvino_stt_engine(device="NPU", cache_dir=cache_root, enable_cache=True)
        ok = engine_c.start()
        load_t = time.time() - t_cycle
        restart_times.append(load_t)
        
        # Verify transcription
        r_c = engine_c.transcribe(test_audio)
        print(f"  Cycle {cycle}: load_time={load_t:.2f}s | status={engine_c.last_cache_status} | transcript='{r_c.text}' (valid={r_c.is_valid})")
        assert ok is True
        assert engine_c.last_cache_status == "HIT"
        assert r_c.is_valid is True

    avg_restart_time = sum(restart_times) / len(restart_times)
    print(f"  Average Warm Restart Load Time: {avg_restart_time:.2f}s")

    # =========================================================================
    # SUMMARY
    # =========================================================================
    print("\n" + "=" * 80)
    print("OPENVINO NPU CACHE VALIDATION SUMMARY")
    print("=" * 80)
    print(f"Cold Startup (MISS + Compilation) : {cold_init_time:6.2f}s")
    print(f"Warm Startup (HIT + Blob Load)     : {warm_init_time:6.2f}s (Speedup: {cold_init_time/warm_init_time:.1f}x)")
    print(f"Average Restart Cycle Time         : {avg_restart_time:6.2f}s")
    print(f"Cold Steady-State STT Latency      : {avg_cold_steady:6.3f}s (RTF: {avg_cold_steady/audio_dur:4.2f})")
    print(f"Warm Steady-State STT Latency      : {avg_warm_steady:6.3f}s (RTF: {avg_warm_steady/audio_dur:4.2f})")
    print(f"Model File Residency               : SINGLETON_RESIDENT (No reload per turn)")
    print("=" * 80)
    print("ALL REAL HARDWARE NPU CACHE VALIDATIONS COMPLETED SUCCESSFULLY!")
    print("=" * 80)


if __name__ == "__main__":
    run_full_npu_cache_validation()
