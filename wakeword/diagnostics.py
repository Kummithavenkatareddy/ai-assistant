"""
Wake word detection diagnostics.

Accumulates counters and timing data for neural model predictions,
keyword fallback checks, and audio stream health. Exposes a
structured report via get_report() for the /health endpoint.
"""

import threading
import time
from typing import Optional

from logs.logger import logger


class WakeWordDiagnostics:
    """Thread-safe diagnostic accumulator for wake word detection."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._start_time = time.time()

        # Neural model counters
        self.neural_checks_total: int = 0
        self.neural_detections: int = 0
        self.neural_near_misses: int = 0  # score > 0.3 but < threshold

        # Keyword fallback counters
        self.fallback_checks_total: int = 0
        self.fallback_detections: int = 0
        self.fallback_errors: int = 0

        # Audio stream health
        self.audio_frames_total: int = 0
        self.audio_silent_frames: int = 0  # peak amplitude < 0.001

        # Detection latency tracking
        self._last_detection_latency_ms: float = 0.0
        self._detection_latencies: list[float] = []  # last 50

    def record_neural_check(self, model_name: str, score: float, threshold: float) -> None:
        """Record a single neural model prediction."""
        with self._lock:
            self.neural_checks_total += 1
            if score >= threshold:
                self.neural_detections += 1
            elif score >= 0.3:
                self.neural_near_misses += 1
        logger.debug(
            f"[WakeWordDiag] Neural check: model={model_name}, "
            f"score={score:.4f}, threshold={threshold}, "
            f"result={'DETECT' if score >= threshold else ('NEAR_MISS' if score >= 0.3 else 'BELOW')}"
        )

    def record_fallback_check(self, transcript: Optional[str], matched: Optional[str], error: Optional[str] = None) -> None:
        """Record a keyword fallback transcription attempt."""
        with self._lock:
            self.fallback_checks_total += 1
            if error:
                self.fallback_errors += 1
            elif matched:
                self.fallback_detections += 1
        logger.debug(
            f"[WakeWordDiag] Fallback check: transcript={transcript!r}, "
            f"matched={matched!r}, error={error!r}"
        )

    def record_audio_frame(self, peak_amplitude: float) -> None:
        """Record an audio frame's peak amplitude."""
        with self._lock:
            self.audio_frames_total += 1
            if peak_amplitude < 0.001:
                self.audio_silent_frames += 1

    def record_detection_latency(self, latency_ms: float) -> None:
        """Record the latency from audio chunk to detection event."""
        with self._lock:
            self._last_detection_latency_ms = latency_ms
            self._detection_latencies.append(latency_ms)
            if len(self._detection_latencies) > 50:
                self._detection_latencies.pop(0)

    def get_report(self) -> dict:
        """Return a structured diagnostic report."""
        with self._lock:
            uptime_sec = time.time() - self._start_time
            silent_pct = (
                (self.audio_silent_frames / self.audio_frames_total * 100)
                if self.audio_frames_total > 0 else 0.0
            )
            avg_latency = (
                sum(self._detection_latencies) / len(self._detection_latencies)
                if self._detection_latencies else 0.0
            )
            return {
                "uptime_sec": round(uptime_sec, 1),
                "neural": {
                    "checks_total": self.neural_checks_total,
                    "detections": self.neural_detections,
                    "near_misses": self.neural_near_misses,
                    "detection_rate": (
                        round(self.neural_detections / self.neural_checks_total * 100, 2)
                        if self.neural_checks_total > 0 else 0.0
                    ),
                },
                "fallback": {
                    "checks_total": self.fallback_checks_total,
                    "detections": self.fallback_detections,
                    "errors": self.fallback_errors,
                    "error_rate": (
                        round(self.fallback_errors / self.fallback_checks_total * 100, 2)
                        if self.fallback_checks_total > 0 else 0.0
                    ),
                },
                "audio": {
                    "frames_total": self.audio_frames_total,
                    "silent_frames": self.audio_silent_frames,
                    "silent_pct": round(silent_pct, 1),
                },
                "latency": {
                    "last_ms": round(self._last_detection_latency_ms, 1),
                    "avg_ms": round(avg_latency, 1),
                },
            }


# Module-level singleton
_diagnostics: Optional[WakeWordDiagnostics] = None


def get_diagnostics() -> WakeWordDiagnostics:
    """Return the shared WakeWordDiagnostics instance."""
    global _diagnostics
    if _diagnostics is None:
        _diagnostics = WakeWordDiagnostics()
    return _diagnostics
