"""
Production Streaming STT Engine for Sam Voice Runtime.

Wraps Faster-Whisper with controlled incremental buffering, progressive partial hypotheses,
and deduplicated final transcript generation.

Governing Contracts:
1. PARTIAL_TRANSCRIPT is informational only -> internal voice runtime / UI telemetry only.
2. FINAL_TRANSCRIPT is the only event permitted to cross the UnifiedInputPipeline boundary.
3. Cancellation token discards pending audio and aborts transcription without emitting events.
4. No direct tool calling, LLM inference, or task scheduling.
"""

from __future__ import annotations

import time
import uuid
import threading
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Callable
import numpy as np

from logs.logger import logger


class StreamingSTTEvent(str, Enum):
    """Event types emitted by the streaming STT layer."""
    PARTIAL_TRANSCRIPT = "PARTIAL_TRANSCRIPT"
    FINAL_TRANSCRIPT = "FINAL_TRANSCRIPT"
    STT_ERROR = "STT_ERROR"


@dataclass
class TranscriptEvent:
    """Structured event for partial and final transcription results."""
    event_type: StreamingSTTEvent
    text: str
    is_final: bool = False
    confidence: str = "HIGH"
    session_id: str = ""
    turn_id: str = ""
    timestamp: float = field(default_factory=time.time)
    duration_sec: float = 0.0
    latency_sec: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)


