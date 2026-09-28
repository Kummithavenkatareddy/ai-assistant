"""
Isolated Streaming STT & Conversational Voice Session Prototype for Sam (Phase 8A).

Governing Invariants:
1. PARTIAL_TRANSCRIPT is informational only -> NEVER forwarded to UnifiedInputPipeline or Agent.
2. FINAL_TRANSCRIPT is the ONLY event permitted to enter the agent boundary.
3. Passive audio is blocked by strict wake gating ("hey sam") before entering active listening.
4. TurnManager strictly coordinates speech boundaries and VAD without executing commands.
5. The prototype does NOT directly call tools, LLMs, DeterministicScheduler, or Coordinator.
"""

import time
import uuid
import threading
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Callable
import numpy as np

from logs.logger import logger
from services.wakeword.engine import is_confirmed_wake_phrase, is_hey_sam_match


class VoiceSessionState(str, Enum):
    """Voice session lifecycle states."""
    IDLE = "IDLE"
    WAITING_FOR_WAKE = "WAITING_FOR_WAKE"
    WAKE_CONFIRMED = "WAKE_CONFIRMED"
    LISTENING = "LISTENING"
    TRANSCRIBING = "TRANSCRIBING"
    TURN_COMPLETE = "TURN_COMPLETE"
    PROCESSING = "PROCESSING"
    SPEAKING = "SPEAKING"
    INTERRUPTED = "INTERRUPTED"
    CANCELLING = "CANCELLING"
    ERROR = "ERROR"


class StreamingSTTEvent(str, Enum):
    """Events emitted by the Streaming STT layer."""
    PARTIAL_TRANSCRIPT = "PARTIAL_TRANSCRIPT"
    FINAL_TRANSCRIPT = "FINAL_TRANSCRIPT"
    STT_ERROR = "STT_ERROR"
    STATE_CHANGED = "STATE_CHANGED"


@dataclass
class TranscriptEvent:
    """Structured event for partial and final transcription results."""
    event_type: StreamingSTTEvent
    text: str
    is_final: bool = False
    confidence: str = "HIGH"
    turn_id: str = ""
    timestamp: float = field(default_factory=time.time)
    duration_sec: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)


