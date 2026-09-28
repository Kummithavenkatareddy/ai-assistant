"""
Isolated Whisper Large-v3 OpenVINO / NPU Benchmark & Validation Script.
Phases 2 & 9: Controlled benchmark comparing NPU, GPU, and CPU execution.
"""

import os
import sys
import time
import math
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

def generate_test_audio_samples():
    """Generates synthetic test audio waveforms at 16kHz mono float32."""
    sr = 16000
    samples = {}
    
    # 1. Silence (1.5s)
    samples["silence_1.5s"] = {
        "audio": np.zeros(int(1.5 * sr), dtype=np.float32),
        "duration": 1.5,
        "type": "silence"
    }
    
    # 2. Low noise (1.5s)
    samples["noise_1.5s"] = {
        "audio": np.random.normal(0, 0.005, int(1.5 * sr)).astype(np.float32),
        "duration": 1.5,
        "type": "noise"
    }
    
    # 3. Short tone burst (1.5s) - synthetic speech-like harmonics
    t_short = np.linspace(0, 1.5, int(1.5 * sr), endpoint=False)
    short_wave = (
        0.3 * np.sin(2 * np.pi * 220 * t_short) +
        0.2 * np.sin(2 * np.pi * 440 * t_short) +
        0.1 * np.sin(2 * np.pi * 880 * t_short)
    ).astype(np.float32)
    samples["short_1.5s"] = {
        "audio": short_wave,
        "duration": 1.5,
        "type": "synthetic_audio"
    }

    # 4. Medium tone burst (3.5s)
    t_med = np.linspace(0, 3.5, int(3.5 * sr), endpoint=False)
    med_wave = (
        0.3 * np.sin(2 * np.pi * 300 * t_med) +
        0.15 * np.sin(2 * np.pi * 600 * t_med)
    ).astype(np.float32)
    samples["medium_3.5s"] = {
        "audio": med_wave,
        "duration": 3.5,
        "type": "synthetic_audio"
    }

    # 5. Long tone burst (6.5s)
    t_long = np.linspace(0, 6.5, int(6.5 * sr), endpoint=False)
    long_wave = (
        0.3 * np.sin(2 * np.pi * 250 * t_long) +
        0.15 * np.sin(2 * np.pi * 500 * t_long)
    ).astype(np.float32)
    samples["long_6.5s"] = {
        "audio": long_wave,
        "duration": 6.5,
        "type": "synthetic_audio"
    }

    return samples


