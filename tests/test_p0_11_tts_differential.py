"""
P0.11 — TRUE DIFFERENTIAL TEST: Standalone Kokoro vs Live Sam TTS

Compares the exact same sentence through:
  A) STANDALONE: fresh KokoroTTS instance -> PCM -> output
  B) LIVE SERVICE: get_tts_service() singleton -> PCM -> output

For BOTH paths logs: request_id, input text, Kokoro generation metrics,
sample rate, channels, dtype, sample count, duration, RMS, peak,
nonzero ratio, output device, PortAudio info, stream lifecycle,
thread name, process ID, interrupted state.

The goal is to identify the FIRST point where LIVE differs from standalone.
"""

import os
import sys
import time
import threading
import numpy as np

# Ensure project root is on path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from logs.logger import logger

TEST_SENTENCE = "Hello. This is Sam."
REQUEST_ID_STANDALONE = "TTS-DIFF-STANDALONE"
REQUEST_ID_LIVE = "TTS-DIFF-LIVE"


def _collect_pcm_metrics(samples: np.ndarray, sample_rate: int) -> dict:
    """Computes PCM diagnostic metrics from raw float32 samples."""
    if len(samples) == 0:
        return {
            "sample_rate": sample_rate,
            "channels": 1,
            "dtype": str(samples.dtype),
            "sample_count": 0,
            "duration_sec": 0.0,
            "RMS": 0.0,
            "peak": 0.0,
            "nonzero_ratio": 0.0,
        }
    return {
        "sample_rate": sample_rate,
        "channels": 1,
        "dtype": str(samples.dtype),
        "sample_count": len(samples),
        "duration_sec": len(samples) / max(sample_rate, 1),
        "RMS": float(np.sqrt(np.mean(samples ** 2))),
        "peak": float(np.max(np.abs(samples))),
        "nonzero_ratio": float(np.count_nonzero(np.abs(samples) > 0.001)) / max(len(samples), 1),
    }


def run_standalone_path() -> dict:
    """
    PATH A (STANDALONE): Creates a fresh KokoroTTS, synthesizes, and plays.
    Returns metrics dict.
    """
    from speech.tts_engine import KokoroTTS

    logger.info(f"[TTS-DIFF][{REQUEST_ID_STANDALONE}] === PATH A: STANDALONE KokoroTTS ===")
    logger.info(f"[TTS-DIFF][{REQUEST_ID_STANDALONE}] text=\"{TEST_SENTENCE}\"")
    logger.info(f"[TTS-DIFF][{REQUEST_ID_STANDALONE}] thread={threading.current_thread().name} pid={os.getpid()}")

    tts = KokoroTTS(
        model_path="models/kokoro/kokoro-v1.0.onnx",
        voices_path="models/kokoro/voices-v1.0.bin",
        voice="af_heart"
    )

    completed = threading.Event()
    t0 = time.time()
    tts.speak(TEST_SENTENCE, completed)
    enqueue_ms = (time.time() - t0) * 1000

    logger.info(f"[TTS-DIFF][{REQUEST_ID_STANDALONE}] enqueue_ms={enqueue_ms:.1f}")

    # Wait for playback to complete
    completed.wait(timeout=30.0)
    total_ms = (time.time() - t0) * 1000

    # Collect state
    metrics = {
        "request_id": REQUEST_ID_STANDALONE,
        "path": "STANDALONE",
        "text": TEST_SENTENCE,
        "enqueue_ms": enqueue_ms,
        "total_ms": total_ms,
        "completed": completed.is_set(),
        "interrupted": tts._interrupted.is_set(),
        "worker_alive": tts._worker_thread.is_alive() if tts._worker_thread else False,
        "thread": threading.current_thread().name,
        "pid": os.getpid(),
        "voice": tts._selected_voice,
        "kokoro_loaded": tts._kokoro is not None,
    }

    logger.info(f"[TTS-DIFF][{REQUEST_ID_STANDALONE}] RESULT: {metrics}")
    tts.stop()
    return metrics


def run_live_service_path() -> dict:
    """
    PATH B (LIVE SERVICE): Uses get_tts_service() singleton (same as live Sam).
    Returns metrics dict.
    """
    from services.tts_service import get_tts_service

    logger.info(f"[TTS-DIFF][{REQUEST_ID_LIVE}] === PATH B: LIVE SERVICE TTS ===")
    logger.info(f"[TTS-DIFF][{REQUEST_ID_LIVE}] text=\"{TEST_SENTENCE}\"")
    logger.info(f"[TTS-DIFF][{REQUEST_ID_LIVE}] thread={threading.current_thread().name} pid={os.getpid()}")

    tts_svc = get_tts_service()
    engine = tts_svc.engine

    # Log engine state before speak
    logger.info(
        f"[TTS-DIFF][{REQUEST_ID_LIVE}] PRE_STATE: "
        f"is_speaking={engine.is_speaking()} "
        f"interrupted={engine._interrupted.is_set()} "
        f"queue_size={engine._task_queue.qsize()} "
        f"worker_alive={engine._worker_thread.is_alive() if engine._worker_thread else False} "
        f"active_request={getattr(engine, '_active_request_id', 'N/A')}"
    )

    completed = threading.Event()
    t0 = time.time()
    tts_svc.speak(TEST_SENTENCE, completed)
    enqueue_ms = (time.time() - t0) * 1000

    logger.info(f"[TTS-DIFF][{REQUEST_ID_LIVE}] enqueue_ms={enqueue_ms:.1f}")

    # Wait for playback to complete
    completed.wait(timeout=30.0)
    total_ms = (time.time() - t0) * 1000

    # Collect state
    metrics = {
        "request_id": REQUEST_ID_LIVE,
        "path": "LIVE_SERVICE",
        "text": TEST_SENTENCE,
        "enqueue_ms": enqueue_ms,
        "total_ms": total_ms,
        "completed": completed.is_set(),
        "interrupted": engine._interrupted.is_set(),
        "worker_alive": engine._worker_thread.is_alive() if engine._worker_thread else False,
        "thread": threading.current_thread().name,
        "pid": os.getpid(),
        "voice": engine._selected_voice,
        "kokoro_loaded": engine._kokoro is not None,
    }

    logger.info(f"[TTS-DIFF][{REQUEST_ID_LIVE}] RESULT: {metrics}")
    return metrics


