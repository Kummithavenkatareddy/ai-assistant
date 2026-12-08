"""
Production VoiceSessionManager for Sam.

Coordinates continuous voice conversation lifecycle, strict wake gating,
streaming STT, speech boundary management, and idempotent handoff to UnifiedInputPipeline.

Governing Contracts:
1. Input/Conversation Boundary Only: NEVER plans tasks, executes tools, or runs LLMs.
2. Idempotent Turn Finalization: Enforces exactly-once submission of FINAL_TRANSCRIPT per (session_id, turn_id).
3. Partial transcripts are strictly internal -> NEVER forwarded to UnifiedInputPipeline or Scheduler.
4. Strict Wake Gating: Passive audio is discarded until "hey sam" is confirmed.
5. Audio Output and V2 Scheduler layers remain fully protected.
"""

from __future__ import annotations

import time
import uuid
import threading
from enum import Enum
from typing import Optional, List, Dict, Any, Callable, Set
import numpy as np

from logs.logger import logger
from services.wakeword.engine import is_confirmed_wake_phrase, is_hey_sam_match
from providers.stt.streaming_stt import StreamingSTTEngine, StreamingSTTEvent, TranscriptEvent
from services.audio.audio_input import AudioInput


class VoiceSessionState(str, Enum):
    """Voice session lifecycle states."""
    IDLE = "IDLE"
    WAITING_FOR_WAKE = "WAITING_FOR_WAKE"
    WAKE_CONFIRMED = "WAKE_CONFIRMED"
    LISTENING = "LISTENING"
    TRANSCRIBING = "TRANSCRIBING"
    TURN_COMPLETE = "TURN_COMPLETE"
    CANCELLED = "CANCELLED"
    ERROR = "ERROR"