class StreamingSTTEngine:
    """
    Streaming Speech-to-Text abstraction supporting incremental chunk feeding,
    progressive partial transcription, cancellation, and deduplicated turn finalization.
    """

    def __init__(
        self,
        stt_engine: Optional[Any] = None,
        sample_rate: int = 16000,
        partial_interval_samples: int = 4800,  # Run partial every ~300ms of audio
        on_partial: Optional[Callable[[TranscriptEvent], None]] = None,
        on_final: Optional[Callable[[TranscriptEvent], None]] = None,
    ):
        self.sample_rate = sample_rate
        self.partial_interval_samples = partial_interval_samples
        self.on_partial = on_partial
        self.on_final = on_final

        self._stt_engine = stt_engine
        self._buffer: List[np.ndarray] = []
        self._total_samples = 0
        self._last_partial_sample_count = 0
        self._is_active = False
        self._lock = threading.RLock()
        self._cancellation_token = threading.Event()
        self._turn_id: str = ""
        self._final_emitted = False
        self._last_partial_text = ""

    def _get_stt_backend(self):
        if self._stt_engine is not None:
            return self._stt_engine
        try:
            from providers.stt.stt_provider import get_active_stt_engine
            self._stt_engine = get_active_stt_engine()
        except Exception as exc:
            logger.warning(f"[StreamingSTT] Could not load production STT engine: {exc}")
        return self._stt_engine

    def start(self, turn_id: Optional[str] = None) -> None:
        """Starts a new listening turn."""
        with self._lock:
            self._turn_id = turn_id or f"turn_{uuid.uuid4().hex[:8]}"
            self._buffer.clear()
            self._total_samples = 0
            self._last_partial_sample_count = 0
            self._is_active = True
            self._final_emitted = False
            self._last_partial_text = ""
            self._cancellation_token.clear()
            logger.debug(f"[StreamingSTT] Started turn {self._turn_id}")

    def stop(self) -> None:
        """Stops active recording."""
        with self._lock:
            self._is_active = False
            logger.debug(f"[StreamingSTT] Stopped turn {self._turn_id}")

    def feed_audio(self, audio_chunk: np.ndarray, is_speech: bool = True) -> Optional[TranscriptEvent]:
        """
        Feeds an incremental chunk of 16kHz float32 audio.
        Emits PARTIAL_TRANSCRIPT if sufficient audio has accumulated.
        """
        if audio_chunk is None or len(audio_chunk) == 0:
            return None

        with self._lock:
            if not self._is_active or self._cancellation_token.is_set():
                return None

            self._buffer.append(audio_chunk.copy())
            self._total_samples += len(audio_chunk)

            # Check if we should compute a progressive partial transcript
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
        backend = self._get_stt_backend()
        partial_text = ""

        if backend is not None and hasattr(backend, "transcribe"):
            try:
                res = backend.transcribe(full_audio, cancellation_token=self._cancellation_token)
                partial_text = res.text.strip() if hasattr(res, "text") else str(res).strip()
            except Exception as exc:
                logger.debug(f"[StreamingSTT] Partial transcription error: {exc}")
                return None
        else:
            # Fallback for mock environments
            partial_text = self._last_partial_text

        if partial_text and partial_text != self._last_partial_text:
            self._last_partial_text = partial_text
            event = TranscriptEvent(
                event_type=StreamingSTTEvent.PARTIAL_TRANSCRIPT,
                text=partial_text,
                is_final=False,
                turn_id=self._turn_id,
                duration_sec=len(full_audio) / float(self.sample_rate),
            )
            if self.on_partial:
                self.on_partial(event)
            return event

        return None

    def flush(self, force_final: bool = True) -> Optional[TranscriptEvent]:
        """
        Finalizes the turn, produces the FINAL_TRANSCRIPT exactly once,
        and prevents duplicate final events for the same turn.
        """
        with self._lock:
            if self._final_emitted:
                logger.debug(f"[StreamingSTT] Turn {self._turn_id} already finalized. Ignoring duplicate flush.")
                return None

            if self._cancellation_token.is_set() or not self._buffer:
                self._final_emitted = True
                self._is_active = False
                return None

            full_audio = np.concatenate(self._buffer)
            self._is_active = False
            self._final_emitted = True

            backend = self._get_stt_backend()
            final_text = ""
            confidence = "HIGH"

            if backend is not None and hasattr(backend, "transcribe"):
                try:
                    res = backend.transcribe(full_audio, cancellation_token=self._cancellation_token)
                    final_text = res.text.strip() if hasattr(res, "text") else str(res).strip()
                    confidence = getattr(res, "confidence", "HIGH")
                except Exception as exc:
                    logger.error(f"[StreamingSTT] Final transcription error: {exc}")
                    return None
            else:
                final_text = self._last_partial_text or "sample command"

            event = TranscriptEvent(
                event_type=StreamingSTTEvent.FINAL_TRANSCRIPT,
                text=final_text,
                is_final=True,
                confidence=confidence,
                turn_id=self._turn_id,
                duration_sec=len(full_audio) / float(self.sample_rate),
            )

            if self.on_final:
                self.on_final(event)

            return event

    def reset(self) -> None:
        """Resets the streaming engine state cleanly."""
        with self._lock:
            self._is_active = False
            self._buffer.clear()
            self._total_samples = 0
            self._last_partial_sample_count = 0
            self._final_emitted = False
            self._last_partial_text = ""
            self._cancellation_token.clear()
            logger.debug("[StreamingSTT] Engine reset cleanly.")

    def cancel(self) -> None:
        """Cancels current turn immediately and discards buffered audio."""
        with self._lock:
            self._cancellation_token.set()
            self._is_active = False
            self._buffer.clear()
            self._final_emitted = True  # Prevent any late finalization
            logger.debug(f"[StreamingSTT] Turn {self._turn_id} cancelled.")


