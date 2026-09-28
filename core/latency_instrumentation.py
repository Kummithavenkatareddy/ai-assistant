"""Request-scoped latency timestamps for P0.25 diagnostics.

Stage markers used across the pipeline:
  VOICE_CAPTURE_END       — end of voice audio capture
  STT_FINAL               — STT transcript finalized
  ROUTER                  — Orchestrator.process_turn() return
  TASK_CREATED            — TaskScheduler.create_task() return
  SCHEDULER_QUEUED        — task enqueued for worker pick-up
  EXECUTION_STARTED       — GoalExecutor thread dispatched
  ACTION_STARTED          — first action execution begins
  ACTION_COMPLETED        — last action execution finished
  VERIFY_STARTED          — verification begins
  VERIFY_COMPLETED        — verification finished
  RESPONSE_STARTED        — response generation begins
  MODEL_REQUEST_START     — LLM prompt sent
  MODEL_FIRST_TOKEN       — first LLM token received
  MODEL_COMPLETE          — full LLM response received
  TTS_REQUEST_START       — TTS generation starts
  TTS_FIRST_AUDIO_READY   — first TTS audio chunk ready
  TTS_STARTED             — TTS playback begins
  AUDIO_PLAYBACK_START    — audio starts playing to user
"""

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
        # Voice path latencies
        "STT_LATENCY": ("VOICE_CAPTURE_END", "STT_FINAL"),
        "INTENT_LATENCY": ("VOICE_CAPTURE_END", "INTENT_CLASSIFIED"),
        # Routing and scheduling
        "ROUTER_LATENCY": ("STT_FINAL", "ROUTER"),
        "TASK_CREATE_LATENCY": ("ROUTER", "TASK_CREATED"),
        "SCHEDULER_QUEUE_LATENCY": ("TASK_CREATED", "EXECUTION_STARTED"),
        # Execution
        "ACTION_LATENCY": ("ACTION_STARTED", "ACTION_COMPLETED"),
        "VERIFY_LATENCY": ("VERIFY_STARTED", "VERIFY_COMPLETED"),
        "RESPONSE_LATENCY": ("RESPONSE_STARTED", "TTS_STARTED"),
        # LLM
        "MODEL_TTFT": ("MODEL_REQUEST_START", "MODEL_FIRST_TOKEN"),
        "MODEL_TOTAL": ("MODEL_REQUEST_START", "MODEL_COMPLETE"),
        # Audio
        "TTS_LATENCY": ("TTS_REQUEST_START", "TTS_FIRST_AUDIO_READY"),
        "AUDIO_START_LATENCY": ("TTS_REQUEST_START", "AUDIO_PLAYBACK_START"),
        # End-to-end
        "END_OF_SPEECH_TO_FIRST_AUDIO": ("VOICE_CAPTURE_END", "AUDIO_PLAYBACK_START"),
        "INPUT_TO_ACTION": ("ROUTER", "ACTION_STARTED"),
        "INPUT_TO_RESPONSE": ("ROUTER", "TTS_STARTED"),
    }
    values = []
    for name, (start, end) in pairs.items():
        if start in stages and end in stages:
            values.append(f"{name}={(stages[end] - stages[start]) * 1000:.1f}ms")
    if values:
        logger.info(f"[LATENCY][{request_id}][METRICS] " + " ".join(values))