class TurnManager:
    """
    Coordinates speech boundaries using Silero VAD (or energy fallback).
    Enforces minimum speech duration, silence timeouts, and maximum phrase limits.
    """

    def __init__(
        self,
        min_silence_ms: Optional[int] = None,
        min_speech_duration_ms: Optional[int] = None,
        max_turn_duration_sec: Optional[float] = None,
        vad_detector: Optional[Any] = None,
    ):
        try:
            from config.settings import load_settings
            stt_cfg = load_settings().get("stt", {})
        except Exception:
            stt_cfg = {}

        self.min_silence_ms = int(min_silence_ms if min_silence_ms is not None else stt_cfg.get("min_silence_ms", 800))
        self.min_speech_duration_ms = int(min_speech_duration_ms if min_speech_duration_ms is not None else stt_cfg.get("min_speech_duration_ms", 250))
        self.max_turn_duration_sec = float(max_turn_duration_sec if max_turn_duration_sec is not None else max(20.0, float(stt_cfg.get("max_turn_duration_sec", 20.0))))

        self._vad = vad_detector
        if self._vad is None:
            try:
                from services.audio.vad import SileroVADDetector
                self._vad = SileroVADDetector(threshold=0.35, min_silence_duration_ms=self.min_silence_ms)
            except Exception as exc:
                logger.debug(f"[TurnManager] SileroVAD initialization fallback: {exc}")
                self._vad = None

        self._is_user_speaking = False
        self._speech_start_time: Optional[float] = None
        self._speech_start_mono: Optional[float] = None
        self._last_speech_time: Optional[float] = None
        self._last_speech_mono: Optional[float] = None
        self._turn_finalized = False
        self._pre_roll_chunks: List[np.ndarray] = []
        self._max_pre_roll_chunks = 8  # ~0.64s pre-roll at 80ms chunks
        self._vad_speech_active = False
        self._lock = threading.RLock()

    def start_turn(self) -> None:
        """Initializes a new conversational turn."""
        with self._lock:
            self._is_user_speaking = False
            self._speech_start_time = None
            self._speech_start_mono = None
            self._last_speech_time = None
            self._last_speech_mono = None
            self._turn_finalized = False
            self._pre_roll_chunks.clear()
            self._vad_speech_active = False
            if self._vad and hasattr(self._vad, "reset"):
                self._vad.reset()

    def detect_speech_chunk(self, chunk: np.ndarray) -> bool:
        """Determines if a 16kHz float32 audio chunk contains speech."""
        if chunk is None or len(chunk) == 0:
            return False

        if self._vad is not None and hasattr(self._vad, "process_chunk"):
            try:
                # Silero VAD requires exact chunks of 512 samples at 16kHz
                for i in range(0, len(chunk), 512):
                    sub = chunk[i:i + 512]
                    if len(sub) == 512:
                        vad_res = self._vad.process_chunk(sub)
                    elif len(sub) > 0:
                        vad_res = self._vad.process_chunk(np.pad(sub, (0, 512 - len(sub))))
                    else:
                        continue
                    if vad_res and "start" in vad_res:
                        self._vad_speech_active = True
                    elif vad_res and "end" in vad_res:
                        self._vad_speech_active = False

                if self._vad_speech_active:
                    return True
                return False
            except Exception as exc:
                logger.debug(f"[TurnManager] SileroVAD chunk processing exception: {exc}")

        # Sensitive energy fallback for quiet speech and laptop microphones
        rms = float(np.sqrt(np.mean(chunk ** 2))) if len(chunk) > 0 else 0.0
        peak = float(np.max(np.abs(chunk))) if len(chunk) > 0 else 0.0
        return rms >= 0.008 or peak >= 0.025

    def process_chunk(self, chunk: np.ndarray, is_speech: Optional[bool] = None) -> str:
        """
        Processes audio chunk and returns turn boundary status:
        'LISTENING', 'SPEAKING', 'TURN_COMPLETE', 'TIMEOUT'
        """
        with self._lock:
            if self._turn_finalized:
                return "ALREADY_FINALIZED"

            speech_present = self.detect_speech_chunk(chunk) if is_speech is None else is_speech
            now = time.time()

            if speech_present:
                if not self._is_user_speaking:
                    self._is_user_speaking = True
                    self._speech_start_time = now
                    logger.debug("[TurnManager] Speech start detected.")
                self._last_speech_time = now

                # Check max turn duration even during active speech
                turn_dur_sec = now - (self._speech_start_time or now)
                if turn_dur_sec >= self.max_turn_duration_sec:
                    self._turn_finalized = True
                    logger.debug(f"[TurnManager] Maximum turn duration reached ({turn_dur_sec:.1f}s) -> TURN_COMPLETE.")
                    return "TURN_COMPLETE"

                return "SPEAKING"

            if not self._is_user_speaking:
                # Maintain pre-roll buffer prior to speech start
                self._pre_roll_chunks.append(chunk.copy())
                if len(self._pre_roll_chunks) > self._max_pre_roll_chunks:
                    self._pre_roll_chunks.pop(0)
                return "LISTENING"

            # User was speaking and now paused
            silence_dur_ms = (now - (self._last_speech_time or now)) * 1000.0
            turn_dur_sec = now - (self._speech_start_time or now)

            if turn_dur_sec >= self.max_turn_duration_sec:
                self._turn_finalized = True
                logger.debug(f"[TurnManager] Maximum turn duration reached ({turn_dur_sec:.1f}s) -> TURN_COMPLETE.")
                return "TURN_COMPLETE"

            if silence_dur_ms >= self.min_silence_ms:
                self._turn_finalized = True
                logger.debug(
                    f"[TurnManager] Silence threshold reached ({silence_dur_ms:.0f}ms >= {self.min_silence_ms}ms) -> TURN_COMPLETE."
                )
                return "TURN_COMPLETE"

            return "SPEAKING"

    def get_pre_roll(self) -> List[np.ndarray]:
        with self._lock:
            return list(self._pre_roll_chunks)

    def is_speaking(self) -> bool:
        with self._lock:
            return self._is_user_speaking and not self._turn_finalized

    def reset(self) -> None:
        with self._lock:
            self._is_user_speaking = False
            self._speech_start_time = None
            self._last_speech_time = None
            self._turn_finalized = False
            self._pre_roll_chunks.clear()
            self._vad_speech_active = False
            if self._vad and hasattr(self._vad, "reset"):
                self._vad.reset()


