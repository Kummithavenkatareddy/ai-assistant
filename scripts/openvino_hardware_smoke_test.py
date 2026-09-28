"""
Real Hardware Smoke Test for OpenVINO Whisper Large-v3 STT (NPU/GPU/CPU).
Executes real audio commands and verifies:
1. "open spotify"
2. "play dude songs"
3. A normal conversational sentence
4. A second conversational sentence without saying the wake word
5. Silence / noise rejection
6. Another normal command ("search python documentation")
"""

import os
import sys
import time
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from providers.stt.openvino_whisper import get_openvino_stt_engine, TranscriptionStatus
from pipelines.voice.tts_runtime import get_tts_runtime
import scipy.signal


def synthesize_speech_16k(text: str) -> np.ndarray:
    """Uses local Kokoro TTS to generate realistic human speech audio for STT testing."""
    tts = get_tts_runtime()
    samples, sr = tts.synthesize(text)
    if sr != 16000:
        audio_16k = scipy.signal.resample(samples, int(len(samples) * 16000 / sr)).astype(np.float32)
    else:
        audio_16k = samples.astype(np.float32)
    return audio_16k


def run_real_hardware_smoke_test():
    print("=" * 80)
    print("OPENVINO WHISPER LARGE-V3 REAL HARDWARE SMOKE TEST")
    print("=" * 80)

    # 1. Initialize OpenVINO STT Engine (NPU with GPU/CPU fallback)
    print("\n[STEP 1] Initializing persistent OpenVINO Whisper Large-v3 STT Engine...")
    t0 = time.time()
    stt = get_openvino_stt_engine(device="NPU")
    loaded = stt.start()
    init_dur = time.time() - t0
    print(f"  Initialized: {loaded} on device: '{stt.active_device}' in {init_dur:.2f}s (Resident Singleton)")
    assert loaded, "Failed to initialize OpenVINO STT Engine"

    # Define test cases
    test_cases = [
        {"id": 1, "name": "Short Command", "text": "Open Spotify.", "expect_valid": True},
        {"id": 2, "name": "Compound Media Command", "text": "Play dude songs.", "expect_valid": True},
        {"id": 3, "name": "Conversational Sentence 1", "text": "What is the weather today in New York?", "expect_valid": True},
        {"id": 4, "name": "Conversational Sentence 2", "text": "And how about tomorrow?", "expect_valid": True},
        {"id": 5, "name": "Silence / Noise Interval", "text": None, "expect_valid": False},
        {"id": 6, "name": "Desktop Search Command", "text": "Search Python documentation on Chrome.", "expect_valid": True},
    ]

    results = []

    for tc in test_cases:
        tc_id = tc["id"]
        tc_name = tc["name"]
        prompt_text = tc["text"]
        expect_valid = tc["expect_valid"]

        print(f"\n--- Running Test {tc_id}: {tc_name} ---")
        if prompt_text:
            print(f"  Synthesizing voice audio for: '{prompt_text}'...")
            audio_16k = synthesize_speech_16k(prompt_text)
        else:
            print("  Generating 1.5s ambient noise waveform...")
            audio_16k = np.random.normal(0, 0.001, 16000 * 2).astype(np.float32)

        audio_dur = len(audio_16k) / 16000.0

        t_trans_0 = time.time()
        res = stt.transcribe(audio_16k)
        total_lat = time.time() - t_trans_0
        rtf = total_lat / audio_dur if audio_dur > 0 else 0.0

        print(f"  Result: valid={res.is_valid}, status={res.status}, text='{res.text}', latency={total_lat:.3f}s (RTF: {rtf:.2f})")
        print(f"  Metrics: speech_prob={res.speech_prob:.2f}, avg_logprob={res.avg_logprob:.2f}, rejection={res.rejection_reason}")

        if expect_valid:
            assert res.is_valid is True, f"Expected valid transcript for '{prompt_text}', got status={res.status} reason={res.rejection_reason}"
            assert res.status == TranscriptionStatus.VALID_TRANSCRIPT
            assert len(res.text.strip()) > 0
        else:
            assert res.is_valid is False, f"Expected rejection for silence/noise, got: '{res.text}'"
            assert res.status in (TranscriptionStatus.NO_SPEECH, TranscriptionStatus.HALLUCINATION_FILTERED)

        results.append({
            "id": tc_id,
            "name": tc_name,
            "text": res.text,
            "valid": res.is_valid,
            "latency": total_lat,
            "audio_dur": audio_dur,
            "rtf": rtf,
            "device": stt.active_device
        })

    print("\n" + "=" * 80)
    print("REAL HARDWARE SMOKE TEST SUMMARY")
    print("=" * 80)
    for r in results:
        v_str = "VALID  " if r["valid"] else "REJECT "
        print(f"Test {r['id']}: {r['name']:30s} | {v_str} | Latency: {r['latency']:5.3f}s (RTF: {r['rtf']:4.2f}) | Decoded: '{r['text']}'")
    print("=" * 80)
    print("ALL REAL HARDWARE SMOKE TESTS PASSED!")
    print("=" * 80)


if __name__ == "__main__":
    run_real_hardware_smoke_test()