class TurnManager:
    """
    Coordinates speech boundary detection (VAD), manages turn lifecycle,
    and determines when an utterance is finalized without executing commands.
    """

    def __init__(
        self,
        min_silence_ms: int = 600,
        max_turn_duration_sec: float = 10.0,
        vad_detector: Optional[Any] = None,
    ):
        self.min_silence_ms = min_silence_ms
        self.max_turn_duration_sec = max_turn_duration_sec
        self.vad_detector = vad_detector

        self._is_user_speaking = False
        self._speech_start_time: Optional[float] = None
        self._last_speech_time: Optional[float] = None
        self._turn_finalized = False
        self._lock = threading.RLock()

    def start_turn(self) -> None:
        """Initializes a new conversational turn."""
        with self._lock:
            self._is_user_speaking = False
            self._speech_start_time = None
            self._last_speech_time = None
            self._turn_finalized = False

    def process_chunk(self, chunk: np.ndarray, is_speech: bool) -> str:
        """
        Processes an audio chunk and returns turn boundary status:
        - "LISTENING": Waiting for speech
        - "SPEAKING": User currently talking
        - "TURN_COMPLETE": User finished talking (silence threshold reached)
        - "TIMEOUT": Max phrase limit reached
        """
        with self._lock:
            if self._turn_finalized:
                return "ALREADY_FINALIZED"

            now = time.time()

            if is_speech:
                if not self._is_user_speaking:
                    self._is_user_speaking = True
                    self._speech_start_time = now
                    logger.debug("[TurnManager] Speech start detected.")
                self._last_speech_time = now
                return "SPEAKING"

            if self._is_user_speaking:
                # Check for silence timeout after speech
                silence_dur_ms = (now - (self._last_speech_time or now)) * 1000.0
                turn_dur_sec = now - (self._speech_start_time or now)

                if turn_dur_sec >= self.max_turn_duration_sec:
                    self._turn_finalized = True
                    logger.debug("[TurnManager] Max turn duration reached -> TURN_COMPLETE.")
                    return "TURN_COMPLETE"

                if silence_dur_ms >= self.min_silence_ms:
                    self._turn_finalized = True
                    logger.debug(f"[TurnManager] Silence threshold ({silence_dur_ms:.0f}ms >= {self.min_silence_ms}ms) -> TURN_COMPLETE.")
                    return "TURN_COMPLETE"

                return "SPEAKING"

            return "LISTENING"

    def is_speaking(self) -> bool:
        with self._lock:
            return self._is_user_speaking and not self._turn_finalized

    def is_finalized(self) -> bool:
        with self._lock:
            return self._turn_finalized

    def reset(self) -> None:
        with self._lock:
            self._is_user_speaking = False
            self._speech_start_time = None
            self._last_speech_time = None
            self._turn_finalized = False


