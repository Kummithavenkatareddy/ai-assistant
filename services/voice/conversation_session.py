"""
Live Conversation Session for Sam.

Coordinates the continuous conversational lifecycle:
IDLE
  ↓ wake detected
ACTIVATING
  ↓
ACTIVE_LISTENING
  ↓ speech detected
TRANSCRIBING
  ↓ speech boundary
INPUT_READY
  ↓
PROCESSING
  ↓
SPEAKING
  ↓
WAITING_FOR_USER
  ↓ user speaks
TRANSCRIBING (multi-turn without repeating wake word)
  ↓ inactivity timeout
IDLE
"""

from __future__ import annotations

import os
import time
import uuid
import threading
from enum import Enum
from typing import Optional, List, Dict, Any, Callable
import numpy as np

from logs.logger import logger
from core.events import emit_event
from providers.stt.stt_provider import STTRouter, STTProvider
from services.voice.voice_session_manager import TurnManager
from pipelines.voice.intentional_speech_gate import (
    IntentionalSpeechGate,
    get_intentional_speech_gate,
    SpeechDecision,
)


from contracts.execution_identity import (
    ExecutionIdentity,
    generate_session_id,
    generate_turn_id,
    generate_request_id,
)


class ConversationSessionState(str, Enum):
    """Live Conversation Session states."""
    IDLE = "IDLE"
    ACTIVATING = "ACTIVATING"
    ACTIVE_LISTENING = "ACTIVE_LISTENING"
    TRANSCRIBING = "TRANSCRIBING"
    INPUT_READY = "INPUT_READY"
    PROCESSING = "PROCESSING"
    SPEAKING = "SPEAKING"
    WAITING_FOR_USER = "WAITING_FOR_USER"


