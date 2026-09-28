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
        partial_interval_samples: int = 4800,  # Run partial every ~300ms of active speech
        on_partial: Optional[Callable[[TranscriptEvent], None]] = None,
        on_final: Optional[Callable[[TranscriptEvent], None]] = None,
    ):
        self.sample_rate = sample_rate
        self.partial_interval_samples = partial_interval_samples
        self.on_partial = on_partial
        self.on_final = on_final

        self._stt_backend = stt_backend
        self._buffer: List[np.ndarray] = []
        self._total_samples = 0
        self._last_partial_sample_count = 0
        self._is_active = False
        self._lock = threading.RLock()
        self._cancellation_token = threading.Event()
        self._session_id: str = ""
        self._turn_id: str = ""
        self._final_emitted = False
        self._last_partial_text = ""
        self._first_partial_time: Optional[float] = None
        self._start_time: float = 0.0

    def _get_backend(self):
        if self._stt_backend is not None:
            return self._stt_backend
        try:
            from providers.stt.stt_provider import get_active_stt_engine
            self._stt_backend = get_active_stt_engine()
        except Exception as exc:
            logger.warning(f"[StreamingSTT] Could not resolve STT engine backend: {exc}")
        return self._stt_backend

    def start(self, session_id: str = "default_session", turn_id: Optional[str] = None) -> None:
        """Starts a new listening turn."""
        with self._lock:
            self._session_id = session_id
            self._turn_id = turn_id or f"turn_{uuid.uuid4().hex[:8]}"
            self._buffer.clear()
            self._total_samples = 0
            self._last_partial_sample_count = 0
            self._is_active = True
            self._final_emitted = False
            self._last_partial_text = ""
            self._first_partial_time = None
            self._start_time = time.perf_counter()
            self._cancellation_token.clear()
            logger.debug(f"[StreamingSTT] Started turn session_id={self._session_id} turn_id={self._turn_id}")

    def stop(self) -> None:
        """Stops active recording."""
        with self._lock:
            self._is_active = False
            logger.debug(f"[StreamingSTT] Stopped turn turn_id={self._turn_id}")

    def feed_audio(self, audio_chunk: np.ndarray, is_speech: bool = True) -> Optional[TranscriptEvent]:
        """
        Feeds an incremental chunk of 16kHz float32 audio.
        Emits PARTIAL_TRANSCRIPT if sufficient audio has accumulated during speech.
        """
        if audio_chunk is None or len(audio_chunk) == 0:
            return None

        with self._lock:
            if not self._is_active or self._cancellation_token.is_set():
                return None

            self._buffer.append(audio_chunk.copy())
            self._total_samples += len(audio_chunk)

            # Check if progressive partial should be computed
            samples_since_last_partial = self._total_samples - self._last_partial_sample_count
            if is_speech and samples_since_last_partial >= self.partial_interval_samples:
                self._last_partial_sample_count = self._total_samples
                return self._compute_partial()

        return None

    def _compute_partial(self) -> Optional[TranscriptEvent]:
        """Computes partial transcript on current buffer."""
        if not self._buffer or self._cancellation_token.is_set():
            return None

        full_audio = np.concatenate(self._buffer)
        backend = self._get_backend()
        partial_text = ""

        if backend is not None and hasattr(backend, "transcribe"):
            try:
                # Fast decoding with beam_size=1 for partial hypothesis
                res = backend.transcribe(full_audio, cancellation_token=self._cancellation_token, beam_size=1)
                if hasattr(res, "is_valid") and not res.is_valid:
                    return None
                partial_text = res.text.strip() if hasattr(res, "text") else str(res).strip()
            except Exception as exc:
                logger.debug(f"[StreamingSTT] Partial transcription notice: {exc}")
                return None
        else:
            partial_text = self._last_partial_text

        if partial_text and partial_text != self._last_partial_text:
            self._last_partial_text = partial_text
            now = time.perf_counter()
            if self._first_partial_time is None:
                self._first_partial_time = now

            event = TranscriptEvent(
                event_type=StreamingSTTEvent.PARTIAL_TRANSCRIPT,
                text=partial_text,
                is_final=False,
                confidence="MEDIUM",
                session_id=self._session_id,
                turn_id=self._turn_id,
                duration_sec=len(full_audio) / float(self.sample_rate),
                latency_sec=now - self._start_time,
            )
            if self.on_partial:
                self.on_partial(event)
            return event

        return None

    def flush(self) -> Optional[TranscriptEvent]:
        """
        Finalizes the turn, produces the authoritative FINAL_TRANSCRIPT exactly once,
        and prevents duplicate final events for the same turn.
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
            self._is_active = False
            self._final_emitted = True

            backend = self._get_backend()
            final_text = ""
            confidence = "HIGH"
            t0 = time.perf_counter()

            if backend is not None and hasattr(backend, "transcribe"):
                try:
                    res = backend.transcribe(full_audio, cancellation_token=self._cancellation_token)
                    if hasattr(res, "is_valid") and not res.is_valid:
                        logger.info(
                            f"[StreamingSTT] Final transcript rejected: status={getattr(res, 'status', 'UNKNOWN')} "
                            f"reason={getattr(res, 'rejection_reason', 'REJECTED')}"
                        )
                        final_text = ""
                    else:
                        final_text = res.text.strip() if hasattr(res, "text") else str(res).strip()
                    confidence = getattr(res, "confidence", "HIGH")
                except Exception as exc:
                    logger.error(f"[StreamingSTT] Final transcription error: {exc}", exc_info=True)
                    return None
            else:
                final_text = self._last_partial_text

            inf_latency = time.perf_counter() - t0
            total_turn_latency = time.perf_counter() - self._start_time

            event = TranscriptEvent(
                event_type=StreamingSTTEvent.FINAL_TRANSCRIPT,
                text=final_text,
                is_final=True,
                confidence=confidence,
                session_id=self._session_id,
                turn_id=self._turn_id,
                duration_sec=len(full_audio) / float(self.sample_rate),
                latency_sec=total_turn_latency,
                metadata={"inference_latency_sec": inf_latency},
            )

            logger.info(
                f"[STREAMING_STT][FINAL] session_id={self._session_id} turn_id={self._turn_id} "
                f"text=\"{final_text}\" confidence={confidence} audio_dur={event.duration_sec:.2f}s "
                f"latency={total_turn_latency:.2f}s"
            )

            if self.on_final:
                self.on_final(event)

            return event

    def reset(self) -> None:
        """Resets streaming STT engine state cleanly."""
        with self._lock:
            self._is_active = False
            self._buffer.clear()
            self._total_samples = 0
            self._last_partial_sample_count = 0
            self._final_emitted = False
            self._last_partial_text = ""
            self._first_partial_time = None
            self._cancellation_token.clear()
            logger.debug("[StreamingSTT] Engine reset cleanly.")

    def cancel(self) -> None:
        """Cancels current turn immediately and discards buffered audio."""
        with self._lock:
            self._cancellation_token.set()
            self._is_active = False
            self._buffer.clear()
            self._final_emitted = True  # Prevent late finalization
            logger.debug(f"[StreamingSTT] Turn {self._turn_id} cancelled.")