def test_openvino_device(model_path: str, device: str):
    print("\n" + "=" * 80)
    print(f"TESTING OPENVINO GENAI WHISPER PIPELINE ON DEVICE: '{device}'")
    print("=" * 80)
    
    import openvino_genai as ov_genai
    
    print(f"Model path: {os.path.abspath(model_path)}")
    print(f"Target device: {device}")
    
    # 1. Cold Model Load
    t0 = time.time()
    try:
        pipeline = ov_genai.WhisperPipeline(model_path, device=device)
        load_time = time.time() - t0
        print(f"[OK] Pipeline loaded successfully in {load_time:.2f}s on {device}!")
    except Exception as exc:
        load_time = time.time() - t0
        print(f"[FAIL] Pipeline failed to load on {device} after {load_time:.2f}s: {exc}")
        return {
            "device": device,
            "success": False,
            "error": str(exc),
            "load_time": load_time
        }

    # 2. Configure Generation Config
    try:
        config = pipeline.get_generation_config()
        config.language = "<|en|>"
        config.task = "transcribe"
        config.return_timestamps = True
        config.max_new_tokens = 128
    except Exception as exc:
        print(f"[WARN] Error setting generation config: {exc}")
        config = None

    samples = generate_test_audio_samples()
    results = []

    # 3. Warm-up / First Inference
    print("\n--- Running Inferences ---")
    for name, sinfo in samples.items():
        raw_audio = sinfo["audio"]
        dur = sinfo["duration"]
        
        # Preprocessing
        t_prep_0 = time.time()
        # Convert float32 1D numpy array into a list of floats as expected by WhisperPipeline.generate
        if isinstance(raw_audio, np.ndarray):
            audio_input = raw_audio.tolist()
        else:
            audio_input = raw_audio
        prep_time = time.time() - t_prep_0

        # Inference
        t_infer_0 = time.time()
        try:
            if config is not None:
                res = pipeline.generate(audio_input, config)
            else:
                res = pipeline.generate(audio_input)
            infer_time = time.time() - t_infer_0
            success = True
            
            # Postprocessing / inspection
            t_post_0 = time.time()
            text = res.texts[0] if hasattr(res, "texts") and res.texts else str(res)
            scores = res.scores if hasattr(res, "scores") else []
            chunks = res.chunks if hasattr(res, "chunks") else []
            post_time = time.time() - t_post_0
            
            total_time = prep_time + infer_time + post_time
            rtf = total_time / dur if dur > 0 else 0.0

            print(f"Sample: {name:15s} | Dur: {dur:4.1f}s | Prep: {prep_time*1000:5.1f}ms | "
                  f"Infer: {infer_time:5.2f}s | Post: {post_time*1000:4.1f}ms | "
                  f"Total: {total_time:5.2f}s | RTF: {rtf:4.2f} | Decoded: '{text.strip()}'")

            results.append({
                "sample": name,
                "duration": dur,
                "prep_time": prep_time,
                "infer_time": infer_time,
                "post_time": post_time,
                "total_time": total_time,
                "rtf": rtf,
                "text": text.strip(),
                "success": True
            })
        except Exception as exc:
            infer_time = time.time() - t_infer_0
            print(f"Sample: {name:15s} | Dur: {dur:4.1f}s | Infer FAILED in {infer_time:.2f}s: {exc}")
            results.append({
                "sample": name,
                "duration": dur,
                "error": str(exc),
                "success": False
            })

    # 4. Repeated steady-state test on short sample to verify model residency
    print("\n--- Repeated Steady-State Inferences (3 iterations) ---")
    short_audio = samples["short_1.5s"]["audio"].tolist()
    steady_latencies = []
    for i in range(3):
        t_start = time.time()
        try:
            if config is not None:
                res = pipeline.generate(short_audio, config)
            else:
                res = pipeline.generate(short_audio)
            elapsed = time.time() - t_start
            steady_latencies.append(elapsed)
            print(f"  Iteration {i+1}: latency={elapsed:.3f}s, RTF={elapsed/1.5:.2f}")
        except Exception as exc:
            print(f"  Iteration {i+1} FAILED: {exc}")

    avg_steady = sum(steady_latencies) / len(steady_latencies) if steady_latencies else 0.0
    print(f"\n[SUMMARY for {device}] Model Load: {load_time:.2f}s | Avg Steady-State Latency (1.5s): {avg_steady:.3f}s (RTF: {avg_steady/1.5:.2f})")
    
    return {
        "device": device,
        "success": True,
        "load_time": load_time,
        "avg_steady": avg_steady,
        "results": results
    }


if __name__ == "__main__":
    model_dir = "models/stt/openvino-whisper-large-v3-int8"
    
    print("Testing OpenVINO Whisper Large-v3 across devices (NPU, GPU, CPU)...")
    
    # Test NPU
    npu_report = test_openvino_device(model_dir, "NPU")
    
    # Test GPU
    gpu_report = test_openvino_device(model_dir, "GPU")
    
    # Test CPU
    cpu_report = test_openvino_device(model_dir, "CPU")
    
    print("\n" + "=" * 80)
    print("ALL DEVICE COMPARISON SUMMARY")
    print("=" * 80)
    for rep in [npu_report, gpu_report, cpu_report]:
        dev = rep["device"]
        if rep.get("success"):
            print(f"Device: {dev:5s} | SUCCESS | Load: {rep['load_time']:5.2f}s | Steady (1.5s audio): {rep['avg_steady']:5.3f}s (RTF: {rep['avg_steady']/1.5:4.2f})")
        else:
            print(f"Device: {dev:5s} | FAILED  | Error: {rep.get('error')}")
    print("=" * 80)