class ConversationSession:
    """
    Application-owned Live Conversation Session manager.
    
    Consumes audio frames provided by AudioInputRuntime.
    Does NOT acquire or open physical microphone hardware.
    """

    def __init__(
        self,
        session_id: Optional[str] = None,
        inactivity_timeout_seconds: Optional[float] = None,
        stt_router: Optional[STTRouter] = None,
        wake_detector: Optional[Any] = None,
        audio_input_runtime: Optional[Any] = None,
        agent_input_sink: Optional[Callable[[str, Dict[str, Any]], str]] = None,
    ):
        self.session_id = session_id or generate_session_id("sess")
        
        # Inactivity timeout (default 10.0s, configurable)
        if inactivity_timeout_seconds is not None:
            self.inactivity_timeout_seconds = float(inactivity_timeout_seconds)
        else:
            from config.settings import load_settings
            cfg_timeout = load_settings().get("wake_words", {}).get("conversation_mode_timeout")
            env_timeout = os.getenv("CONVERSATION_IDLE_TIMEOUT") or os.getenv("SAM_CONVERSATION_TIMEOUT")
            self.inactivity_timeout_seconds = float(env_timeout or cfg_timeout or 10.0)

        self.stt_router = stt_router or STTRouter()
        self.wake_detector = wake_detector
        self.audio_input_runtime = audio_input_runtime
        self._agent_input_sink = agent_input_sink

        self.state = ConversationSessionState.IDLE
        self.turn_manager = TurnManager()

        self._lock = threading.RLock()
        self._inactivity_timer: Optional[threading.Timer] = None
        self._processing_watchdog: Optional[threading.Timer] = None
        self._turn_audio_chunks: List[np.ndarray] = []
        self._turn_count = 0
        self._active_turn_id: Optional[str] = None
        self._active_request_id: Optional[str] = None
        self._is_active = False
        self._last_audio_emit_time = 0.0

        self._wake_response_text = "Yes?"
        self._wake_response_enabled = True
        try:
            from config.settings import load_settings
            ww_cfg = load_settings().get("wake_words", {})
            self._wake_response_text = ww_cfg.get("wake_response_text", "Yes?")
            self._wake_response_enabled = ww_cfg.get("wake_response_enabled", True)
        except Exception:
            pass

        # Subscribe to TTS and Task events for state transitions
        self._subscribe_lifecycle_events()

    def _subscribe_lifecycle_events(self) -> None:
        try:
            from ui.events.event_bus import get_ui_event_bus
            bus = get_ui_event_bus()
            if bus:
                bus.subscribe("TTS_STARTED", self._on_tts_started)
                bus.subscribe("TTS_PLAYING", self._on_tts_started)
                bus.subscribe("TTS_COMPLETED", self._on_tts_completed)
                bus.subscribe("TTS_INTERRUPTED", self._on_tts_completed)
                bus.subscribe("TTS_FAILED", self._on_tts_completed)
                bus.subscribe("TASK_COMPLETED", self._on_task_finished)
                bus.subscribe("TASK_FAILED", self._on_task_finished)
                bus.subscribe("TASK_CANCELLED", self._on_task_finished)
        except Exception:
            pass

    def _start_processing_watchdog(self, timeout: float = 15.0) -> None:
        self._cancel_processing_watchdog()
        self._processing_watchdog = threading.Timer(
            timeout,
            self._on_processing_watchdog_timeout,
        )
        self._processing_watchdog.daemon = True
        self._processing_watchdog.start()

    def _cancel_processing_watchdog(self) -> None:
        if self._processing_watchdog is not None:
            self._processing_watchdog.cancel()
            self._processing_watchdog = None

    def _on_processing_watchdog_timeout(self) -> None:
        with self._lock:
            if self.state == ConversationSessionState.PROCESSING:
                logger.warning("[SESSION] Watchdog timeout in PROCESSING (15s) -> cancelling active task and resetting to WAITING_FOR_USER")
                # Authoritative task & goal cancellation to free DESKTOP_INPUT and worker resources
                try:
                    from core.task_scheduler import get_task_scheduler
                    sched = get_task_scheduler()
                    active_tasks = sched.get_active_tasks()
                    for t in active_tasks:
                        if t.session_id == self.session_id or (self._active_request_id and t.request_id == self._active_request_id):
                            logger.info(f"[SESSION] Watchdog cancelling stuck task_id={t.task_id} request_id={t.request_id}")
                            sched.cancel_task(t.task_id, reason="Processing watchdog timeout (15s)")
                except Exception as ce:
                    logger.debug(f"[SESSION] Watchdog task cancellation error: {ce}")

                try:
                    from core.executive_agent import get_executive_agent
                    agent = get_executive_agent()
                    if hasattr(agent, "get_active_goals"):
                        for g in agent.get_active_goals():
                            if getattr(g, "session_id", None) == self.session_id or (self._active_request_id and getattr(g, "request_id", None) == self._active_request_id):
                                logger.info(f"[SESSION] Watchdog cancelling stuck goal_id={g.goal_id}")
                                agent.cancel_goal(goal_id=g.goal_id, reason="Processing watchdog timeout (15s)")
                except Exception as ge:
                    logger.debug(f"[SESSION] Watchdog goal cancellation error: {ge}")

                self._transition_to_waiting_for_user()

    def _on_task_finished(self, event_type: str, data: Any) -> None:
        with self._lock:
            # Stale task protection: ignore completion events from older requests if a newer request is active
            if isinstance(data, dict):
                req_id = data.get("request_id")
                if req_id and self._active_request_id and req_id != self._active_request_id:
                    logger.debug(f"[SESSION] Ignoring stale task completion from req_id={req_id} (active={self._active_request_id})")
                    return

            if self.state == ConversationSessionState.PROCESSING:
                tts_speaking = False
                try:
                    from services.tts_service import get_tts_service
                    tts_service = get_tts_service()
                    if tts_service and tts_service.is_speaking_or_queued():
                        tts_speaking = True
                except Exception:
                    pass

                if not tts_speaking:
                    logger.info(f"[SESSION] Task finished ({event_type}) with no active TTS -> WAITING_FOR_USER")
                    self._transition_to_waiting_for_user()

    def _set_state(self, new_state: ConversationSessionState) -> None:
        with self._lock:
            if self.state == new_state:
                return
            if self.state == ConversationSessionState.PROCESSING and new_state != ConversationSessionState.PROCESSING:
                self._cancel_processing_watchdog()
            old_state = self.state
            self.state = new_state
            emit_event("SESSION_STATE_CHANGED", {
                "session_id": self.session_id,
                "turn_id": self._active_turn_id,
                "request_id": self._active_request_id,
                "state": new_state.value,
                "previous_state": old_state.value,
            })
            try:
                from ui.events.event_bus import get_ui_event_bus
                get_ui_event_bus().publish("SESSION_STATE_CHANGED", {
                    "session_id": self.session_id,
                    "turn_id": self._active_turn_id,
                    "request_id": self._active_request_id,
                    "state": new_state.value,
                    "previous_state": old_state.value,
                })
            except Exception:
                pass

    def start(self) -> bool:
        """Starts the session and registers as an audio frame consumer."""
        with self._lock:
            if self._is_active:
                return True

            if self.wake_detector is None:
                try:
                    from services.wakeword.engine import SamWakeWordEngine
                    self.wake_detector = SamWakeWordEngine()
                    self.wake_detector.start()
                    logger.info("[WAKE] Detector active")
                except Exception as exc:
                    logger.warning(f"[ConversationSession] Wake detector init error: {exc}")

            if self.audio_input_runtime is None:
                from services.audio.audio_input_runtime import get_audio_input_runtime
                self.audio_input_runtime = get_audio_input_runtime()

            self.audio_input_runtime.add_consumer("ConversationSession", self.on_audio_frame)
            self._is_active = True
            self._set_state(ConversationSessionState.IDLE)
            return True

    def stop(self) -> None:
        """Stops the conversation session."""
        with self._lock:
            self._cancel_inactivity_timer()
            self._cancel_processing_watchdog()
            if self.audio_input_runtime:
                self.audio_input_runtime.remove_consumer("ConversationSession")
            self._is_active = False
            self._set_state(ConversationSessionState.IDLE)
            if self.wake_detector and hasattr(self.wake_detector, "stop"):
                self.wake_detector.stop()

    def activate(self) -> None:
        """Activates conversation session upon wake detection."""
        with self._lock:
            if self.state != ConversationSessionState.IDLE:
                return

            logger.info("[SESSION] IDLE -> ACTIVATING")
            self._set_state(ConversationSessionState.ACTIVATING)
            self._cancel_inactivity_timer()

            # Play wake response phrase (e.g. "Yes?") if enabled
            if self._wake_response_enabled and self._wake_response_text:
                try:
                    from services.voice.speak import speak
                    completed = threading.Event()
                    speak(self._wake_response_text, completed_event=completed, request_id="WAKE-ACK")
                    completed.wait(timeout=2.0)
                except Exception as exc:
                    logger.debug(f"[ConversationSession] Wake response speak error: {exc}")

            logger.info("[SESSION] ACTIVATING -> ACTIVE_LISTENING")
            self._set_state(ConversationSessionState.ACTIVE_LISTENING)
            self.turn_manager.start_turn()
            self._turn_audio_chunks.clear()
            self._start_inactivity_timer()

    def on_audio_frame(self, frame: np.ndarray, rms: float) -> None:
        """
        Processes a single 16kHz mono audio frame (80ms / 1280 samples)
        streamed by AudioInputRuntime.
        """
        now = time.time()
        if (now - self._last_audio_emit_time) >= 0.06:
            self._last_audio_emit_time = now
            emit_event("AUDIO_ACTIVITY", {"source": "MIC", "level": float(rms)})

        with self._lock:
            current_state = self.state

            # 1. IDLE: Wake detector monitoring
            if current_state == ConversationSessionState.IDLE:
                if self.wake_detector is not None:
                    # Convert float32 [-1, 1] to int16 for OpenWakeWord
                    int16_chunk = np.clip(frame * 32768.0, -32768, 32767).astype(np.int16)
                    matched = self.wake_detector.process_audio(int16_chunk)
                    if matched:
                        logger.info(f"[WAKE] Wake detected: hey_sam")
                        self.activate()
                return

            # 2. ACTIVE_LISTENING or WAITING_FOR_USER: Detect user speech
            if current_state in (ConversationSessionState.ACTIVE_LISTENING, ConversationSessionState.WAITING_FOR_USER):
                boundary = self.turn_manager.process_chunk(frame)
                is_speaking = (boundary == "SPEAKING") or self.turn_manager.is_speaking()

                if is_speaking:
                    self._cancel_inactivity_timer()
                    logger.info("[SESSION] User speech detected")
                    logger.info(f"[SESSION] {current_state.value} -> TRANSCRIBING")
                    self._set_state(ConversationSessionState.TRANSCRIBING)
                    # Include pre-roll audio frames to catch initial phonemes
                    for pre in self.turn_manager.get_pre_roll():
                        self._turn_audio_chunks.append(pre.copy())
                    self._turn_audio_chunks.append(frame.copy())
                return

            # 3. TRANSCRIBING: Accumulating speech frames until turn boundary
            if current_state == ConversationSessionState.TRANSCRIBING:
                self._turn_audio_chunks.append(frame.copy())
                boundary = self.turn_manager.process_chunk(frame)

                if boundary == "TURN_COMPLETE":
                    self._set_state(ConversationSessionState.INPUT_READY)
                    audio_to_transcribe = (
                        np.concatenate(self._turn_audio_chunks)
                        if self._turn_audio_chunks
                        else np.array([], dtype=np.float32)
                    )
                    self._turn_audio_chunks.clear()

                    threading.Thread(
                        target=self._process_turn_async,
                        args=(audio_to_transcribe,),
                        name="ConversationTurnWorker",
                        daemon=True,
                    ).start()
                return

            # 4. PROCESSING or SPEAKING: Assistant is thinking or responding
            # Audio capture continues uninterrupted; we do not drop microphone ownership.

    def _process_turn_async(self, audio_data: np.ndarray) -> None:
        """Transcribes speech and routes input through UnifiedInputPipeline."""
        logger.info("[STT] Starting transcription")
        provider = self.stt_router.get_provider()
        transcript = provider.transcribe(audio_data)
        clean_text = (transcript or "").strip()
        logger.info(f'[STT] Transcript received: "{clean_text}"')

        with self._lock:
            if not clean_text:
                logger.debug("[ConversationSession] Empty transcription received; returning to WAITING_FOR_USER.")
                self._transition_to_waiting_for_user()
                return

            # Explicit conversation stop commands
            lower = clean_text.lower().rstrip(".!?,")
            if lower in ("stop listening", "goodbye sam", "that's all", "bye", "goodbye", "exit", "quit", "stop"):
                logger.info(f'[SESSION] Explicit conversation exit: "{clean_text}"')
                self._set_state(ConversationSessionState.IDLE)
                logger.info("[SESSION] WAITING_FOR_USER -> IDLE")
                if self._wake_response_enabled:
                    try:
                        from services.voice.speak import speak
                        speak("Goodbye!", request_id="CONV-EXIT")
                    except Exception:
                        pass
                if self.wake_detector and hasattr(self.wake_detector, "reset"):
                    self.wake_detector.reset()
                return

            # --- Intentional Speech / Addressing Gate ---
            gate = get_intentional_speech_gate()
            gate_result = gate.evaluate(
                transcript=clean_text,
                conversation_state=self.state.value,
                turn_count=self._turn_count,
            )

            # Normalized transcript with addressing prefix stripped
            normalized_txt = getattr(gate_result, "normalized_transcript", clean_text) or clean_text

            # Emit STT/Voice transcript events for UI observability
            emit_event("VOICE_TRANSCRIPT", {
                "session_id": self.session_id,
                "turn_id": self._turn_count + 1,
                "provider": getattr(provider, "name", "stt"),
                "text": clean_text,
                "normalized_text": normalized_txt,
            })
            emit_event("STT_COMPLETED", {
                "session_id": self.session_id,
                "turn_id": self._turn_count + 1,
                "provider": getattr(provider, "name", "stt"),
                "text": clean_text,
            })

            # Emit to user event stream so UI Activity Log displays it immediately
            try:
                from core.user_event_stream import emit_user_event
                emit_user_event("USER_MESSAGE", clean_text, {"source": "VOICE", "session_id": self.session_id})
            except Exception:
                pass

            if gate_result.decision == SpeechDecision.DISCARD:
                logger.info(
                    f'[IntentionalSpeech] DISCARD — transcript not addressed to Sam: "{clean_text[:60]}"'
                )
                emit_event("TRANSCRIPT_DISCARDED", {
                    "session_id": self.session_id,
                    "transcript": clean_text,
                    "category": gate_result.category.value,
                    "score": gate_result.score,
                    "reasons": gate_result.reasons,
                })
                self._transition_to_waiting_for_user()
                return

            if gate_result.decision == SpeechDecision.UNCERTAIN:
                logger.info(
                    f'[IntentionalSpeech] UNCERTAIN — waiting for clearer input: "{clean_text[:60]}"'
                )
                emit_event("TRANSCRIPT_UNCERTAIN", {
                    "session_id": self.session_id,
                    "transcript": clean_text,
                    "category": gate_result.category.value,
                    "score": gate_result.score,
                    "reasons": gate_result.reasons,
                })
                # Stay listening for a clearer utterance
                self._transition_to_waiting_for_user()
                return

            # Pure attention or greeting check (e.g., user says just "hey sam" in active session)
            submission_text = normalized_txt.strip()
            if gate_result.category.name == "GREETING_ATTENTION" or not submission_text:
                logger.info(f'[SESSION] Acknowledging greeting/attention in active session: "{clean_text}"')
                try:
                    from services.voice.speak import speak
                    speak("Yes, I'm here.", request_id="ATTN-ACK")
                except Exception:
                    pass
                self._transition_to_waiting_for_user()
                return

            # ACCEPT — submit stripped text to UnifiedInputPipeline
            self._turn_count += 1
            turn_id = generate_turn_id(f"turn_{self.session_id}_{self._turn_count}")
            req_id = generate_request_id(f"req_{self.session_id}_{self._turn_count}")
            self._active_turn_id = turn_id
            self._active_request_id = req_id

            logger.info(f'[INPUT] UnifiedInputPipeline.submit(source="VOICE", text="{submission_text}", request_id="{req_id}")')
            logger.info("[SESSION] ACTIVE_LISTENING -> PROCESSING")
            self._set_state(ConversationSessionState.PROCESSING)
            self._start_processing_watchdog()

            self._submit_to_pipeline(submission_text, turn_id=turn_id, request_id=req_id)

    def _submit_to_pipeline(self, text: str, turn_id: Optional[str] = None, request_id: Optional[str] = None) -> str:
        """Submits transcribed user command to UnifiedInputPipeline."""
        t_id = turn_id or self._active_turn_id or f"turn_{self._turn_count}"
        r_id = request_id or self._active_request_id or generate_request_id()

        meta = {
            "session_id": self.session_id,
            "turn_id": t_id,
            "request_id": r_id,
            "conversation_mode": True,
            "execution_identity": ExecutionIdentity(
                request_id=r_id,
                session_id=self.session_id,
                turn_id=t_id,
            ),
        }

        if self._agent_input_sink is not None:
            return self._agent_input_sink(text, meta)

        try:
            from core.unified_input_pipeline import get_unified_pipeline
            pipeline = get_unified_pipeline()
            return pipeline.submit(
                source="VOICE",
                text=text,
                metadata=meta
            )
        except Exception as exc:
            logger.error(f"[ConversationSession] Error submitting to UnifiedInputPipeline: {exc}")
            return ""

    def notify_tts_started(self) -> None:
        """Call when assistant begins speaking response."""
        with self._lock:
            if self.state == ConversationSessionState.PROCESSING:
                logger.info("[SESSION] PROCESSING -> SPEAKING")
                self._set_state(ConversationSessionState.SPEAKING)

    def notify_tts_completed(self) -> None:
        """Call when assistant finishes speaking response."""
        with self._lock:
            if self.state in (ConversationSessionState.SPEAKING, ConversationSessionState.PROCESSING):
                self._transition_to_waiting_for_user()

    def _on_tts_started(self, event_type: str, data: Any) -> None:
        self.notify_tts_started()

    def _on_tts_completed(self, event_type: str, data: Any) -> None:
        self.notify_tts_completed()

    def _transition_to_waiting_for_user(self) -> None:
        """Transitions to WAITING_FOR_USER and starts rolling inactivity timer."""
        with self._lock:
            logger.info(f"[SESSION] {self.state.value} -> WAITING_FOR_USER")
            self._set_state(ConversationSessionState.WAITING_FOR_USER)
            self.turn_manager.start_turn()
            self._turn_audio_chunks.clear()
            self._start_inactivity_timer()

    def _start_inactivity_timer(self) -> None:
        """Starts inactivity timer."""
        self._cancel_inactivity_timer()
        self._inactivity_timer = threading.Timer(
            self.inactivity_timeout_seconds,
            self._on_inactivity_timeout,
        )
        self._inactivity_timer.daemon = True
        self._inactivity_timer.start()
        logger.debug(f"[ConversationSession] Inactivity timer started ({self.inactivity_timeout_seconds}s)")

    def _cancel_inactivity_timer(self) -> None:
        """Cancels running inactivity timer."""
        if self._inactivity_timer is not None:
            self._inactivity_timer.cancel()
            self._inactivity_timer = None

    def _on_inactivity_timeout(self) -> None:
        """Handles inactivity timeout; transitions back to IDLE."""
        with self._lock:
            if self.state in (ConversationSessionState.WAITING_FOR_USER, ConversationSessionState.ACTIVE_LISTENING):
                logger.info(f"[SESSION] Inactivity timeout ({self.inactivity_timeout_seconds}s)")
                logger.info(f"[SESSION] {self.state.value} -> IDLE")
                self._set_state(ConversationSessionState.IDLE)
                self.turn_manager.reset()
                self._turn_audio_chunks.clear()
                if self.wake_detector and hasattr(self.wake_detector, "reset"):
                    self.wake_detector.reset()


_global_conversation_session: Optional[ConversationSession] = None
_cs_lock = threading.Lock()


def get_conversation_session() -> ConversationSession:
    """Returns singleton ConversationSession instance."""
    global _global_conversation_session
    if _global_conversation_session is None:
        with _cs_lock:
            if _global_conversation_session is None:
                _global_conversation_session = ConversationSession()
    return _global_conversation_session
