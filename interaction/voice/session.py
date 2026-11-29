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
import weakref
from enum import Enum
from typing import Optional, List, Dict, Any, Callable
import numpy as np

from logs.logger import logger
from events.state import emit_event
from providers.stt.stt_provider import STTRouter, STTProvider
from interaction.voice.turn_manager import TurnManager
from interaction.voice.speech_gate import (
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
from interaction.sessions.manager import get_session_manager
from interaction.sessions.context import SessionContext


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
    INTERRUPTING = "INTERRUPTING"


NATURAL_WAKE_ACKS: List[str] = [
    "I'm listening. What do you need?",
    "Hey, I'm here. Go ahead.",
    "Ready when you are.",
]


class ConversationSession:
    """
    Application-owned Live Conversation Session manager.
    
    Consumes audio frames provided by AudioInputRuntime.
    Does NOT acquire or open physical microphone hardware.
    """

    def __init__(
        self,
        session_id: Optional[str] = None,
        session_context: Optional[SessionContext] = None,
        inactivity_timeout_seconds: Optional[float] = None,
        stt_router: Optional[STTRouter] = None,
        wake_detector: Optional[Any] = None,
        audio_input_runtime: Optional[Any] = None,
        agent_input_sink: Optional[Callable[[str, Dict[str, Any]], str]] = None,
    ):
        if session_context is not None:
            self.session_context = session_context
        else:
            self.session_context = get_session_manager().get_or_create_session(session_id)

        self.session_id = self.session_context.session_id
        self.conversation_id = self.session_context.conversation_id
        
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
        self._turn_epoch = 0
        self._active_turn_id: Optional[str] = None
        self._active_request_id: Optional[str] = None
        self._is_active = False
        self._last_audio_emit_time = 0.0

        # Real-Time Barge-In Tracking (Phase 3)
        self._barge_in_consecutive_frames = 0
        self._barge_in_min_frames = 2  # ~160ms of continuous speech
        self._barge_in_rms_threshold_speaking = 0.020  # Elevated threshold during TTS playback to avoid self-interruption
        self._barge_in_rms_threshold_processing = 0.010  # Sensitive threshold during LLM/task processing

        self._wake_response_text = "Yes?"
        self._wake_response_enabled = True
        self._last_wake_ack_time = 0.0
        self._wake_ack_debounce_seconds = 2.5
        self._wake_ack_index = 0
        self._activation_audio_buffer: List[np.ndarray] = []
        self._session_frame_count = 0
        self._last_session_diag_time = 0.0
        try:
            from config.settings import load_settings
            ww_cfg = load_settings().get("wake_words", {})
            self._wake_response_text = ww_cfg.get("wake_response_text", "Yes?")
            self._wake_response_enabled = ww_cfg.get("wake_response_enabled", True)
        except Exception:
            pass

        # Subscribe to TTS and Task events for state transitions
        self._subscribe_lifecycle_events()
        with _cs_lock:
            _ACTIVE_CONVERSATION_SESSIONS.add(self)

    def _subscribe_lifecycle_events(self) -> None:
        owner = f"conv_session:{id(self)}"
        try:
            from events.bus import get_event_bus
            bus = get_event_bus()
            if bus:
                bus.subscribe("TTS_STARTED", self._on_tts_started, owner_id=owner)
                bus.subscribe("TTS_PLAYING", self._on_tts_started, owner_id=owner)
                bus.subscribe("TTS_COMPLETED", self._on_tts_completed, owner_id=owner)
                bus.subscribe("TTS_INTERRUPTED", self._on_tts_completed, owner_id=owner)
                bus.subscribe("TTS_FAILED", self._on_tts_completed, owner_id=owner)
                bus.subscribe("TASK_COMPLETED", self._on_task_finished, owner_id=owner)
                bus.subscribe("TASK_FAILED", self._on_task_finished, owner_id=owner)
                bus.subscribe("TASK_CANCELLED", self._on_task_finished, owner_id=owner)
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
                logger.warning(
                    "[SESSION] Watchdog timeout in PROCESSING (15s) -> resetting conversation state to WAITING_FOR_USER without cancelling background task execution."
                )
                self._transition_to_waiting_for_user()

    def _on_task_finished(self, event_type: str, data: Any) -> None:
        with self._lock:
            # Stale task protection: ignore completion events from older requests if a newer request is active
            if isinstance(data, dict):
                req_id = data.get("request_id")
                if req_id and self._active_request_id and req_id != self._active_request_id:
                    logger.debug(f"[SESSION] Ignoring stale task completion from req_id={req_id} (active={self._active_request_id})")
                    return

            if self._active_turn_id:
                task_id = data.get("task_id") if isinstance(data, dict) else None
                status = "COMPLETED" if "COMPLETED" in event_type else ("FAILED" if "FAILED" in event_type else "CANCELLED")
                self.session_context.complete_turn(
                    turn_id=self._active_turn_id,
                    task_id=task_id,
                    response_status=status,
                )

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
            self.session_context.current_state = new_state.value
            self.session_context.last_activity_at = time.time()
            emit_event("SESSION_STATE_CHANGED", {
                "session_id": self.session_id,
                "turn_id": self._active_turn_id,
                "request_id": self._active_request_id,
                "state": new_state.value,
                "previous_state": old_state.value,
            })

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
            self._turn_epoch += 1
            self._cancel_inactivity_timer()
            self._cancel_processing_watchdog()
            try:
                from events.bus import get_event_bus
                bus = get_event_bus()
                if bus:
                    bus.unsubscribe_owner(f"conv_session:{id(self)}")
            except Exception:
                pass
            if self.audio_input_runtime:
                self.audio_input_runtime.remove_consumer("ConversationSession")
            self._is_active = False
            self._set_state(ConversationSessionState.IDLE)
            if self.wake_detector and hasattr(self.wake_detector, "stop"):
                self.wake_detector.stop()

    def _get_next_wake_ack(self) -> str:
        """Returns rotating natural acknowledgement or configured custom phrase."""
        if self._wake_response_text and self._wake_response_text not in ("Yes?", "Yes Reddy?", "Yes", "I'm listening. What do you need?"):
            return self._wake_response_text
        ack = NATURAL_WAKE_ACKS[self._wake_ack_index % len(NATURAL_WAKE_ACKS)]
        self._wake_ack_index += 1
        return ack

    def activate(self, async_ack: Optional[bool] = None) -> None:
        """
        Activates conversation session upon wake detection.
        Non-blocking by default when called from AudioInputRuntimeCaptureThread to
        prevent freezing physical microphone streaming.
        """
        with self._lock:
            if self.state != ConversationSessionState.IDLE:
                logger.debug(f"[WAKE_TRACE] Wake ignored: session currently in {self.state.value}")
                return

            now = time.time()
            if (now - self._last_wake_ack_time) < self._wake_ack_debounce_seconds:
                logger.info(
                    f"[WAKE_TRACE] DEBOUNCE_SUPPRESSED duplicate wake event ({now - self._last_wake_ack_time:.2f}s < {self._wake_ack_debounce_seconds}s)"
                )
                return
            self._last_wake_ack_time = now

            if self.wake_detector:
                if hasattr(self.wake_detector, "reset"):
                    try:
                        self.wake_detector.reset()
                    except TypeError:
                        try:
                            self.wake_detector.reset(clear_preprocessor=False)
                        except Exception:
                            pass
                    except Exception:
                        pass
                elif hasattr(self.wake_detector, "reset_scores"):
                    try:
                        self.wake_detector.reset_scores()
                    except Exception:
                        pass

            logger.info("[WAKE_TRACE] WAKE_ACCEPTED IDLE -> ACTIVATING")
            self._set_state(ConversationSessionState.ACTIVATING)
            self._cancel_inactivity_timer()
            self._activation_audio_buffer.clear()

            emit_event("WAKE_WORD_DETECTED", {
                "session_id": self.session_id,
                "timestamp": now,
                "wake_word": "hey_sam",
            })

            should_async = async_ack
            if should_async is None:
                should_async = (threading.current_thread().name == "AudioInputRuntimeCaptureThread")

            if should_async:
                threading.Thread(
                    target=self._run_activation_sequence,
                    name="ConversationActivationThread",
                    daemon=True,
                ).start()
            else:
                self._run_activation_sequence_sync()

    def _run_activation_sequence(self) -> None:
        """Executes wake acknowledgement and transitions to ACTIVE_LISTENING asynchronously."""
        ack_text = self._get_next_wake_ack()
        ack_start = time.time()
        logger.info(f'[WAKE_TRACE] ACK_PLAYBACK_START (async) text="{ack_text}"')

        if self._wake_response_enabled and ack_text:
            try:
                from interaction.voice.speak import speak
                completed = threading.Event()
                speak(ack_text, completed_event=completed, request_id="WAKE-ACK")
                if hasattr(speak, "mock_calls") or hasattr(speak, "assert_called"):
                    if not completed.is_set():
                        completed.set()
                completed.wait(timeout=2.5)
            except Exception as exc:
                logger.debug(f"[WAKE_TRACE] Wake response speak error: {exc}")

        ack_duration = time.time() - ack_start
        logger.info(f"[WAKE_TRACE] ACK_PLAYBACK_DONE (async) duration={ack_duration:.2f}s")
        self._complete_activation()

    def _run_activation_sequence_sync(self) -> None:
        """Executes wake acknowledgement and transitions to ACTIVE_LISTENING synchronously."""
        ack_text = self._get_next_wake_ack()
        ack_start = time.time()
        logger.info(f'[WAKE_TRACE] ACK_PLAYBACK_START (sync) text="{ack_text}"')

        if self._wake_response_enabled and ack_text:
            try:
                from interaction.voice.speak import speak
                completed = threading.Event()
                speak(ack_text, completed_event=completed, request_id="WAKE-ACK")
                if hasattr(speak, "mock_calls") or hasattr(speak, "assert_called"):
                    if not completed.is_set():
                        completed.set()
                completed.wait(timeout=2.0)
            except Exception as exc:
                logger.debug(f"[WAKE_TRACE] Wake response speak error: {exc}")

        ack_duration = time.time() - ack_start
        logger.info(f"[WAKE_TRACE] ACK_PLAYBACK_DONE (sync) duration={ack_duration:.2f}s")
        self._complete_activation()

    def _complete_activation(self) -> None:
        """Transitions from ACTIVATING to ACTIVE_LISTENING, preserving buffered pre-roll audio."""
        with self._lock:
            if self.state != ConversationSessionState.ACTIVATING:
                logger.debug(f"[WAKE_TRACE] Activation completion skipped: current state is {self.state.value}")
                return

            logger.info("[WAKE_TRACE] ACTIVATING -> ACTIVE_LISTENING")
            self._set_state(ConversationSessionState.ACTIVE_LISTENING)
            self.turn_manager.start_turn()
            self._turn_audio_chunks.clear()

            buffered = list(self._activation_audio_buffer)
            self._activation_audio_buffer.clear()

            speech_detected = False
            for chunk in buffered:
                boundary = self.turn_manager.process_chunk(chunk)
                if (boundary == "SPEAKING") or self.turn_manager.is_speaking():
                    speech_detected = True

            if speech_detected:
                logger.info(f"[WAKE_TRACE] Preserved speech detected during ACK playback ({len(buffered)} frames) -> TRANSCRIBING")
                self._cancel_inactivity_timer()
                self._set_state(ConversationSessionState.TRANSCRIBING)
                for pre in self.turn_manager.get_pre_roll():
                    self._turn_audio_chunks.append(pre.copy())
                self._turn_audio_chunks.extend(buffered)
            else:
                self._start_inactivity_timer()

    def on_audio_frame(self, frame: np.ndarray, rms: float) -> None:
        """
        Processes a single 16kHz mono audio frame (80ms / 1280 samples)
        streamed by AudioInputRuntime.
        """
        now = time.time()
        self._session_frame_count += 1
        if (now - self._last_session_diag_time) >= 5.0:
            self._last_session_diag_time = now
            logger.debug(
                f"[SESSION_AUDIO_DIAGNOSTIC] state={self.state.value} frames={self._session_frame_count} "
                f"rms={rms:.4f} wake_active={self.state == ConversationSessionState.IDLE} "
                f"activation_buf_len={len(self._activation_audio_buffer)}"
            )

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

            # 1b. ACTIVATING: Pre-roll audio preservation while wake acknowledgement plays
            if current_state == ConversationSessionState.ACTIVATING:
                self._activation_audio_buffer.append(frame.copy())
                if len(self._activation_audio_buffer) > 35:  # ~2.8s cap
                    self._activation_audio_buffer.pop(0)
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

            # 4. PROCESSING or SPEAKING: Assistant is thinking or responding (Barge-In Monitoring)
            if current_state in (ConversationSessionState.PROCESSING, ConversationSessionState.SPEAKING):
                is_speaking_state = (current_state == ConversationSessionState.SPEAKING)

                # Check if physical TTS playback is active
                is_playback_active = False
                try:
                    from services.tts_service import get_tts_service
                    tts_svc = get_tts_service()
                    if tts_svc and (tts_svc.is_playback_active() or tts_svc.is_speaking()):
                        is_playback_active = True
                except Exception:
                    pass

                # Self-interruption protection (Part 2 & Part 3)
                rms_thresh = self._barge_in_rms_threshold_speaking if (is_speaking_state or is_playback_active) else self._barge_in_rms_threshold_processing

                vad_detected = self.turn_manager.detect_speech_chunk(frame)
                if is_speaking_state or is_playback_active:
                    frame_has_speech = (vad_detected and rms >= rms_thresh) or (rms >= 0.035)
                else:
                    frame_has_speech = vad_detected or (rms >= rms_thresh)

                if frame_has_speech:
                    self._barge_in_consecutive_frames += 1
                else:
                    self._barge_in_consecutive_frames = 0

                if self._barge_in_consecutive_frames >= self._barge_in_min_frames:
                    logger.info(
                        f"[SESSION] Barge-in detected during {current_state.value} "
                        f"(frames={self._barge_in_consecutive_frames}, rms={rms:.4f})"
                    )
                    self._handle_barge_in(frame)
                return

    def trigger_barge_in(self, frame: Optional[np.ndarray] = None) -> None:
        """Programmatic barge-in trigger (used by voice runtime and tests)."""
        with self._lock:
            if self.state in (ConversationSessionState.SPEAKING, ConversationSessionState.PROCESSING):
                dummy_frame = frame if frame is not None else np.zeros(1280, dtype=np.float32)
                self._handle_barge_in(dummy_frame)

    def _handle_barge_in(self, trigger_frame: np.ndarray) -> None:
        """
        Executes immediate, real-time speech barge-in interruption:
        1. Transitions to INTERRUPTING.
        2. Emits VOICE_BARGE_IN_DETECTED.
        3. Invalidates active conversational generation and cancels speech-scoped token.
        4. Halts active TTS playback immediately.
        5. Leaves independent background tasks untouched (task cancellation is explicit).
        6. Preserves session continuity and transitions to TRANSCRIBING for the new turn.
        """
        old_state = self.state
        interrupted_turn_id = self._active_turn_id
        interrupted_req_id = self._active_request_id
        self._turn_epoch += 1

        self._set_state(ConversationSessionState.INTERRUPTING)
        self._cancel_inactivity_timer()
        self._cancel_processing_watchdog()
        self._barge_in_consecutive_frames = 0

        emit_event("VOICE_BARGE_IN_DETECTED", {
            "session_id": self.session_id,
            "turn_id": interrupted_turn_id,
            "request_id": interrupted_req_id,
            "previous_state": old_state.value,
            "timestamp": time.time(),
        })

        if self.session_context:
            self.session_context.invalidate_generation(
                turn_id=interrupted_turn_id,
                reason="User speech barge-in",
            )
        emit_event("VOICE_RESPONSE_INTERRUPTED", {
            "session_id": self.session_id,
            "turn_id": interrupted_turn_id,
            "reason": "user_barge_in",
        })

        try:
            from interaction.voice.speak import interrupt_speech
            interrupt_speech()
        except Exception as se:
            logger.debug(f"[ConversationSession] TTS interrupt error: {se}")

        pre_roll = [pre.copy() for pre in self.turn_manager.get_pre_roll()]
        self.turn_manager.reset()
        self.turn_manager.start_turn()
        self._turn_audio_chunks.clear()

        for pre in pre_roll:
            self._turn_audio_chunks.append(pre)
        self._turn_audio_chunks.append(trigger_frame.copy())
        # Seed the TurnManager with the trigger frame so it registers ongoing speech
        self.turn_manager.process_chunk(trigger_frame, is_speech=True)

        logger.info("[SESSION] INTERRUPTING -> TRANSCRIBING (capturing new turn)")
        self._set_state(ConversationSessionState.TRANSCRIBING)

    def _process_turn_async(self, audio_data: np.ndarray) -> None:
        """Transcribes speech and routes input through UnifiedInputPipeline."""
        logger.info("[STT] Starting transcription")
        provider = self.stt_router.get_provider()
        transcript = provider.transcribe(audio_data)
        clean_text = (transcript or "").strip()
        logger.info(f'[STT] Transcript received: "{clean_text}"')

        action = None
        wake_detector_to_reset = None
        submission_text = ""
        turn_id = None
        req_id = None
        expected_epoch = None
        expected_gen_id = None

        with self._lock:
            expected_epoch = self._turn_epoch
            if not clean_text:
                logger.debug("[ConversationSession] Empty transcription received; returning to WAITING_FOR_USER.")
                self._transition_to_waiting_for_user()
                return

            # Explicit conversation stop commands
            lower = clean_text.lower().rstrip(".!?,")
            if lower in ("stop listening", "goodbye sam", "that's all", "bye", "goodbye", "exit", "quit"):
                logger.info(f'[SESSION] Explicit conversation exit: "{clean_text}"')
                self._turn_epoch += 1
                expected_epoch = self._turn_epoch
                self._set_state(ConversationSessionState.IDLE)
                logger.info("[SESSION] WAITING_FOR_USER -> IDLE")
                wake_detector_to_reset = self.wake_detector
                action = "EXIT"
            else:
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
                    from events.user_stream import emit_user_event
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
                    action = "ATTN"
                else:
                    # ACCEPT — assign turn/request IDs and generation token under lock before releasing lock
                    self._turn_count += 1
                    self._turn_epoch += 1
                    expected_epoch = self._turn_epoch
                    turn_id = generate_turn_id(f"turn_{self.session_id}_{self._turn_count}")
                    req_id = generate_request_id(f"req_{self.session_id}_{self._turn_count}")
                    self._active_turn_id = turn_id
                    self._active_request_id = req_id
                    if self.session_context is not None and hasattr(self.session_context, "create_generation"):
                        expected_gen_id, _ = self.session_context.create_generation(turn_id=turn_id)
                    action = "SUBMIT"

        # Executed outside self._lock so barge-in, interrupt(), and state readers never deadlock behind TTS or MainAgent
        if action == "EXIT":
            if self._wake_response_enabled:
                try:
                    from interaction.voice.speak import speak
                    speak("Goodbye!", request_id="CONV-EXIT")
                except Exception:
                    pass
            if wake_detector_to_reset:
                if hasattr(wake_detector_to_reset, "reset_scores"):
                    wake_detector_to_reset.reset_scores()
                elif hasattr(wake_detector_to_reset, "reset"):
                    wake_detector_to_reset.reset(clear_preprocessor=False)
            return

        if action == "ATTN":
            with self._lock:
                if self._turn_epoch != expected_epoch:
                    return
            try:
                from interaction.voice.speak import speak
                speak("Yes, I'm here.", request_id="ATTN-ACK")
            except Exception:
                pass
            with self._lock:
                if self._turn_epoch == expected_epoch:
                    self._transition_to_waiting_for_user()
            return

        # Evaluate via Layer-1 Voice Intent Router outside session lock
        inter_type = None
        inter_meta = {}
        try:
            from interaction.routing import get_layer1_intent_router
            l1_router = get_layer1_intent_router()
            interaction_decision = l1_router.classify(
                text=submission_text,
                session_context=self.session_context,
                turn_id=turn_id,
                metadata={"request_id": req_id},
            )
            inter_type = interaction_decision.interaction_type.value
            inter_meta = {"interaction_decision": interaction_decision.to_dict()}
        except Exception as le:
            logger.debug(f"[ConversationSession] Layer1IntentRouter notice: {le}")

        with self._lock:
            if (
                self._turn_epoch != expected_epoch
                or self._active_turn_id != turn_id
                or self.state == ConversationSessionState.INTERRUPTING
                or (
                    expected_gen_id is not None
                    and hasattr(self.session_context, "is_generation_valid")
                    and not self.session_context.is_generation_valid(turn_id, expected_gen_id)
                )
            ):
                logger.info(
                    f"[ConversationSession] Discarding stale turn '{turn_id}' invalidated across lock-free boundary."
                )
                return

            self.session_context.create_turn(
                turn_id=turn_id,
                user_transcript=clean_text,
                normalized_transcript=submission_text,
                interaction_type=inter_type,
                source="VOICE",
                metadata=inter_meta,
            )
            if expected_gen_id is not None:
                for t in reversed(self.session_context.turns):
                    if t.turn_id == turn_id:
                        t.generation_id = expected_gen_id
                        break

            logger.info(
                f'[INPUT] UnifiedInputPipeline.submit(source="VOICE", len={len(submission_text)}, request_id="{req_id}")'
            )
            logger.info("[SESSION] ACTIVE_LISTENING -> PROCESSING")
            self._set_state(ConversationSessionState.PROCESSING)
            self._start_processing_watchdog()

        with self._lock:
            if (
                self._turn_epoch != expected_epoch
                or self._active_turn_id != turn_id
                or (
                    expected_gen_id is not None
                    and hasattr(self.session_context, "is_generation_valid")
                    and not self.session_context.is_generation_valid(turn_id, expected_gen_id)
                )
            ):
                logger.info(
                    f"[ConversationSession] Skipping pipeline submission for invalidated turn '{turn_id}'."
                )
                return

        # Submit to UnifiedInputPipeline outside self._lock
        self._submit_to_pipeline(submission_text, turn_id=turn_id, request_id=req_id)

    def _submit_to_pipeline(self, text: str, turn_id: Optional[str] = None, request_id: Optional[str] = None) -> str:
        """Submits transcribed user command to UnifiedInputPipeline."""
        t_id = turn_id or self._active_turn_id or f"turn_{self._turn_count}"
        r_id = request_id or self._active_request_id or generate_request_id()

        active_turn = None
        for t in reversed(self.session_context.turns):
            if t.turn_id == t_id:
                active_turn = t
                break

        inter_dec = active_turn.metadata.get("interaction_decision") if (active_turn and active_turn.metadata) else None
        inter_type = active_turn.interaction_type if active_turn else None

        meta = {
            "session_id": self.session_id,
            "conversation_id": self.conversation_id,
            "turn_id": t_id,
            "request_id": r_id,
            "conversation_mode": True,
            "session_context": self.session_context,
            "turn_context": active_turn,
            "interaction_decision": inter_dec,
            "interaction_type": inter_type,
            "execution_identity": ExecutionIdentity(
                request_id=r_id,
                session_id=self.session_id,
                turn_id=t_id,
            ),
        }

        if self._agent_input_sink is not None:
            return self._agent_input_sink(text, meta)

        try:
            from interaction.input_pipeline import get_unified_pipeline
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
            if self._active_turn_id:
                self.session_context.complete_turn(turn_id=self._active_turn_id)
            if self.state in (ConversationSessionState.SPEAKING, ConversationSessionState.PROCESSING):
                self._transition_to_waiting_for_user()

    @property
    def conversation_history(self) -> List[Dict[str, Any]]:
        """Delegates to authoritative SessionContext conversation history."""
        return self.session_context.conversation_history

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
        """Handles inactivity timeout; transitions back to IDLE without destroying audio preprocessor."""
        with self._lock:
            if self.state in (ConversationSessionState.WAITING_FOR_USER, ConversationSessionState.ACTIVE_LISTENING):
                logger.info(f"[SESSION] Inactivity timeout ({self.inactivity_timeout_seconds}s)")
                logger.info(f"[SESSION_TRACE] {self.state.value} -> IDLE (wake scores reset, audio preprocessor preserved)")
                self._set_state(ConversationSessionState.IDLE)
                self.turn_manager.reset()
                self._turn_audio_chunks.clear()
                self._activation_audio_buffer.clear()
                if self.wake_detector:
                    if hasattr(self.wake_detector, "reset_scores"):
                        self.wake_detector.reset_scores()
                    elif hasattr(self.wake_detector, "reset"):
                        self.wake_detector.reset(clear_preprocessor=False)


_global_conversation_session: Optional[ConversationSession] = None
_ACTIVE_CONVERSATION_SESSIONS: "weakref.WeakSet[ConversationSession]" = weakref.WeakSet()
_cs_lock = threading.RLock()


def get_conversation_session() -> ConversationSession:
    """Returns singleton ConversationSession instance."""
    global _global_conversation_session
    if _global_conversation_session is None:
        with _cs_lock:
            if _global_conversation_session is None:
                _global_conversation_session = ConversationSession()
    return _global_conversation_session


def reset_conversation_session() -> None:
    """Stops and resets every live ConversationSession instance cleanly."""
    global _global_conversation_session
    with _cs_lock:
        sessions = list(_ACTIVE_CONVERSATION_SESSIONS)
        if _global_conversation_session is not None:
            sessions.append(_global_conversation_session)
        _global_conversation_session = None
    for sess in sessions:
        try:
            sess.stop()
        except Exception:
            pass