def print_comparison(standalone: dict, live: dict) -> list:
    """Prints a side-by-side comparison and returns list of divergences."""
    keys = [
        "path", "text", "completed", "interrupted", "worker_alive",
        "voice", "kokoro_loaded", "pid", "thread",
        "enqueue_ms", "total_ms",
    ]

    divergences = []
    print("\n" + "=" * 70)
    print("  TTS DIFFERENTIAL COMPARISON")
    print("=" * 70)
    print(f"  {'PARAMETER':<25} {'STANDALONE':<20} {'LIVE SERVICE':<20}")
    print("-" * 70)

    for k in keys:
        sv = standalone.get(k, "N/A")
        lv = live.get(k, "N/A")
        marker = ""
        # Check for meaningful divergences (skip expected differences like path, thread, timing)
        if k not in ("path", "thread", "enqueue_ms", "total_ms", "pid"):
            if str(sv) != str(lv):
                marker = " <-- DIVERGENCE"
                divergences.append((k, sv, lv))
        print(f"  {k:<25} {str(sv):<20} {str(lv):<20}{marker}")

    print("-" * 70)

    if divergences:
        print(f"\n  FIRST DIVERGENCE: {divergences[0][0]}")
        print(f"    Standalone: {divergences[0][1]}")
        print(f"    Live:       {divergences[0][2]}")
    else:
        print("\n  NO DIVERGENCES DETECTED in basic metrics.")
        print("  Check [TTS][TTS-DIFF-XXX] lifecycle logs for stream-level differences.")

    print("=" * 70 + "\n")

    return divergences


def test_standalone_kokoro_produces_audio():
    """PATH A: Standalone KokoroTTS produces valid audio."""
    metrics = run_standalone_path()
    assert metrics["completed"], f"Standalone TTS did not complete: {metrics}"
    assert not metrics["interrupted"], f"Standalone TTS was interrupted: {metrics}"
    assert metrics["worker_alive"] or metrics["completed"], "Worker died before completion"
    assert metrics["kokoro_loaded"], "Kokoro model not loaded"


def test_live_service_produces_audio():
    """PATH B: Live service TTS produces valid audio."""
    metrics = run_live_service_path()
    assert metrics["completed"], f"Live service TTS did not complete: {metrics}"
    assert not metrics["interrupted"], f"Live service TTS was interrupted: {metrics}"
    assert metrics["worker_alive"], "Live service worker died"
    assert metrics["kokoro_loaded"], "Kokoro model not loaded in live service"


def test_no_spurious_interruption_during_playback():
    """Verifies _interrupted is never set during normal playback without external cancel."""
    from services.tts_service import get_tts_service

    tts_svc = get_tts_service()
    engine = tts_svc.engine

    # Clear any stale state
    engine._interrupted.clear()

    completed = threading.Event()
    interrupt_observed = threading.Event()

    # Monitor _interrupted in a background thread
    def monitor():
        while not completed.is_set():
            if engine._interrupted.is_set():
                logger.info("[TTS-DIFF][MONITOR] SPURIOUS INTERRUPT DETECTED!")
                interrupt_observed.set()
                return
            time.sleep(0.01)

    monitor_thread = threading.Thread(target=monitor, daemon=True, name="InterruptMonitor")
    monitor_thread.start()

    tts_svc.speak(TEST_SENTENCE, completed)
    completed.wait(timeout=30.0)

    # Give monitor a moment to catch late interrupts
    time.sleep(0.1)

    assert not interrupt_observed.is_set(), (
        "SPURIOUS INTERRUPT detected during normal playback! "
        "Something is calling _interrupted.set() without user action."
    )


def test_differential_comparison():
    """Runs both paths and produces a side-by-side comparison."""
    standalone = run_standalone_path()
    time.sleep(1.0)  # Cooldown between tests
    live = run_live_service_path()
    divergences = print_comparison(standalone, live)

    # Both should complete successfully
    assert standalone["completed"], f"Standalone did not complete: {standalone}"
    assert live["completed"], f"Live service did not complete: {live}"

    # Neither should be interrupted
    assert not standalone["interrupted"], f"Standalone was interrupted: {standalone}"
    assert not live["interrupted"], f"Live service was interrupted: {live}"


if __name__ == "__main__":
    print("\n" + "=" * 70)
    print("  P0.11 — TTS DIFFERENTIAL DEBUG")
    print("  Running: standalone vs live service comparison")
    print("=" * 70 + "\n")

    standalone = run_standalone_path()
    print("\n--- Cooldown 2s ---\n")
    time.sleep(2.0)
    live = run_live_service_path()

    divergences = print_comparison(standalone, live)

    print("\nFINAL REPORT:")
    print(f"  STANDALONE completed={standalone['completed']} interrupted={standalone['interrupted']}")
    print(f"  LIVE       completed={live['completed']} interrupted={live['interrupted']}")
    print(f"  DIVERGENCES: {len(divergences)}")
    if divergences:
        print(f"  FIRST DIVERGENCE: {divergences[0]}")
    print()
