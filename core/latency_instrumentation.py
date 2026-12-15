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

from collections import OrderedDict
import threading
import time
from typing import Any, Dict, Optional

from logs.logger import logger


_lock = threading.Lock()
_MAX_TRACKED_REQUESTS = 256
_marks: "OrderedDict[str, Dict[str, float]]" = OrderedDict()
_audio_to_request: "OrderedDict[str, str]" = OrderedDict()


def mark(request_id: Optional[str], stage: str, timestamp: Optional[float] = None) -> None:
    if not request_id:
        return
    value = timestamp if timestamp is not None else time.perf_counter()
    with _lock:
        stages = _marks.get(request_id)
        if stages is None:
            stages = {}
            _marks[request_id] = stages
        else:
            _marks.move_to_end(request_id)
            if stage == "TTS_REQUEST_START":
                for downstream in ("TTS_SYNTHESIS_START", "TTS_FIRST_AUDIO_READY", "TTS_STARTED", "AUDIO_PLAYBACK_START"):
                    stages.pop(downstream, None)
        stages[stage] = float(value)
        while len(_marks) > _MAX_TRACKED_REQUESTS:
            _marks.popitem(last=False)
    logger.info(f"[LATENCY][{request_id}][{stage}] monotonic={value:.9f}")
    _log_metrics(request_id)


def mark_unavailable(request_id: Optional[str], stage: str, reason: str) -> None:
    if request_id:
        logger.info(f"[LATENCY][{request_id}][{stage}] unavailable reason={reason}")


def bind_audio(audio_test_id: Optional[str], request_id: Optional[str]) -> None:
    if audio_test_id and request_id:
        with _lock:
            _audio_to_request[audio_test_id] = request_id
            _audio_to_request.move_to_end(audio_test_id)
            while len(_audio_to_request) > _MAX_TRACKED_REQUESTS:
                _audio_to_request.popitem(last=False)


def mark_audio(audio_test_id: Optional[str], stage: str) -> None:
    with _lock:
        request_id = _audio_to_request.get(audio_test_id or "")
    mark(request_id, stage)


def get_stage_summary(request_id: str) -> Dict[str, Any]:
    """Returns monotonic timestamps and derived stage durations in ms (single-process clock only)."""
    with _lock:
        stages = dict(_marks.get(request_id, {}))
    pairs = {
        "stt_latency_ms": ("VOICE_CAPTURE_END", "STT_FINAL"),
        "stt_partial_latency_ms": ("SPEECH_ONSET", "STT_FIRST_PARTIAL"),
        "endpoint_to_final_ms": ("SPEECH_ENDPOINT", "STT_FINAL"),
        "router_latency_ms": ("STT_FINAL", "ROUTER"),
        "model_ttft_ms": ("MODEL_REQUEST_START", "MODEL_FIRST_TOKEN"),
        "model_total_ms": ("MODEL_REQUEST_START", "MODEL_COMPLETE"),
        "tts_synth_latency_ms": ("TTS_REQUEST_START", "TTS_FIRST_AUDIO_READY"),
        "audio_start_latency_ms": ("TTS_REQUEST_START", "AUDIO_PLAYBACK_START"),
        "end_of_speech_to_first_audio_ms": ("VOICE_CAPTURE_END", "AUDIO_PLAYBACK_START"),
        "barge_in_stop_ms": ("BARGE_IN_DETECTED", "PLAYBACK_STOPPED"),
    }
    derived: Dict[str, float] = {}
    for metric_name, (start_s, end_s) in pairs.items():
        if start_s in stages and end_s in stages:
            derived[metric_name] = round(max(0.0, (stages[end_s] - stages[start_s]) * 1000.0), 3)
    return {
        "request_id": request_id,
        "stages": stages,
        "metrics_ms": derived,
    }


def clear_metrics() -> None:
    with _lock:
        _marks.clear()
        _audio_to_request.clear()


def _log_metrics(request_id: str) -> None:
    with _lock:
        stages = dict(_marks.get(request_id, {}))
    pairs = {
        # Voice path latencies
        "STT_LATENCY": ("VOICE_CAPTURE_END", "STT_FINAL"),
        "STT_PARTIAL_LATENCY": ("SPEECH_ONSET", "STT_FIRST_PARTIAL"),
        "ENDPOINT_TO_FINAL_LATENCY": ("SPEECH_ENDPOINT", "STT_FINAL"),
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
        "BARGE_IN_STOP_LATENCY": ("BARGE_IN_DETECTED", "PLAYBACK_STOPPED"),
        # End-to-end
        "END_OF_SPEECH_TO_FIRST_AUDIO": ("VOICE_CAPTURE_END", "AUDIO_PLAYBACK_START"),
        "INPUT_TO_ACTION": ("ROUTER", "ACTION_STARTED"),
        "INPUT_TO_RESPONSE": ("ROUTER", "TTS_STARTED"),
    }
    values = []
    for name, (start, end) in pairs.items():
        if start in stages and end in stages:
            delta_ms = (stages[end] - stages[start]) * 1000.0
            if delta_ms >= 0.0:
                values.append(f"{name}={delta_ms:.1f}ms")
    if values:
        logger.info(f"[LATENCY][{request_id}][METRICS] " + " ".join(values))