class StreamingSTTEngine:
    """
    Production-grade streaming Speech-to-Text abstraction.
    Buffers incremental audio chunks and produces progressive partial transcripts
    during active speech, followed by an authoritative final transcript on flush.
    """

    def __init__(
        self,
        stt_backend: Optional[Any] = None,
        sample_rate: int = 16000,
        partial_interval_samples: int = 12800,  # Run partial every ~800ms of active speech (avoids <0.5s NPU thrash)
        min_partial_samples: Optional[int] = None,  # Defaults to partial_interval_samples (>=800ms on default)
        max_buffer_seconds: float = 30.0,
        adaptive: bool = False,
        on_partial: Optional[Callable[[TranscriptEvent], None]] = None,
        on_final: Optional[Callable[[TranscriptEvent], None]] = None,
    ):
        self.sample_rate = sample_rate
        self.partial_interval_samples = partial_interval_samples
        self.min_partial_samples = max(0, int(partial_interval_samples if min_partial_samples is None else min_partial_samples))
        self.max_buffer_samples = max(sample_rate, int(sample_rate * max_buffer_seconds))
        self.adaptive = bool(adaptive)
        self.on_partial = on_partial
        self.on_final = on_final

        self._stt_backend = stt_backend
        self._buffer: List[np.ndarray] = []
        self._total_samples = 0
        self._last_partial_sample_count = 0
        self._last_partial_infer_sec = 0.0
        self._is_active = False
        self._lock = threading.RLock()
        self._cancellation_token = threading.Event()
        self._session_id: str = ""
        self._turn_id: str = ""
        self._final_emitted = False
        self._last_partial_text = ""
        self._first_partial_time: Optional[float] = None
        self._start_time: float = 0.0
        self._stt_generation: int = 0
        self._in_flight_count: int = 0
        self._buffer_truncated: bool = False

    def _get_backend(self):
        if self._stt_backend is not None:
            return self._stt_backend
        try:
            from providers.stt.stt_provider import get_active_stt_engine
            self._stt_backend = get_active_stt_engine()
        except Exception as exc:
            logger.warning(f"[StreamingSTT] Could not resolve STT engine backend: {exc}")
        return self._stt_backend

    @property
    def in_flight_count(self) -> int:
        with self._lock:
            return self._in_flight_count

    @property
    def buffer_samples(self) -> int:
        with self._lock:
            return self._total_samples

    def start(self, session_id: str = "default_session", turn_id: Optional[str] = None) -> None:
        """Starts a new listening turn."""
        with self._lock:
            self._stt_generation += 1
            self._session_id = session_id
            self._turn_id = turn_id or f"turn_{uuid.uuid4().hex[:8]}"
            self._buffer.clear()
            self._total_samples = 0
            self._last_partial_sample_count = 0
            self._last_partial_infer_sec = 0.0
            self._is_active = True
            self._final_emitted = False
            self._last_partial_text = ""
            self._first_partial_time = None
            self._start_time = time.perf_counter()
            self._buffer_truncated = False
            self._cancellation_token = threading.Event()
            logger.debug(
                f"[StreamingSTT] Started turn session_id={self._session_id} turn_id={self._turn_id} "
                f"gen={self._stt_generation}"
            )

    def stop(self) -> None:
        """Stops active recording."""
        with self._lock:
            self._is_active = False
            logger.debug(f"[StreamingSTT] Stopped turn turn_id={self._turn_id}")

    def feed_audio(self, audio_chunk: np.ndarray, is_speech: bool = True) -> Optional[TranscriptEvent]:
        """
        Feeds an incremental chunk of 16kHz float32 audio.
        Enforces bounded buffering and runs partial inference outside self._lock
        so cancel()/reset() never block behind model decoding.
        """
        if audio_chunk is None or len(audio_chunk) == 0:
            return None

        should_partial = False
        with self._lock:
            if not self._is_active or self._cancellation_token.is_set():
                return None

            chunk_copy = audio_chunk.copy()
            self._buffer.append(chunk_copy)
            self._total_samples += len(chunk_copy)

            # Enforce strict bounded STT buffer cap while tracking truncation
            while self._total_samples > self.max_buffer_samples and len(self._buffer) > 1:
                removed = self._buffer.pop(0)
                self._total_samples -= len(removed)
                self._buffer_truncated = True

            # Check if progressive partial should be computed (skip if a partial is already in flight or below min speech duration)
            samples_since_last_partial = self._total_samples - self._last_partial_sample_count
            req_interval = self.partial_interval_samples
            req_min = self.min_partial_samples
            if self.adaptive:
                req_min = max(req_min, int(self.sample_rate * 1.0))
                req_interval = max(
                    self.partial_interval_samples,
                    int(self.sample_rate * 1.5),
                    int(round(self._last_partial_infer_sec * 2.0 * self.sample_rate)),
                )
            if (
                is_speech
                and self._total_samples >= req_min
                and samples_since_last_partial >= req_interval
                and self._in_flight_count == 0
            ):
                self._last_partial_sample_count = self._total_samples
                should_partial = True

        if should_partial:
            return self._compute_partial()

        return None

    def _compute_partial(self) -> Optional[TranscriptEvent]:
        """Computes progressive partial transcript on snapshot outside self._lock."""
        with self._lock:
            if (
                not self._is_active
                or not self._buffer
                or self._final_emitted
                or self._cancellation_token.is_set()
            ):
                return None
            full_audio = np.concatenate(self._buffer)
            expected_gen = self._stt_generation
            expected_turn_id = self._turn_id
            expected_session_id = self._session_id
            cancel_ev = self._cancellation_token
            start_time = self._start_time
            backend = self._get_backend()
            if backend is None or not hasattr(backend, "transcribe"):
                return None
            self._in_flight_count += 1

        partial_text = ""
        t_infer_0 = time.perf_counter()
        try:
            # Chunked re-transcription (or native streaming if provider declares it)
            try:
                res = backend.transcribe(full_audio, cancellation_token=cancel_ev, beam_size=1)
            except TypeError:
                res = backend.transcribe(full_audio)
            if hasattr(res, "is_valid") and not res.is_valid:
                return None
            partial_text = res.text.strip() if hasattr(res, "text") else str(res).strip()
        except Exception as exc:
            logger.debug(f"[StreamingSTT] Partial transcription notice: {exc}")
            return None
        finally:
            infer_elapsed = time.perf_counter() - t_infer_0
            with self._lock:
                self._last_partial_infer_sec = infer_elapsed
                self._in_flight_count = max(0, self._in_flight_count - 1)

        event = None
        cb = None
        with self._lock:
            if (
                cancel_ev.is_set()
                or self._stt_generation != expected_gen
                or self._final_emitted
                or not self._is_active
            ):
                return None
            if partial_text and partial_text != self._last_partial_text:
                self._last_partial_text = partial_text
                now = time.perf_counter()
                if self._first_partial_time is None:
                    self._first_partial_time = now

                streaming_mode = (
                    "native_streaming"
                    if getattr(backend, "supports_native_streaming", False)
                    else "chunked_retranscription"
                )
                event = TranscriptEvent(
                    event_type=StreamingSTTEvent.PARTIAL_TRANSCRIPT,
                    text=partial_text,
                    is_final=False,
                    confidence="MEDIUM",
                    session_id=expected_session_id,
                    turn_id=expected_turn_id,
                    duration_sec=len(full_audio) / float(self.sample_rate),
                    latency_sec=now - start_time,
                    metadata={
                        "stt_generation": expected_gen,
                        "streaming_mode": streaming_mode,
                        "buffer_truncated": self._buffer_truncated,
                    },
                )
                cb = self.on_partial

        if event is not None and cb is not None:
            cb(event)
        return event

    def flush(self) -> Optional[TranscriptEvent]:
        """
        Finalizes the turn, produces the authoritative FINAL_TRANSCRIPT exactly once,
        and prevents duplicate final events for the same turn.
        Runs inference outside self._lock and discards stale/cancelled completions.
        """
        with self._lock:
            if self._final_emitted:
                logger.debug(f"[StreamingSTT] Turn {self._turn_id} already finalized. Duplicate flush ignored.")
                return None

            if self._cancellation_token.is_set() or not self._buffer:
                self._final_emitted = True
                self._is_active = False
                return None

            full_audio = np.concatenate(self._buffer)
            expected_gen = self._stt_generation
            expected_turn_id = self._turn_id
            expected_session_id = self._session_id
            cancel_ev = self._cancellation_token
            start_time = self._start_time
            buffer_truncated = self._buffer_truncated
            fallback_text = self._last_partial_text
            backend = self._get_backend()

            self._is_active = False
            self._final_emitted = True
            self._buffer.clear()
            self._total_samples = 0
            self._in_flight_count += 1

        final_text = ""
        confidence = "HIGH"
        t0 = time.perf_counter()
        streaming_mode = "fallback_batch"
        try:
            if backend is not None and hasattr(backend, "transcribe"):
                streaming_mode = (
                    "native_streaming"
                    if getattr(backend, "supports_native_streaming", False)
                    else "chunked_retranscription"
                )
                res = backend.transcribe(full_audio, cancellation_token=cancel_ev)
                if cancel_ev.is_set() or self._stt_generation != expected_gen:
                    logger.info(f"[StreamingSTT] Discarding cancelled/stale final result for turn={expected_turn_id}")
                    return None
                if hasattr(res, "is_valid") and not res.is_valid:
                    logger.info(
                        f"[StreamingSTT] Final transcript rejected: status={getattr(res, 'status', 'UNKNOWN')} "
                        f"reason={getattr(res, 'rejection_reason', 'REJECTED')}"
                    )
                    final_text = ""
                else:
                    final_text = res.text.strip() if hasattr(res, "text") else str(res).strip()
                confidence = getattr(res, "confidence", "HIGH")
            else:
                final_text = fallback_text
        except Exception as exc:
            logger.error(f"[StreamingSTT] Final transcription error: {exc}", exc_info=True)
            return None
        finally:
            with self._lock:
                self._in_flight_count = max(0, self._in_flight_count - 1)

        if cancel_ev.is_set() or self._stt_generation != expected_gen:
            return None

        inf_latency = time.perf_counter() - t0
        total_turn_latency = time.perf_counter() - start_time

        event = TranscriptEvent(
            event_type=StreamingSTTEvent.FINAL_TRANSCRIPT,
            text=final_text,
            is_final=True,
            confidence=confidence,
            session_id=expected_session_id,
            turn_id=expected_turn_id,
            duration_sec=len(full_audio) / float(self.sample_rate),
            latency_sec=total_turn_latency,
            metadata={
                "inference_latency_sec": inf_latency,
                "stt_generation": expected_gen,
                "streaming_mode": streaming_mode,
                "buffer_truncated": buffer_truncated,
            },
        )

        logger.info(
            f"[STREAMING_STT][FINAL] session_id={expected_session_id} turn_id={expected_turn_id} "
            f"text=\"{final_text}\" confidence={confidence} audio_dur={event.duration_sec:.2f}s "
            f"latency={total_turn_latency:.2f}s mode={streaming_mode}"
        )

        if self.on_final:
            self.on_final(event)

        return event

    def reset(self) -> None:
        """Resets streaming STT engine state cleanly."""
        with self._lock:
            self._stt_generation += 1
            self._is_active = False
            self._buffer.clear()
            self._total_samples = 0
            self._last_partial_sample_count = 0
            self._final_emitted = False
            self._last_partial_text = ""
            self._first_partial_time = None
            self._buffer_truncated = False
            self._cancellation_token.set()
            self._cancellation_token = threading.Event()
            logger.debug("[StreamingSTT] Engine reset cleanly.")

    def cancel(self) -> None:
        """Cancels current turn immediately and discards buffered audio."""
        with self._lock:
            self._stt_generation += 1
            self._cancellation_token.set()
            self._is_active = False
            self._buffer.clear()
            self._total_samples = 0
            self._final_emitted = True  # Prevent late finalization
            logger.debug(f"[StreamingSTT] Turn {self._turn_id} cancelled (gen={self._stt_generation}).")
