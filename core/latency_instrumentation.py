"""Request-scoped latency timestamps for P0.25 diagnostics."""

from __future__ import annotations

import threading
import time
from typing import Dict, Optional

from logs.logger import logger


_lock = threading.Lock()
_marks: Dict[str, Dict[str, float]] = {}
_audio_to_request: Dict[str, str] = {}


def mark(request_id: Optional[str], stage: str, timestamp: Optional[float] = None) -> None:
    if not request_id:
        return
    value = timestamp if timestamp is not None else time.perf_counter()
    with _lock:
        stages = _marks.setdefault(request_id, {})
        stages[stage] = value
    logger.info(f"[LATENCY][{request_id}][{stage}] monotonic={value:.9f}")
    _log_metrics(request_id)


def mark_unavailable(request_id: Optional[str], stage: str, reason: str) -> None:
    if request_id:
        logger.info(f"[LATENCY][{request_id}][{stage}] unavailable reason={reason}")


def bind_audio(audio_test_id: Optional[str], request_id: Optional[str]) -> None:
    if audio_test_id and request_id:
        with _lock:
            _audio_to_request[audio_test_id] = request_id


def mark_audio(audio_test_id: Optional[str], stage: str) -> None:
    with _lock:
        request_id = _audio_to_request.get(audio_test_id or "")
    mark(request_id, stage)


def _log_metrics(request_id: str) -> None:
    with _lock:
        stages = dict(_marks.get(request_id, {}))
    pairs = {
        "STT_LATENCY": ("VOICE_CAPTURE_END", "STT_FINAL"),
        "INTENT_LATENCY": ("VOICE_CAPTURE_END", "INTENT_CLASSIFIED"),
        "MODEL_TTFT": ("MODEL_REQUEST_START", "MODEL_FIRST_TOKEN"),
        "MODEL_TOTAL": ("MODEL_REQUEST_START", "MODEL_COMPLETE"),
        "TTS_LATENCY": ("TTS_REQUEST_START", "TTS_FIRST_AUDIO_READY"),
        "AUDIO_START_LATENCY": ("TTS_REQUEST_START", "AUDIO_PLAYBACK_START"),
        "END_OF_SPEECH_TO_FIRST_AUDIO": ("VOICE_CAPTURE_END", "AUDIO_PLAYBACK_START"),
    }
    values = []
    for name, (start, end) in pairs.items():
        if start in stages and end in stages:
            values.append(f"{name}={(stages[end] - stages[start]) * 1000:.1f}ms")
    if values:
        logger.info(f"[LATENCY][{request_id}][METRICS] " + " ".join(values))