class ContinuousVoiceSession:
    """
    Continuous Voice Session Layer Prototype.
    
    Enforces strict architectural boundaries:
    - PASSIVE state blocks unconfirmed audio.
    - Wake confirmation unlocks active listening.
    - Partial transcripts are kept internal.
    - ONLY FINAL_TRANSCRIPT enters the agent boundary.
    - Session maintains turn history, active tasks, and context metadata.
    """

    def __init__(
        self,
        session_id: Optional[str] = None,
        session_timeout_sec: float = 15.0,
        agent_input_sink: Optional[Callable[[str, Dict[str, Any]], str]] = None,
        event_sink: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        stt_backend: Optional[Any] = None,
    ):
        self.session_id = session_id or f"vsession_{uuid.uuid4().hex[:8]}"
        self.session_timeout_sec = session_timeout_sec
        self.agent_input_sink = agent_input_sink
        self.event_sink = event_sink

        self.state = VoiceSessionState.WAITING_FOR_WAKE
        self.turn_manager = TurnManager()
        self.stt = StreamingSTTEngine(
            stt_engine=stt_backend,
            on_partial=self._on_partial_transcript,
            on_final=self._on_final_transcript,
        )

        self._lock = threading.RLock()
        self.last_activity_time = time.time()
        self.turn_count = 0
        self.recent_turns: List[Dict[str, Any]] = []
        self.active_tasks: List[str] = []
        self.interrupted_tasks: List[str] = []
        self.pending_confirmations: Dict[str, Any] = []
        self.submitted_agent_commands: List[str] = []
        self.partial_events_received: List[str] = []

    def _emit_event(self, event_name: str, payload: Dict[str, Any]) -> None:
        if self.event_sink:
            try:
                self.event_sink(event_name, payload)
            except Exception as exc:
                logger.error(f"[ContinuousVoiceSession] Error in event_sink: {exc}")

    def _on_partial_transcript(self, event: TranscriptEvent) -> None:
        """
        CRITICAL RULE: Partial transcripts are strictly informational.
        They are NEVER passed to the agent input sink.
        """
        with self._lock:
            self.partial_events_received.append(event.text)
            self._emit_event(StreamingSTTEvent.PARTIAL_TRANSCRIPT.value, {
                "turn_id": event.turn_id,
                "text": event.text,
                "is_final": False,
            })

    def _on_final_transcript(self, event: TranscriptEvent) -> None:
        """
        Final transcript callback: records turn and passes ONLY final text
        to the agent input sink.
        """
        with self._lock:
            clean_text = event.text.strip()
            self.state = VoiceSessionState.TURN_COMPLETE
            self.turn_count += 1
            self.last_activity_time = time.time()

            turn_record = {
                "turn_id": event.turn_id,
                "turn_number": self.turn_count,
                "text": clean_text,
                "confidence": event.confidence,
                "timestamp": event.timestamp,
                "status": "FINALIZED",
            }
            self.recent_turns.append(turn_record)

            self._emit_event(StreamingSTTEvent.FINAL_TRANSCRIPT.value, turn_record)

            # Ingest into simulated agent boundary (UnifiedInputPipeline)
            if clean_text and self.agent_input_sink:
                self.state = VoiceSessionState.PROCESSING
                req_id = self.agent_input_sink(clean_text, {"session_id": self.session_id, "turn_id": event.turn_id})
                self.submitted_agent_commands.append(clean_text)
                logger.info(f"[ContinuousVoiceSession] Final command submitted to agent: '{clean_text}' (req_id={req_id})")

    def confirm_wake(self, phrase: str = "hey sam") -> bool:
        """Confirms wake phrase and activates the voice session."""
        with self._lock:
            if is_confirmed_wake_phrase(phrase, "hey sam") or is_hey_sam_match(phrase):
                self.state = VoiceSessionState.WAKE_CONFIRMED
                self.last_activity_time = time.time()
                self._emit_event("WAKE_CONFIRMED", {"phrase": phrase, "session_id": self.session_id})
                logger.info(f"[ContinuousVoiceSession] Wake confirmed for session {self.session_id}")
                self.start_listening_turn()
                return True
            else:
                logger.debug(f"[ContinuousVoiceSession] Rejected unconfirmed wake phrase: '{phrase}'")
                return False

    def start_listening_turn(self) -> None:
        """Starts a new active listening turn."""
        with self._lock:
            self.state = VoiceSessionState.LISTENING
            self.turn_manager.start_turn()
            self.stt.start(turn_id=f"turn_{self.turn_count + 1}")
            self._emit_event("LISTENING_STARTED", {"session_id": self.session_id})

    def feed_audio(self, audio_chunk: np.ndarray, is_speech: bool = True) -> str:
        """
        Feeds streaming audio chunk into the session.
        Applies strict wake gating and turn boundary management.
        """
        with self._lock:
            now = time.time()

            # 1. Session Inactivity Timeout Check
            if self.state in (VoiceSessionState.LISTENING, VoiceSessionState.IDLE, VoiceSessionState.TURN_COMPLETE):
                if (now - self.last_activity_time) > self.session_timeout_sec:
                    logger.info(f"[ContinuousVoiceSession] Session {self.session_id} timed out. Returning to WAITING_FOR_WAKE.")
                    self.state = VoiceSessionState.WAITING_FOR_WAKE
                    self.stt.reset()
                    self.turn_manager.reset()

            # 2. Strict Wake Gate: If waiting for wake, reject passive speech from agent pipeline
            if self.state == VoiceSessionState.WAITING_FOR_WAKE:
                logger.debug("[ContinuousVoiceSession] Passive audio discarded: wake word not yet confirmed.")
                return "PASSIVE_BLOCKED"

            # 3. Active Session Processing
            if self.state == VoiceSessionState.LISTENING:
                self.last_activity_time = now
                boundary_status = self.turn_manager.process_chunk(audio_chunk, is_speech=is_speech)
                self.stt.feed_audio(audio_chunk, is_speech=is_speech)

                if boundary_status == "TURN_COMPLETE":
                    self.state = VoiceSessionState.TRANSCRIBING
                    self.stt.flush()
                    return "TURN_FINALIZED"

                return boundary_status

            return self.state.value

    def interrupt(self) -> None:
        """Simulates barge-in interruption without touching production audio hardware."""
        with self._lock:
            logger.info(f"[ContinuousVoiceSession] Interruption triggered for session {self.session_id}")
            self.state = VoiceSessionState.INTERRUPTED
            self.stt.cancel()
            self.turn_manager.reset()
            self._emit_event("SESSION_INTERRUPTED", {"session_id": self.session_id})

    def reset_session(self) -> None:
        """Resets the entire session back to WAITING_FOR_WAKE."""
        with self._lock:
            self.state = VoiceSessionState.WAITING_FOR_WAKE
            self.stt.reset()
            self.turn_manager.reset()
            self.last_activity_time = time.time()
            self.submitted_agent_commands.clear()
            self.partial_events_received.clear()
            logger.info(f"[ContinuousVoiceSession] Session {self.session_id} reset.")