class VoiceSessionManager:
    """
    Standalone Streaming Voice Session Adapter (Legacy/CLI Compatibility).

    In desktop continuous voice mode, ``interaction.voice.session.ConversationSession``
    paired with ``TurnManager`` is the sole authoritative voice coordinator.
    ``VoiceSessionManager`` is retained ONLY for standalone tests/legacy callers and
    NEVER runs concurrently with ``ConversationSession`` under ``AssistantManager``.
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
        self._agent_input_sink = agent_input_sink
        self._event_sink = event_sink

        self.state = VoiceSessionState.WAITING_FOR_WAKE
        self.turn_manager = TurnManager()
        self.stt = StreamingSTTEngine(
            stt_backend=stt_backend,
            on_partial=self._handle_partial_transcript,
            on_final=self._handle_final_transcript,
        )

        self._audio_input = AudioInput(sample_rate=16000, chunk_size=1280)
        self._lock = threading.RLock()
        self._stop_requested = threading.Event()
        self.last_activity_time = time.time()
        self.turn_count = 0
        self.current_turn_id = ""
        self.recent_turns: List[Dict[str, Any]] = []
        self._finalized_turn_keys: Set[str] = set()
        self.partial_events_log: List[str] = []
        self.submitted_commands: List[str] = []

    def _get_input_pipeline(self):
        if self._agent_input_sink is not None:
            return self._agent_input_sink
        try:
            from interaction.input_pipeline import get_unified_pipeline
            pipeline = get_unified_pipeline()
            return lambda text, meta: pipeline.submit(source="VOICE", text=text, metadata=meta)
        except Exception as exc:
            logger.warning(f"[VoiceSessionManager] Could not resolve UnifiedInputPipeline: {exc}")
            return None

    def _emit_event(self, event_name: str, payload: Dict[str, Any]) -> None:
        """Emits event through central EventBus and registered sink."""
        if self._event_sink:
            try:
                self._event_sink(event_name, payload)
            except Exception as exc:
                logger.error(f"[VoiceSessionManager] Error in event_sink: {exc}")

        try:
            from events.bus import get_event_bus
            bus = get_event_bus()
            if bus:
                bus.publish(event_name, payload)
        except Exception:
            pass

    def _handle_partial_transcript(self, event: TranscriptEvent) -> None:
        """
        CRITICAL ARCHITECTURAL INVARIANT:
        Partial transcripts are strictly observational.
        They are NEVER passed to UnifiedInputPipeline, MainAgent,
        Orchestrator, DeterministicScheduler, or ToolCallingLayer.
        """
        with self._lock:
            self.partial_events_log.append(event.text)
            self._emit_event(StreamingSTTEvent.PARTIAL_TRANSCRIPT.value, {
                "session_id": self.session_id,
                "turn_id": event.turn_id,
                "text": event.text,
                "is_final": False,
                "duration_sec": event.duration_sec,
                "latency_sec": event.latency_sec,
            })

    def _handle_final_transcript(self, event: TranscriptEvent) -> None:
        """
        Authoritative Final Transcript Handoff:
        Enforces idempotency and submits exactly once to UnifiedInputPipeline.
        """
        with self._lock:
            clean_text = event.text.strip()
            turn_key = f"{self.session_id}:{event.turn_id}"

            # Idempotency Check: Prevent duplicate final submission for the same turn
            if turn_key in self._finalized_turn_keys:
                logger.warning(f"[VoiceSessionManager] Duplicate final transcript received for {turn_key}. Discarding.")
                return

            self._finalized_turn_keys.add(turn_key)
            self.state = VoiceSessionState.TURN_COMPLETE
            self.last_activity_time = time.time()

            turn_record = {
                "session_id": self.session_id,
                "turn_id": event.turn_id,
                "turn_number": self.turn_count,
                "text": clean_text,
                "confidence": event.confidence,
                "duration_sec": event.duration_sec,
                "latency_sec": event.latency_sec,
                "timestamp": event.timestamp,
                "status": "FINALIZED",
            }
            self.recent_turns.append(turn_record)

            self._emit_event(StreamingSTTEvent.FINAL_TRANSCRIPT.value, turn_record)

            # Ingest into UnifiedInputPipeline
            if clean_text:
                sink = self._get_input_pipeline()
                if sink:
                    meta = {
                        "session_id": self.session_id,
                        "turn_id": event.turn_id,
                        "voice_mode": "streaming",
                        "duration_sec": event.duration_sec,
                    }
                    req_id = sink(clean_text, meta)
                    self.submitted_commands.append(clean_text)
                    logger.info(
                        f"[VOICE_SESSION_MANAGER][SUBMITTED]\n"
                        f"session_id={self.session_id}\n"
                        f"turn_id={event.turn_id}\n"
                        f"request_id={req_id}\n"
                        f"text=\"{clean_text}\""
                    )

    def confirm_wake(self, phrase: str = "hey sam") -> bool:
        """
        Validates wake phrase strictly against configured canonical phrase.
        Transitions session to WAKE_CONFIRMED on success.
        """
        with self._lock:
            if is_confirmed_wake_phrase(phrase, "hey sam") or is_hey_sam_match(phrase):
                self.state = VoiceSessionState.WAKE_CONFIRMED
                self.last_activity_time = time.time()
                self._emit_event("WAKE_CONFIRMED", {
                    "phrase": phrase,
                    "session_id": self.session_id,
                })
                logger.info(f"[VoiceSessionManager] Wake confirmed for session={self.session_id}")
                return True
            else:
                logger.debug(f"[VoiceSessionManager] Rejected unconfirmed wake phrase: '{phrase}'")
                return False

    def start_turn(self, turn_id: Optional[str] = None) -> str:
        """Starts a new active listening turn."""
        with self._lock:
            self.turn_count += 1
            self.current_turn_id = turn_id or f"turn_{self.turn_count:04d}"
            self.state = VoiceSessionState.LISTENING
            self.last_activity_time = time.time()
            self.turn_manager.start_turn()
            self.stt.start(session_id=self.session_id, turn_id=self.current_turn_id)
            self._emit_event("LISTENING_STARTED", {
                "session_id": self.session_id,
                "turn_id": self.current_turn_id,
            })
            logger.info(f"[VoiceSessionManager] Started listening turn {self.current_turn_id}")
            return self.current_turn_id

    def feed_audio(self, audio_chunk: np.ndarray, is_speech: Optional[bool] = None) -> str:
        """
        Feeds an incremental audio chunk into the active voice session.
        Applies strict wake gating and boundary coordination.
        """
        with self._lock:
            now = time.time()

            # Session Inactivity Timeout Guard
            if self.state in (VoiceSessionState.LISTENING, VoiceSessionState.TURN_COMPLETE, VoiceSessionState.IDLE):
                if (now - self.last_activity_time) > self.session_timeout_sec:
                    logger.info(f"[VoiceSessionManager] Session {self.session_id} timed out. Returning to WAITING_FOR_WAKE.")
                    self.state = VoiceSessionState.WAITING_FOR_WAKE
                    self.stt.reset()
                    self.turn_manager.reset()

            # Strict Wake Gate: Passive audio is discarded if wake not confirmed
            if self.state == VoiceSessionState.WAITING_FOR_WAKE:
                return "PASSIVE_BLOCKED"

            if self.state == VoiceSessionState.LISTENING:
                self.last_activity_time = now
                boundary = self.turn_manager.process_chunk(audio_chunk, is_speech=is_speech)
                self.stt.feed_audio(audio_chunk, is_speech=(boundary == "SPEAKING"))

                if boundary == "TURN_COMPLETE":
                    self.state = VoiceSessionState.TRANSCRIBING
                    self.stt.flush()
                    return "TURN_FINALIZED"

                return boundary

            return self.state.value

    def capture_turn(
        self,
        timeout: float = 8.0,
        phrase_time_limit: float = 10.0,
        min_silence_ms: int = 600,
    ) -> Optional[str]:
        """
        Synchronously captures and streams one user command turn from the microphone.
        Blocks until turn completion or timeout and returns the finalized transcript.
        """
        turn_id = self.start_turn()
        self.turn_manager.min_silence_ms = min_silence_ms
        self.turn_manager.max_turn_duration_sec = phrase_time_limit
        self._stop_requested.clear()

        finalized_event = threading.Event()
        final_result: List[str] = []

        def _on_chunk(samples: np.ndarray, rms: float) -> None:
            if self._stop_requested.is_set():
                return
            status = self.feed_audio(samples)
            if status == "TURN_FINALIZED":
                self._audio_input.stop()
                finalized_event.set()

        # Feed pre-roll buffer if available
        for pre in self.turn_manager.get_pre_roll():
            self.stt.feed_audio(pre, is_speech=False)

        # Start exclusive microphone capture
        started = self._audio_input.start(frame_callback=_on_chunk)
        if not started:
            logger.error("[VoiceSessionManager] Failed to start microphone capture.")
            self.state = VoiceSessionState.ERROR
            return None

        # Wait for VAD turn completion or timeout
        finished = finalized_event.wait(timeout=timeout + phrase_time_limit)
        self._audio_input.stop()

        if not finished and not self._stop_requested.is_set():
            logger.info(f"[VoiceSessionManager] Turn {turn_id} reached overall timeout. Flushing STT.")
            self.stt.flush()

        # Retrieve finalized text from recent turns
        if self.recent_turns and self.recent_turns[-1]["turn_id"] == turn_id:
            return self.recent_turns[-1]["text"]

        return None

    def interrupt(self) -> None:
        """
        Interrupts ongoing listening, cancels active STT, and safely halts TTS.
        """
        with self._lock:
            logger.info(f"[VoiceSessionManager] Interruption triggered for session {self.session_id}")
            self._stop_requested.set()
            self.state = VoiceSessionState.CANCELLED
            self.stt.cancel()
            self.turn_manager.reset()
            self._audio_input.stop()

            # Trigger TTS cancellation safely without modifying audio hardware classes
            try:
                from services.tts_service import get_tts_service
                tts_svc = get_tts_service()
                if tts_svc.is_speaking_or_queued():
                    tts_svc.interrupt(source="voice_session_interrupt")
            except Exception:
                pass

            self._emit_event("SESSION_INTERRUPTED", {"session_id": self.session_id})

    def cancel_turn(self) -> None:
        """Cancels current turn."""
        self.interrupt()

    def reset_session(self) -> None:
        """Resets the entire session back to initial WAITING_FOR_WAKE state."""
        with self._lock:
            self._stop_requested.set()
            self.state = VoiceSessionState.WAITING_FOR_WAKE
            self.stt.reset()
            self.turn_manager.reset()
            self._audio_input.stop()
            self.last_activity_time = time.time()
            self.submitted_commands.clear()
            self.partial_events_log.clear()
            logger.info(f"[VoiceSessionManager] Session {self.session_id} reset to WAITING_FOR_WAKE.")


_global_voice_session_manager: Optional[VoiceSessionManager] = None
_vsm_lock = threading.Lock()


def get_voice_session_manager() -> VoiceSessionManager:
    """Returns singleton VoiceSessionManager instance."""
    global _global_voice_session_manager
    if _global_voice_session_manager is None:
        with _vsm_lock:
            if _global_voice_session_manager is None:
                _global_voice_session_manager = VoiceSessionManager()
    return _global_voice_session_manager


def reset_voice_session_manager() -> None:
    """Resets the singleton VoiceSessionManager cleanly."""
    global _global_voice_session_manager
    with _vsm_lock:
        _global_voice_session_manager = None
