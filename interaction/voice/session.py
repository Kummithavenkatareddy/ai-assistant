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
import re
import time
import uuid
import threading
import weakref
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from typing import Optional, List, Dict, Any, Callable, Tuple
import numpy as np

from logs.logger import logger
from events.state import emit_event, extract_event_payload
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
    MUTED = "MUTED"
    ERROR = "ERROR"
    STOPPED = "STOPPED"


NATURAL_WAKE_ACKS: List[str] = [
    "I'm listening.",
    "I'm here.",
    "Go ahead.",
]

_runtime_status_resolver: Optional[Callable[[], Tuple[int, bool]]] = None


def register_runtime_status_resolver(
    resolver: Optional[Callable[[], Tuple[int, bool]]],
) -> None:
    """Bind a callback returning (runtime_generation, is_shutdown) without importing bootstrap."""
    global _runtime_status_resolver
    _runtime_status_resolver = resolver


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
        
        # Continuous conversation after wakeword is default (optional inactivity timeout only when configured/enabled)
        if inactivity_timeout_seconds is not None:
            self.inactivity_timeout_seconds = float(inactivity_timeout_seconds)
        else:
            from config.settings import load_settings
            ww_cfg = load_settings().get("wake_words", {})
            env_timeout = os.getenv("CONVERSATION_IDLE_TIMEOUT") or os.getenv("SAM_CONVERSATION_TIMEOUT")
            if env_timeout is not None:
                self.inactivity_timeout_seconds = float(env_timeout)
            elif bool(ww_cfg.get("inactivity_timeout_enabled", False)):
                self.inactivity_timeout_seconds = float(ww_cfg.get("conversation_mode_timeout") or 0.0)
            else:
                self.inactivity_timeout_seconds = 0.0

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
        self._max_turn_chunks: int = 375  # Bounded 30.0s @ 80ms/frame
        self._idle_pre_roll: "deque[np.ndarray]" = deque(maxlen=6)  # ~480ms pre-roll around wake transition
        self._turn_count = 0
        self._turn_epoch = 0
        self._stt_generation = 0
        self._response_generation = 0
        self._active_turn_id: Optional[str] = None
        self._active_request_id: Optional[str] = None
        self._active_generation_id: Optional[str] = None
        self._active_turn_cancellation_token: Optional[Any] = None
        self._active_playback_request_id: Optional[str] = None
        self._submitted_requests: Dict[str, Dict[str, Any]] = {}
        self._task_to_request: Dict[str, str] = {}
        self._announced_task_outcomes: "deque[str]" = deque(maxlen=64)
        self._pending_task_notifications: "deque[Tuple[str, str]]" = deque(maxlen=8)
        self._client_session_id: Optional[str] = None
        self._recoverable_error: Optional[str] = None
        self._is_active = False
        self._last_audio_emit_time = 0.0
        self.runtime_generation = self._resolve_runtime_generation()

        # Echo suppression & privacy-safe monotonic latency counters
        self._recent_tts_utterances: List[Tuple[str, float]] = []
        self._last_tts_end_mono: float = 0.0
        self._last_tts_recorded_mono: float = 0.0
        self._last_barge_in_mono: float = 0.0
        self._echo_decay_seconds: float = 1.8
        self._turn_onset_mono: Optional[float] = None
        self._turn_endpoint_mono: Optional[float] = None
        self._wake_detected_mono: Optional[float] = None
        self._first_partial_mono: Optional[float] = None
        self._barge_in_detected_mono: Optional[float] = None
        self._voice_metrics: Dict[str, Any] = {
            "duplicate_admissions_prevented": 0,
            "self_echo_rejected": 0,
            "quality_gate_rejected": 0,
            "barge_in_count": 0,
            "partial_transcripts_emitted": 0,
        }

        # Streaming STT integration (config-selectable: final_only [NPU default], adaptive, fixed_0_8s)
        from providers.stt.streaming_stt import StreamingSTTEngine
        self._partial_stt_mode = "final_only"
        self._enable_streaming_partials = False
        try:
            from config.settings import load_settings
            stt_cfg = load_settings().get("stt", {}) or {}
            mode_val = str(stt_cfg.get("partial_mode", "final_only")).strip().lower()
            if mode_val in ("fixed_0_8s", "adaptive", "final_only"):
                self._partial_stt_mode = mode_val
                self._enable_streaming_partials = (mode_val != "final_only")
        except Exception:
            pass
        self._streaming_stt = StreamingSTTEngine(
            stt_backend=None,
            partial_interval_samples=12800,
            min_partial_samples=12800,
            max_buffer_seconds=30.0,
            adaptive=(self._partial_stt_mode == "adaptive"),
            on_partial=self._on_streaming_partial,
        )
        self._partial_stt_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="sam-voice-partial",
        )
        self._partial_stt_in_flight = False
        self._enable_notifications_in_test = False

        # Real-Time Barge-In Tracking (Phase 3 / 10R-C)
        self._barge_in_consecutive_frames = 0
        self._barge_in_min_frames = 2  # ~160ms of continuous speech during SPEAKING
        self._barge_in_min_frames_processing = 3  # ~240ms of continuous speech during PROCESSING to reject clicks/noise
        self._barge_in_rms_threshold_speaking = 0.020  # Elevated threshold during TTS playback to avoid self-interruption
        self._barge_in_rms_threshold_processing = 0.018  # Reject low-level room bleed/mic pops during PROCESSING

        self._wake_response_text = "Yes?"
        self._wake_response_enabled = True
        self._last_wake_ack_time = 0.0
        self._last_wake_ack_mono = 0.0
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

    @staticmethod
    def _resolve_runtime_generation() -> int:
        resolver = _runtime_status_resolver
        if resolver is None:
            return 0
        try:
            gen, _is_down = resolver()
            return int(gen or 0)
        except Exception:
            return 0

    def is_runtime_current(self) -> bool:
        """Return True unless runtime shut down or a newer global AppRuntime superseded it."""
        if self.runtime_generation == 0:
            return True
        resolver = _runtime_status_resolver
        if resolver is None:
            return True
        try:
            gen, is_down = resolver()
            if is_down:
                return False
            if int(gen or 0) == 0:
                return True
            return int(gen or 0) == self.runtime_generation
        except Exception:
            return True

    def get_voice_metrics_snapshot(self) -> Dict[str, Any]:
        """Returns privacy-safe bounded telemetry without raw PCM or full private transcripts."""
        with self._lock:
            return {
                "session_id": self.session_id,
                "runtime_generation": self.runtime_generation,
                "state": self.state.value,
                "turn_count": self._turn_count,
                "turn_epoch": self._turn_epoch,
                "stt_generation": self._stt_generation,
                "response_generation": self._response_generation,
                "buffered_turn_chunks": len(self._turn_audio_chunks),
                "idle_pre_roll_chunks": len(self._idle_pre_roll),
                "stt_buffer_samples": self._streaming_stt.buffer_samples,
                "stt_in_flight": self._streaming_stt.in_flight_count,
                **dict(self._voice_metrics),
            }

    def record_assistant_speech(self, text: str) -> None:
        """Records assistant spoken text into bounded echo-suppression window."""
        clean = re.sub(r"[^\w\s]", " ", (text or "").lower()).strip()
        clean = " ".join(clean.split())
        if not clean:
            return
        now = time.monotonic()
        with self._lock:
            self._last_tts_recorded_mono = now
            self._recent_tts_utterances = [
                (phrase, exp) for (phrase, exp) in self._recent_tts_utterances
                if exp > now
            ][-8:]
            self._recent_tts_utterances.append((clean, now + self._echo_decay_seconds + 15.0))

    def _is_self_echo(self, transcript: str) -> bool:
        """Detects whether a recognized phrase matches SAM's own recent/ongoing speech."""
        clean = re.sub(r"[^\w\s]", " ", (transcript or "").lower()).strip()
        clean = " ".join(clean.split())
        if not clean:
            return False

        now = time.monotonic()
        speaking_or_decay = False
        try:
            from services.tts_service import get_tts_service
            tts_svc = get_tts_service()
            if tts_svc and tts_svc.is_speaking_or_cooldown(cooldown_sec=self._echo_decay_seconds):
                speaking_or_decay = True
        except Exception:
            pass

        with self._lock:
            recent_valid = [
                (spoken, exp) for (spoken, exp) in self._recent_tts_utterances
                if exp > now
            ]
            self._recent_tts_utterances = recent_valid
            if (
                (now - self._last_tts_end_mono) <= (self._echo_decay_seconds + 4.0)
                or (now - self._last_tts_recorded_mono) <= (self._echo_decay_seconds + 12.0)
                or self.state == ConversationSessionState.SPEAKING
            ):
                speaking_or_decay = True
            if not speaking_or_decay and not recent_valid:
                return False

            words = set(clean.split())
            if not words:
                return False
            for spoken, _exp in recent_valid:
                # Exact match of SAM's own speech within the bounded echo window (even after long STT capture).
                if clean == spoken:
                    return True
                if not speaking_or_decay:
                    continue
                if len(words) >= 3 and clean in spoken:
                    return True
                spoken_words = set(spoken.split())
                if spoken_words and len(words) >= 3:
                    overlap = len(words & spoken_words) / float(len(words))
                    if overlap >= 0.78:
                        return True
        return False

    def _on_streaming_partial(self, event: Any) -> None:
        """Publishes strictly observational PARTIAL_TRANSCRIPT events (never admits tasks)."""
        with self._lock:
            if not self._is_active or self.state not in (
                ConversationSessionState.TRANSCRIBING,
                ConversationSessionState.ACTIVE_LISTENING,
            ):
                return
            meta = dict(getattr(event, "metadata", None) or {})
            ev_gen = meta.get("stt_generation")
            if ev_gen is not None and ev_gen != self._stt_generation:
                return
            if self._first_partial_mono is None and self._turn_onset_mono is not None:
                self._first_partial_mono = time.perf_counter()
            self._voice_metrics["partial_transcripts_emitted"] += 1

        emit_event("PARTIAL_TRANSCRIPT", {
            "session_id": self.session_id,
            "turn_id": getattr(event, "turn_id", ""),
            "text": getattr(event, "text", ""),
            "is_final": False,
            "observational_only": True,
            "latency_sec": round(float(getattr(event, "latency_sec", 0.0)), 4),
            "streaming_mode": (getattr(event, "metadata", None) or {}).get("streaming_mode", "chunked_retranscription"),
        })

    def set_muted(self, muted: bool) -> None:
        """Synchronizes explicit mute state without disturbing background orchestration tasks."""
        with self._lock:
            if muted:
                self._turn_epoch += 1
                self._stt_generation += 1
                self._response_generation += 1
                try:
                    from interaction.voice.tts import get_tts_runtime  # noqa: PLC0415
                    get_tts_runtime().invalidate_generation(self.session_id, self._response_generation)
                except Exception:
                    pass
                if self._active_turn_cancellation_token is not None:
                    try:
                        self._active_turn_cancellation_token.cancel("Microphone muted")
                    except Exception:
                        pass
                    self._active_turn_cancellation_token = None
                self._cancel_inactivity_timer()
                self._streaming_stt.cancel()
                self._turn_audio_chunks.clear()
                self._activation_audio_buffer.clear()
                self._set_state(ConversationSessionState.MUTED, reason="mic_muted", owner="ConversationSession.set_muted")
            else:
                if self.state in (ConversationSessionState.MUTED, ConversationSessionState.ERROR):
                    self.turn_manager.reset()
                    self._set_state(ConversationSessionState.IDLE, reason="mic_unmuted_reset", owner="ConversationSession.set_muted")
                    if self.wake_detector and hasattr(self.wake_detector, "reset_scores"):
                        try:
                            self.wake_detector.reset_scores()
                        except Exception:
                            pass

    def report_recoverable_error(self, reason: str) -> None:
        """Enters recoverable ERROR state without cancelling independent background tasks."""
        with self._lock:
            self._recoverable_error = reason
            self._turn_epoch += 1
            self._stt_generation += 1
            self._streaming_stt.cancel()
            self._turn_audio_chunks.clear()
            self._set_state(ConversationSessionState.ERROR)
        emit_event("VOICE_RECOVERABLE_ERROR", {
            "session_id": self.session_id,
            "reason": reason,
        })

    def recover_from_error(self) -> None:
        """Recovers cleanly from recoverable audio/capture error back to wake monitoring."""
        with self._lock:
            self._recoverable_error = None
            if self.state != ConversationSessionState.ERROR:
                return
            self.turn_manager.reset()
            self._turn_audio_chunks.clear()
            self._activation_audio_buffer.clear()
            self._set_state(
                ConversationSessionState.IDLE,
                reason="recover_from_error",
                owner="ConversationSession.recover_from_error",
            )

    def on_transport_disconnected(self, client_session_id: Optional[str] = None) -> None:
        """Discards incomplete partial audio across WS drops without cancelling durable tasks."""
        with self._lock:
            self._turn_epoch += 1
            self._stt_generation += 1
            self._response_generation += 1
            self._cancel_inactivity_timer()
            self._streaming_stt.cancel()
            self._turn_audio_chunks.clear()
            self._activation_audio_buffer.clear()
            self._idle_pre_roll.clear()
            if self.state in (
                ConversationSessionState.ACTIVATING,
                ConversationSessionState.TRANSCRIBING,
                ConversationSessionState.INPUT_READY,
                ConversationSessionState.INTERRUPTING,
                ConversationSessionState.SPEAKING,
            ):
                self._set_state(ConversationSessionState.IDLE)
                self.turn_manager.reset()

    def recover_after_reconnect(self, client_session_id: Optional[str] = None) -> None:
        """Reconciles canonical session continuity after WS reconnect."""
        with self._lock:
            self._turn_epoch += 1
            self._stt_generation += 1
            if client_session_id:
                self._client_session_id = client_session_id
            self._streaming_stt.reset()
            self._turn_audio_chunks.clear()
            if self.state in (ConversationSessionState.ERROR, ConversationSessionState.INTERRUPTING):
                self.turn_manager.reset()
                self._set_state(ConversationSessionState.IDLE)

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
                bus.subscribe("TASK_ADMITTED", self._on_task_admitted, owner_id=owner)
                bus.subscribe("ORCHESTRATOR_TASK_FINALIZED", self._on_task_finished, owner_id=owner)
                bus.subscribe("TASK_COMPLETED", self._on_task_finished, owner_id=owner)
                bus.subscribe("TASK_FAILED", self._on_task_finished, owner_id=owner)
                bus.subscribe("TASK_CANCELLED", self._on_task_finished, owner_id=owner)
        except Exception:
            pass

    def _start_processing_watchdog(
        self,
        timeout: float = 22.0,
        *,
        expected_epoch: Optional[int] = None,
        expected_turn_id: Optional[str] = None,
    ) -> None:
        """Start processing watchdog strictly beyond MainAgent deadline + fallback settle margin."""
        self._cancel_processing_watchdog()
        epoch_snap = self._turn_epoch if expected_epoch is None else expected_epoch
        turn_snap = self._active_turn_id if expected_turn_id is None else expected_turn_id
        eff_timeout = max(22.0, float(timeout))
        self._processing_watchdog = threading.Timer(
            eff_timeout,
            self._on_processing_watchdog_timeout,
            kwargs={"expected_epoch": epoch_snap, "expected_turn_id": turn_snap, "timeout_s": eff_timeout},
        )
        self._processing_watchdog.daemon = True
        self._processing_watchdog.start()

    def _cancel_processing_watchdog(self) -> None:
        if self._processing_watchdog is not None:
            self._processing_watchdog.cancel()
            self._processing_watchdog = None

    def _on_processing_watchdog_timeout(
        self,
        expected_epoch: Optional[int] = None,
        expected_turn_id: Optional[str] = None,
        timeout_s: float = 22.0,
    ) -> None:
        cancel_tok = None
        with self._lock:
            if self.state != ConversationSessionState.PROCESSING:
                return
            if expected_epoch is not None and self._turn_epoch != expected_epoch:
                return
            if expected_turn_id is not None and self._active_turn_id != expected_turn_id:
                return
            logger.warning(
                f"[SESSION] Watchdog timeout in PROCESSING ({timeout_s:.1f}s) -> resetting conversation state to "
                f"WAITING_FOR_USER and cancelling stalled classification without cancelling background tasks."
            )
            self._turn_epoch += 1
            self._response_generation += 1
            cancel_tok = self._active_turn_cancellation_token
            self._active_turn_cancellation_token = None
            if self.session_context is not None and expected_turn_id:
                try:
                    self.session_context.invalidate_generation(
                        turn_id=expected_turn_id,
                        reason="Processing watchdog timeout",
                    )
                except Exception:
                    pass
            self._transition_to_waiting_for_user(reason="processing_watchdog_timeout")
        if cancel_tok is not None:
            try:
                cancel_tok.cancel("Processing watchdog timeout")
            except Exception:
                pass

    def _track_submitted_request_locked(self, req_id: str, turn_id: str, goal: str = "") -> None:
        if not req_id:
            return
        while len(self._submitted_requests) >= 64:
            oldest = next(iter(self._submitted_requests))
            old_rec = self._submitted_requests.pop(oldest, None)
            if isinstance(old_rec, dict) and old_rec.get("task_id"):
                self._task_to_request.pop(str(old_rec["task_id"]), None)
        self._submitted_requests[req_id] = {
            "turn_id": turn_id,
            "task_id": None,
            "goal": goal,
            "source": "VOICE",
            "admitted_announced": False,
        }

    def notify_task_admitted(
        self,
        request_id: Optional[str] = None,
        task_id: Optional[str] = None,
        *,
        goal: str = "",
        status: str = "",
    ) -> None:
        """Returns voice session promptly to WAITING_FOR_USER once a background task is durably admitted."""
        speak_ack: Optional[str] = None
        speak_req_id: Optional[str] = None
        speak_turn_id: Optional[str] = None
        speak_gen: Optional[int] = None
        with self._lock:
            if request_id and task_id:
                self._task_to_request[str(task_id)] = str(request_id)
                rec = self._submitted_requests.get(str(request_id))
                if isinstance(rec, dict):
                    rec["task_id"] = str(task_id)
                    if goal:
                        rec["goal"] = goal
            if request_id and self._active_request_id and request_id != self._active_request_id:
                return
            self._cancel_processing_watchdog()
            target_turn_id = self._active_turn_id
            if target_turn_id and task_id:
                try:
                    self.session_context.complete_turn(
                        turn_id=target_turn_id,
                        task_id=task_id,
                        response_status="ADMITTED",
                    )
                except Exception:
                    pass
            norm_status = (status or "").upper()
            if (
                request_id
                and request_id in self._submitted_requests
                and norm_status not in (
                    "REJECTED",
                    "FAILED",
                    "CANCELLED",
                    "WAITING_FOR_USER",
                    "CLARIFICATION_REQUIRED",
                    "WAITING_APPROVAL",
                )
                and not self._submitted_requests[request_id].get("admitted_announced")
            ):
                self._submitted_requests[request_id]["admitted_announced"] = True
                ack_goal = (goal or self._submitted_requests[request_id].get("goal") or "").strip()
                if ack_goal:
                    speak_ack = self._format_task_admitted_phrase(ack_goal)
                    speak_req_id = f"{request_id}-admit"
                    speak_turn_id = target_turn_id
                    speak_gen = self._response_generation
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
                    logger.info(
                        f"[SESSION] Background task admitted (task_id={task_id or ''}) -> WAITING_FOR_USER"
                    )
                    self._transition_to_waiting_for_user(reason="task_admitted_background")
        notifications_allowed = (not os.getenv("TESTING")) or bool(getattr(self, "_enable_notifications_in_test", False))
        if speak_ack and notifications_allowed:
            self._speak_notification_safe(
                speak_ack,
                request_id=speak_req_id,
                turn_id=speak_turn_id,
                response_generation=speak_gen,
            )

    @staticmethod
    def _pretty_app_label(raw_target: str) -> str:
        clean = " ".join((raw_target or "").strip().strip("\"'").rstrip(".!?,;:").split())
        if not clean:
            return "the application"
        known = {
            "notepad": "Notepad",
            "chrome": "Chrome",
            "google chrome": "Google Chrome",
            "whatsapp": "WhatsApp",
            "spotify": "Spotify",
            "vscode": "VS Code",
            "vs code": "VS Code",
            "calculator": "Calculator",
            "cmd": "Command Prompt",
            "powershell": "PowerShell",
            "terminal": "Terminal",
        }
        low = clean.lower()
        if low in known:
            return known[low]
        return clean.title() if len(clean.split()) <= 2 else clean

    @classmethod
    def _format_task_admitted_phrase(cls, goal: str) -> str:
        clean = " ".join((goal or "").strip().rstrip(".!?").split())
        if not clean:
            return "Working on that."
        m_open = re.match(r"^(?:please\s+)?(?:open|launch|start)\s+(.+)$", clean, re.IGNORECASE)
        if m_open:
            return f"On it: Open {cls._pretty_app_label(m_open.group(1))}."
        m_close = re.match(r"^(?:please\s+)?(?:close|quit|exit)\s+(.+)$", clean, re.IGNORECASE)
        if m_close:
            return f"On it: Close {cls._pretty_app_label(m_close.group(1))}."
        if len(clean) > 64:
            clean = clean[:61].rstrip() + "..."
        return f"On it: {clean}."

    @classmethod
    def _format_task_outcome_phrase(
        cls,
        *,
        outcome: str,
        goal: str,
        summary: str = "",
        reason: str = "",
    ) -> str:
        clean_goal = " ".join((goal or "").strip().rstrip(".!?").split())
        if len(clean_goal) > 60:
            clean_goal = clean_goal[:57].rstrip() + "..."
        clean_sum = " ".join((summary or "").strip().split())
        clean_reason = " ".join((reason or "").strip().split())
        out = (outcome or "").upper()
        m_open = re.match(r"^(?:please\s+)?(?:open|launch|start)\s+(.+)$", clean_goal, re.IGNORECASE) if clean_goal else None
        m_close = re.match(r"^(?:please\s+)?(?:close|quit|exit)\s+(.+)$", clean_goal, re.IGNORECASE) if clean_goal else None

        if out == "COMPLETED":
            if m_open and (not clean_sum or len(clean_sum) < 40 or clean_sum.lower().startswith("opened ")):
                return f"{cls._pretty_app_label(m_open.group(1))} is open."
            if m_close and (not clean_sum or len(clean_sum) < 40 or clean_sum.lower().startswith("closed ")):
                return f"{cls._pretty_app_label(m_close.group(1))} is closed."
            if clean_sum and not clean_sum.lower().startswith("task outcome:"):
                return clean_sum if clean_sum.endswith((".", "!", "?")) else f"{clean_sum}."
            return f"Done: {clean_goal}." if clean_goal else "Task complete."
        if out == "PARTIALLY_COMPLETED":
            detail = clean_sum or clean_reason or "some steps succeeded while others failed"
            return f"Partially completed {clean_goal or 'task'}: {detail}"
        if out == "OUTCOME_UNKNOWN":
            return f"I couldn't verify the result for {clean_goal or 'that task'}."
        if out == "CANCELLED":
            return f"Cancelled {clean_goal}." if clean_goal else "Task cancelled."
        if out == "WAITING_FOR_USER":
            if clean_sum and not clean_sum.lower().startswith("task outcome:"):
                return clean_sum
            return f"Waiting for your confirmation for {clean_goal or 'the task'}."
        detail = clean_reason or (clean_sum if clean_sum and not clean_sum.lower().startswith("task outcome:") else "")
        if m_open:
            app_lbl = cls._pretty_app_label(m_open.group(1))
            if detail and len(detail) <= 80:
                return f"I couldn't open {app_lbl}: {detail}"
            return f"I couldn't open {app_lbl}."
        if m_close:
            app_lbl = cls._pretty_app_label(m_close.group(1))
            return f"I couldn't close {app_lbl}."
        if detail and clean_goal:
            return f"I couldn't complete {clean_goal}: {detail}"
        if clean_goal:
            return f"I couldn't complete {clean_goal}."
        return "The task did not complete."

    def _speak_notification_safe(
        self,
        text: str,
        *,
        request_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        response_generation: Optional[int] = None,
    ) -> None:
        if not text or not text.strip():
            return
        try:
            from interaction.voice.speak import speak  # noqa: PLC0415
            speak(
                text,
                request_id=request_id or f"NOTIFY-{uuid.uuid4().hex[:8]}",
                session_id=self.session_id,
                turn_id=turn_id,
                response_generation=response_generation,
            )
        except Exception as exc:
            logger.debug(f"[ConversationSession] Spoken notification skipped: {exc}")

    def _on_task_admitted(self, event_type: str, data: Any) -> None:
        payload = extract_event_payload(data)
        if not payload:
            return
        ev_sess = payload.get("session_id")
        if ev_sess and ev_sess != self.session_id:
            return
        req_id = payload.get("request_id") or payload.get("correlation_id")
        task_id = payload.get("task_id")
        goal = str(payload.get("goal") or "")
        status = str(payload.get("status") or "").upper()
        if status in ("REJECTED", "FAILED") and self.state != ConversationSessionState.PROCESSING:
            return
        self.notify_task_admitted(
            request_id=str(req_id) if req_id else None,
            task_id=str(task_id) if task_id else None,
            goal=goal,
            status=status,
        )

    def _on_task_finished(self, event_type: str, data: Any) -> None:
        payload = extract_event_payload(data)
        notify_text: Optional[str] = None
        notify_req_id: Optional[str] = None
        notify_turn_id: Optional[str] = None
        notify_gen: Optional[int] = None
        with self._lock:
            ev_sess = payload.get("session_id")
            if ev_sess and ev_sess != self.session_id:
                return

            task_id = payload.get("task_id")
            task_id_str = str(task_id) if task_id else ""
            req_id = payload.get("request_id") or payload.get("correlation_id")
            if not req_id and task_id_str:
                req_id = self._task_to_request.get(task_id_str)
            req_id_str = str(req_id) if req_id else ""

            rec = self._submitted_requests.get(req_id_str) if req_id_str else None
            if rec is None and task_id_str:
                mapped_req = self._task_to_request.get(task_id_str)
                if mapped_req:
                    req_id_str = mapped_req
                    rec = self._submitted_requests.get(mapped_req)

            matches_active_turn = False
            if self._active_request_id:
                if req_id_str and req_id_str == str(self._active_request_id):
                    matches_active_turn = True
                elif task_id_str and self._task_to_request.get(task_id_str) == str(self._active_request_id):
                    matches_active_turn = True
            elif not req_id_str:
                matches_active_turn = True

            raw_outcome = str(payload.get("outcome") or "").upper()
            if "COMPLETED" in event_type or raw_outcome == "COMPLETED":
                status = "COMPLETED"
            elif "PARTIAL" in raw_outcome:
                status = "PARTIALLY_COMPLETED"
            elif "UNKNOWN" in raw_outcome:
                status = "OUTCOME_UNKNOWN"
            elif "WAITING" in raw_outcome:
                status = "WAITING_FOR_USER"
            elif "FAILED" in event_type or raw_outcome == "FAILED":
                status = "FAILED"
            else:
                status = "CANCELLED"

            target_turn_id = payload.get("turn_id") or (rec.get("turn_id") if isinstance(rec, dict) else None)
            if not target_turn_id and matches_active_turn:
                target_turn_id = self._active_turn_id

            if target_turn_id:
                try:
                    self.session_context.complete_turn(
                        turn_id=str(target_turn_id),
                        task_id=task_id_str or None,
                        response_status=status,
                    )
                except Exception:
                    pass

            if not matches_active_turn:
                logger.debug(
                    f"[SESSION] Cross-turn task completion isolated: event_req={req_id_str or 'unknown'} "
                    f"task_id={task_id_str or 'unknown'} (active_req={self._active_request_id}, state={self.state.value})"
                )
            elif self.state == ConversationSessionState.PROCESSING:
                self._cancel_processing_watchdog()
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
                    self._transition_to_waiting_for_user(reason=f"task_finished:{event_type}")

            # Deduplicated spoken terminal outcome notification for session-owned tasks
            # (both voice-initiated and typed-dock tasks), independent of mic mute state.
            dedup_key = f"{task_id_str or req_id_str}:{status}"
            is_known_session_task = bool(
                rec is not None
                or (task_id_str and task_id_str in self._task_to_request)
                or (ev_sess and ev_sess == self.session_id)
            )
            should_announce = (
                bool(self._is_active or is_known_session_task)
                and bool(task_id_str or rec is not None)
                and dedup_key not in self._announced_task_outcomes
                and (status != "CANCELLED" or rec is not None)
            )
            if should_announce:
                self._announced_task_outcomes.append(dedup_key)
                goal = str(payload.get("goal") or (rec.get("goal") if isinstance(rec, dict) else "") or "")
                summary = str(payload.get("summary") or "")
                err_det = payload.get("error_details") if isinstance(payload.get("error_details"), dict) else {}
                reason = str(err_det.get("error") or payload.get("error") or payload.get("reason") or "")
                phrase = self._format_task_outcome_phrase(
                    outcome=status,
                    goal=goal,
                    summary=summary,
                    reason=reason,
                )
                notif_id = f"NOTIFY-{task_id_str or uuid.uuid4().hex[:8]}"
                capturing_speech = (
                    self.state in (
                        ConversationSessionState.TRANSCRIBING,
                        ConversationSessionState.INPUT_READY,
                        ConversationSessionState.INTERRUPTING,
                        ConversationSessionState.ACTIVATING,
                    )
                    or self.turn_manager.is_speaking()
                )
                if capturing_speech or self.state == ConversationSessionState.PROCESSING:
                    self._pending_task_notifications.append((notif_id, phrase))
                else:
                    notify_text = phrase
                    notify_req_id = notif_id
                    notify_turn_id = str(target_turn_id) if target_turn_id else None
                    # Independent terminal task notifications MUST NEVER inherit a muted mic's
                    # invalidated response_generation (which silently drops speaker output!).
                    notify_gen = None

        notifications_allowed = (not os.getenv("TESTING")) or bool(getattr(self, "_enable_notifications_in_test", False))
        if notify_text and notifications_allowed:
            self._speak_notification_safe(
                notify_text,
                request_id=notify_req_id,
                turn_id=notify_turn_id,
                response_generation=notify_gen,
            )

    def _set_state(
        self,
        new_state: ConversationSessionState,
        *,
        reason: str = "",
        owner: str = "ConversationSession",
    ) -> None:
        with self._lock:
            if self.state == new_state:
                return
            if self.state == ConversationSessionState.PROCESSING and new_state != ConversationSessionState.PROCESSING:
                self._cancel_processing_watchdog()
            old_state = self.state
            self.state = new_state
            self.session_context.current_state = new_state.value
            self.session_context.last_activity_at = time.time()
            if new_state == ConversationSessionState.IDLE or old_state == ConversationSessionState.IDLE or reason:
                logger.info(
                    f"[SESSION_TRACE] {old_state.value} -> {new_state.value} "
                    f"reason={reason or 'unspecified'} owner={owner}"
                )
            emit_event("SESSION_STATE_CHANGED", {
                "session_id": self.session_id,
                "turn_id": self._active_turn_id,
                "request_id": self._active_request_id,
                "state": new_state.value,
                "previous_state": old_state.value,
                "reason": reason or "",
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
            self._stt_generation += 1
            self._response_generation += 1
            self._cancel_inactivity_timer()
            self._cancel_processing_watchdog()
            self._streaming_stt.cancel()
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
        try:
            self._partial_stt_executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def _get_next_wake_ack(self) -> str:
        """Returns rotating natural concise acknowledgement or configured custom phrase."""
        if self._wake_response_text and self._wake_response_text not in (
            "Yes?",
            "Yes Reddy?",
            "Yes",
            "I'm listening. What do you need?",
            "I'm listening.",
        ):
            return self._wake_response_text
        ack = NATURAL_WAKE_ACKS[self._wake_ack_index % len(NATURAL_WAKE_ACKS)]
        self._wake_ack_index += 1
        return ack

    def _trigger_conversation_model_warmup(self) -> None:
        """Pre-warms local conversational GPU model asynchronously on wake activation when policy permits."""
        if os.environ.get("TESTING", "").strip() == "1":
            return
        if os.environ.get("SAM_DISABLE_WAKE_WARMUP", "").strip() == "1":
            return
        try:
            from config.settings import is_external_local_endpoint_enabled, load_settings
            if is_external_local_endpoint_enabled():
                logger.debug("[ConversationSession] External local endpoint mode active; skipping in-process wake warmup.")
                return
            routing_cfg = load_settings().get("routing", {})
            policy = str(routing_cfg.get("local_conversation_prewarm", "on_wake")).strip().lower()
            if policy in ("false", "0", "off", "disabled", "never"):
                return
        except Exception:
            pass
        try:
            from interaction.voice.local_conversation_runtime import get_local_conversation_runtime
            rt = get_local_conversation_runtime()
            if hasattr(rt, "warmup_async"):
                rt.warmup_async(reason="wake_activation")
        except Exception as exc:
            logger.debug(f"[ConversationSession] Conversational warmup skipped: {exc}")

    def activate(self, async_ack: Optional[bool] = None, skip_spoken_ack: bool = False) -> None:
        """
        Activates conversation session upon wake detection or manual dock activation.
        When `skip_spoken_ack=True` (manual dock click), transitions immediately to command
        listening without feeding an "I'm here" spoken ack back into the microphone!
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
            self._last_wake_ack_mono = time.monotonic()
            self._wake_detected_mono = time.perf_counter()
            if not skip_spoken_ack:
                self.record_assistant_speech(self._get_next_wake_ack() if self._wake_response_enabled else "")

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

            if skip_spoken_ack:
                # Distinct event for explicit manual mic click — NEVER emit WAKE_WORD_DETECTED!
                logger.info("[WAKE_TRACE] MANUAL_ACTIVATE -> ACTIVE_LISTENING (spoken ack skipped)")
                emit_event("MANUAL_LISTEN_ACTIVATED", {
                    "session_id": self.session_id,
                    "timestamp": now,
                    "source": "MANUAL_MIC",
                })
                self._set_state(ConversationSessionState.ACTIVE_LISTENING)
                emit_event("VOICE_STATE", {"state": ConversationSessionState.ACTIVE_LISTENING.value, "session_id": self.session_id})
                return

            emit_event("WAKE_WORD_DETECTED", {
                "session_id": self.session_id,
                "timestamp": now,
                "wake_word": "hey_sam",
            })

            should_async = async_ack
            if should_async is None:
                is_mock_speak = False
                try:
                    from interaction.voice.speak import speak as _sp
                    is_mock_speak = bool(hasattr(_sp, "mock_calls") or hasattr(_sp, "assert_called"))
                except Exception:
                    pass
                if is_mock_speak:
                    should_async = False
                else:
                    should_async = (
                        threading.current_thread().name == "AudioInputRuntimeCaptureThread"
                        or getattr(self.audio_input_runtime, "mode", None) == "CLIENT_INGRESS"
                    )

            if should_async:
                threading.Thread(
                    target=self._run_activation_sequence,
                    name="ConversationActivationThread",
                    daemon=True,
                ).start()
            else:
                self._run_activation_sequence_sync()

    def _run_activation_sequence(self) -> None:
        """Enqueues brief local acknowledgement and transitions immediately to ACTIVE_LISTENING (<200ms)."""
        ack_text = self._get_next_wake_ack()
        ack_start = time.time()
        logger.info(f'[WAKE_TRACE] ACK_PLAYBACK_START (async) text="{ack_text}"')

        if self._wake_response_enabled and ack_text:
            try:
                from interaction.voice.speak import speak
                completed = threading.Event()
                sess_arg = self._client_session_id or self.session_id
                wake_req_id = f"WAKE-ACK-{self.session_id}-{uuid.uuid4().hex[:6]}"
                try:
                    speak(
                        ack_text,
                        completed_event=completed,
                        request_id=wake_req_id,
                        session_id=sess_arg,
                        response_generation=self._response_generation,
                    )
                except TypeError:
                    speak(ack_text, completed_event=completed, request_id=wake_req_id)
            except Exception as exc:
                logger.debug(f"[WAKE_TRACE] Wake response speak error: {exc}")

        ack_duration = time.time() - ack_start
        logger.info(f"[WAKE_TRACE] ACK_DISPATCHED (async) duration={ack_duration:.3f}s")
        self._complete_activation()
        self._trigger_conversation_model_warmup()

    def _run_activation_sequence_sync(self) -> None:
        """Executes brief wake acknowledgement and transitions to ACTIVE_LISTENING cleanly."""
        ack_text = self._get_next_wake_ack()
        ack_start = time.time()
        logger.info(f'[WAKE_TRACE] ACK_PLAYBACK_START (sync) text="{ack_text}"')

        if self._wake_response_enabled and ack_text:
            try:
                from interaction.voice.speak import speak
                completed = threading.Event()
                sess_arg = self._client_session_id or self.session_id
                wake_req_id = f"WAKE-ACK-{self.session_id}-{uuid.uuid4().hex[:6]}"
                try:
                    speak(
                        ack_text,
                        completed_event=completed,
                        request_id=wake_req_id,
                        session_id=sess_arg,
                        response_generation=self._response_generation,
                    )
                except TypeError:
                    speak(ack_text, completed_event=completed, request_id=wake_req_id)
                if hasattr(speak, "mock_calls") or hasattr(speak, "assert_called"):
                    if not completed.is_set():
                        completed.set()
                completed.wait(timeout=0.5)
            except Exception as exc:
                logger.debug(f"[WAKE_TRACE] Wake response speak error: {exc}")

        ack_duration = time.time() - ack_start
        logger.info(f"[WAKE_TRACE] ACK_PLAYBACK_DONE (sync) duration={ack_duration:.3f}s")
        self._complete_activation()
        self._trigger_conversation_model_warmup()

    def _complete_activation(self) -> None:
        """Transitions from ACTIVATING to ACTIVE_LISTENING, preserving genuine speech only."""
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
            strong_voiced_frames = 0
            for chunk in buffered:
                boundary = self.turn_manager.process_chunk(chunk)
                chunk_rms = float(np.sqrt(np.mean(np.square(chunk)))) if chunk.size else 0.0
                if chunk_rms >= 0.015 and ((boundary == "SPEAKING") or self.turn_manager.is_speaking()):
                    strong_voiced_frames += 1
                    if strong_voiced_frames >= 2:
                        speech_detected = True

            if speech_detected:
                logger.info(f"[WAKE_TRACE] Preserved speech detected during ACK playback ({len(buffered)} frames) -> TRANSCRIBING")
                self._cancel_inactivity_timer()
                self._set_state(ConversationSessionState.TRANSCRIBING)
                self._stt_generation += 1
                self._turn_onset_mono = time.perf_counter()
                self._first_partial_mono = None
                self._start_streaming_stt_turn()
                for pre in self._idle_pre_roll:
                    self._turn_audio_chunks.append(pre.copy())
                for pre in self.turn_manager.get_pre_roll():
                    self._turn_audio_chunks.append(pre.copy())
                self._turn_audio_chunks.extend(buffered)
                self._idle_pre_roll.clear()
            else:
                if buffered:
                    # Clear partial VAD state so ambient/ACK bleed never leaves TurnManager primed
                    self.turn_manager.reset()
                    self.turn_manager.start_turn()
                self._start_inactivity_timer()

    def _start_streaming_stt_turn(self) -> None:
        turn_hint = f"stream_{self.session_id}_{self._turn_count + 1}_{self._stt_generation}"
        self._streaming_stt.start(session_id=self.session_id, turn_id=turn_hint)

    def _maybe_feed_partial_stt(self, frame: np.ndarray, is_speech: bool) -> None:
        """Schedules at most one bounded incremental partial STT pass on loaded/streaming engines."""
        if not self._enable_streaming_partials or self._partial_stt_mode == "final_only" or self._partial_stt_in_flight:
            return
        try:
            provider = self.stt_router.get_provider()
        except Exception:
            provider = None
        if provider is None:
            return
        # Avoid firing unexpected background decodes on unloaded stub mocks in unit tests
        is_loaded = bool(getattr(provider, "_is_loaded", False))
        inner_engine = getattr(provider, "engine", None) or getattr(provider, "_engine", None)
        if not is_loaded and inner_engine is not None:
            is_loaded = bool(getattr(inner_engine, "is_loaded", False) or getattr(inner_engine, "_is_loaded", False))
        if not is_loaded and not getattr(provider, "supports_native_streaming", False):
            return

        if len(self._turn_audio_chunks) < 4:
            return

        expected_gen = self._stt_generation
        self._streaming_stt._stt_backend = provider
        self._partial_stt_in_flight = True
        frame_copy = frame.copy()

        def _worker() -> None:
            try:
                if expected_gen == self._stt_generation:
                    self._streaming_stt.feed_audio(frame_copy, is_speech=is_speech)
            except Exception as exc:
                logger.debug(f"[ConversationSession] Partial STT worker note: {exc}")
            finally:
                with self._lock:
                    self._partial_stt_in_flight = False

        try:
            self._partial_stt_executor.submit(_worker)
        except Exception:
            self._partial_stt_in_flight = False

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

            # 0. MUTED / STOPPED / ERROR: ignore passive frames until unmuted/recovered
            if current_state in (
                ConversationSessionState.MUTED,
                ConversationSessionState.STOPPED,
                ConversationSessionState.ERROR,
            ):
                return

            # 1. IDLE: Wake detector monitoring + rolling pre-roll for immediate continuous commands
            if current_state == ConversationSessionState.IDLE:
                self._idle_pre_roll.append(frame.copy())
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
                    self._stt_generation += 1
                    self._turn_onset_mono = time.perf_counter()
                    self._first_partial_mono = None
                    self._start_streaming_stt_turn()
                    # Include pre-roll audio frames to catch initial phonemes
                    for pre in self.turn_manager.get_pre_roll():
                        self._turn_audio_chunks.append(pre.copy())
                    self._turn_audio_chunks.append(frame.copy())
                return

            # 3. TRANSCRIBING: Accumulating speech frames until turn boundary
            if current_state == ConversationSessionState.TRANSCRIBING:
                if len(self._turn_audio_chunks) < self._max_turn_chunks:
                    self._turn_audio_chunks.append(frame.copy())
                boundary = self.turn_manager.process_chunk(frame)
                self._maybe_feed_partial_stt(frame, is_speech=(boundary == "SPEAKING"))

                if boundary == "TURN_COMPLETE":
                    self._turn_endpoint_mono = time.perf_counter()
                    self._streaming_stt.cancel()
                    self._set_state(ConversationSessionState.INPUT_READY)
                    audio_to_transcribe = (
                        np.concatenate(self._turn_audio_chunks)
                        if self._turn_audio_chunks
                        else np.array([], dtype=np.float32)
                    )
                    self._turn_audio_chunks.clear()
                    turn_gen = self._stt_generation

                    threading.Thread(
                        target=self._process_turn_async,
                        args=(audio_to_transcribe, turn_gen),
                        name="ConversationTurnWorker",
                        daemon=True,
                    ).start()
                return

            # 4. PROCESSING or SPEAKING: Assistant is thinking or responding (Barge-In Monitoring)
            if current_state in (ConversationSessionState.PROCESSING, ConversationSessionState.SPEAKING):
                is_speaking_state = (current_state == ConversationSessionState.SPEAKING)

                # Check if physical TTS playback is active (includes dock-owned CLIENT_INGRESS playback!)
                is_playback_active = bool(self._active_playback_request_id)
                if not is_playback_active:
                    try:
                        from services.tts_service import get_tts_service
                        tts_svc = get_tts_service()
                        if tts_svc and (tts_svc.is_playback_active() or tts_svc.is_speaking()):
                            is_playback_active = True
                    except Exception:
                        pass

                # Self-interruption protection (Part 2 & Part 3)
                rms_thresh = (
                    self._barge_in_rms_threshold_speaking
                    if (is_speaking_state or is_playback_active)
                    else self._barge_in_rms_threshold_processing
                )
                req_frames = (
                    self._barge_in_min_frames
                    if (is_speaking_state or is_playback_active)
                    else self._barge_in_min_frames_processing
                )

                vad_detected = self.turn_manager.detect_speech_chunk(frame)
                if is_speaking_state or is_playback_active:
                    frame_has_speech = (vad_detected and rms >= rms_thresh) or (rms >= 0.035)
                else:
                    frame_has_speech = (vad_detected and rms >= rms_thresh) or (rms >= 0.032)

                if frame_has_speech:
                    self._barge_in_consecutive_frames += 1
                else:
                    self._barge_in_consecutive_frames = 0

                if self._barge_in_consecutive_frames >= req_frames:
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
        interrupted_playback_req_id = self._active_playback_request_id or interrupted_req_id
        cancelled_generation = self._response_generation
        self._turn_epoch += 1
        self._stt_generation += 1
        self._response_generation += 1
        self._active_playback_request_id = None
        try:
            from interaction.voice.tts import get_tts_runtime  # noqa: PLC0415
            get_tts_runtime().invalidate_generation(self.session_id, cancelled_generation)
        except Exception:
            pass
        self._streaming_stt.cancel()
        self._barge_in_detected_mono = time.perf_counter()
        self._last_barge_in_mono = time.monotonic()
        self._voice_metrics["barge_in_count"] += 1

        self._set_state(ConversationSessionState.INTERRUPTING)
        self._cancel_inactivity_timer()
        self._cancel_processing_watchdog()
        self._barge_in_consecutive_frames = 0

        emit_event("VOICE_BARGE_IN_DETECTED", {
            "session_id": self.session_id,
            "turn_id": interrupted_turn_id,
            "request_id": interrupted_playback_req_id,
            "response_generation": cancelled_generation,
            "previous_state": old_state.value,
            "timestamp": time.time(),
        })

        if self._active_turn_cancellation_token is not None:
            try:
                self._active_turn_cancellation_token.cancel("User speech barge-in")
            except Exception:
                pass
            self._active_turn_cancellation_token = None
        if self.session_context:
            self.session_context.invalidate_generation(
                turn_id=interrupted_turn_id,
                reason="User speech barge-in",
            )
        emit_event("VOICE_RESPONSE_INTERRUPTED", {
            "session_id": self.session_id,
            "turn_id": interrupted_turn_id,
            "request_id": interrupted_playback_req_id,
            "response_generation": cancelled_generation,
            "reason": "user_barge_in",
        })

        try:
            from interaction.voice.speak import interrupt_speech
            interrupt_speech(
                request_id=interrupted_playback_req_id,
                session_id=self.session_id,
                turn_id=interrupted_turn_id,
                response_generation=cancelled_generation,
                source="barge_in",
            )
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
        self._turn_onset_mono = time.perf_counter()
        self._first_partial_mono = None
        self._start_streaming_stt_turn()

    def _process_turn_async(self, audio_data: np.ndarray, expected_stt_gen: Optional[int] = None) -> None:
        """Transcribes speech, filters hallucinations/self-echo, and routes via UnifiedInputPipeline."""
        if not self.is_runtime_current():
            logger.info("[ConversationSession] Discarding turn for inactive/superseded runtime generation.")
            return

        logger.info("[STT] Starting transcription")
        provider = self.stt_router.get_provider()
        raw_result = provider.transcribe(audio_data)
        if hasattr(raw_result, "is_valid") and not raw_result.is_valid:
            logger.info(
                f"[STT] Transcript rejected by STT engine: status={getattr(raw_result, 'status', '')} "
                f"reason={getattr(raw_result, 'rejection_reason', '')}"
            )
            with self._lock:
                self._voice_metrics["quality_gate_rejected"] += 1
                self._transition_to_waiting_for_user()
            return

        transcript = raw_result.text if hasattr(raw_result, "text") else str(raw_result or "")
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
            if not self.is_runtime_current():
                return
            if expected_stt_gen is not None and expected_stt_gen != self._stt_generation:
                logger.info(
                    f"[ConversationSession] Discarding stale STT result gen={expected_stt_gen} "
                    f"(current={self._stt_generation})."
                )
                return
            expected_epoch = self._turn_epoch
            if not clean_text:
                logger.debug("[ConversationSession] Empty transcription received; returning to WAITING_FOR_USER.")
                self._transition_to_waiting_for_user()
                return

            # Transcript Quality Gate (reject hallucinations / loops / high no_speech_prob)
            try:
                from interaction.voice.quality_gate import TranscriptQualityGate
                conf = getattr(raw_result, "confidence", "HIGH")
                nsp = float(getattr(raw_result, "no_speech_prob", 0.0) or 0.0)
                lp = float(getattr(raw_result, "avg_logprob", 0.0) or 0.0)
                is_q_valid, q_reason = TranscriptQualityGate.evaluate(
                    clean_text, confidence=conf, no_speech_prob=nsp, avg_logprob=lp
                )
                if not is_q_valid:
                    self._voice_metrics["quality_gate_rejected"] += 1
                    emit_event("TRANSCRIPT_DISCARDED", {
                        "session_id": self.session_id,
                        "transcript_len": len(clean_text),
                        "reason": q_reason,
                    })
                    self._transition_to_waiting_for_user()
                    return
            except Exception:
                pass

            # Self-echo & post-ACK phantom hallucination rejection (prevent speaker feedback or "Yes, ma'am." bleed)
            post_ack_age = time.monotonic() - getattr(self, "_last_wake_ack_mono", 0.0)
            lower_stripped = re.sub(r"[^\w\s']", " ", clean_text.lower()).strip()
            lower_stripped = " ".join(lower_stripped.split())
            phantom_tokens = {"yes", "ma'am", "maam", "sir", "thank", "you", "thanks", "bye"}
            words_list = lower_stripped.split()
            is_post_ack_phantom = (
                post_ack_age < 4.5
                and 0 < len(words_list) <= 6
                and (
                    lower_stripped in {"yes ma'am", "yes maam", "yes sir", "thank you", "thanks", "bye"}
                    or ("ma'am" in words_list or "maam" in words_list or len(words_list) >= 2 and set(words_list) <= phantom_tokens)
                )
            )
            if self._is_self_echo(clean_text) or is_post_ack_phantom:
                self._voice_metrics["self_echo_rejected"] += 1
                reason_tag = "post_ack_phantom" if is_post_ack_phantom else "self_echo"
                logger.info(f'[VOICE] Rejected {reason_tag} transcript (len={len(clean_text)}).')
                emit_event("VOICE_ECHO_REJECTED", {
                    "session_id": self.session_id,
                    "transcript_len": len(clean_text),
                    "reason": reason_tag,
                })
                self._transition_to_waiting_for_user()
                return

            # Explicit speech stop vs listen exit vs task control distinction
            lower = clean_text.lower().rstrip(".!?,")
            if lower in ("stop talking", "stop speaking", "be quiet", "quiet", "hush"):
                logger.info("[SESSION] Speech stop command received; halting TTS only (background tasks preserved).")
                action = "STOP_TALKING"
            elif lower in ("stop listening", "goodbye sam", "that's all", "bye", "goodbye", "exit", "quit"):
                logger.info(f'[SESSION] Explicit conversation exit: "{clean_text}"')
                self._turn_epoch += 1
                expected_epoch = self._turn_epoch
                self._set_state(
                    ConversationSessionState.IDLE,
                    reason=f"explicit_exit:{lower}",
                    owner="ConversationSession._process_turn_async",
                )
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
                    try:
                        from events.user_stream import emit_user_event
                        emit_user_event("USER_MESSAGE", clean_text, {"source": "VOICE", "session_id": self.session_id})
                    except Exception:
                        pass
                    logger.info(f'[SESSION] Acknowledging greeting/attention in active session: "{clean_text}"')
                    action = "ATTN"
                else:
                    # ACCEPT — assign turn/request IDs and generation token under lock before releasing lock
                    self._turn_count += 1
                    self._turn_epoch += 1
                    self._response_generation += 1
                    expected_epoch = self._turn_epoch
                    turn_id = generate_turn_id(f"turn_{self.session_id}_{self._turn_count}")
                    req_id = generate_request_id(f"req_{self.session_id}_{self._turn_count}")
                    self._active_turn_id = turn_id
                    self._active_request_id = req_id
                    self._track_submitted_request_locked(req_id, turn_id, submission_text)
                    if self.session_context is not None and hasattr(self.session_context, "create_generation"):
                        expected_gen_id, cancel_tok = self.session_context.create_generation(turn_id=turn_id)
                        self._active_generation_id = expected_gen_id
                        self._active_turn_cancellation_token = cancel_tok
                    else:
                        from core.cancellation.token import CancellationToken
                        self._active_generation_id = None
                        self._active_turn_cancellation_token = CancellationToken(name=f"TurnCancel_{turn_id}")
                    action = "SUBMIT"

        # Executed outside self._lock so barge-in, interrupt(), and state readers never deadlock behind TTS or MainAgent
        if action == "STOP_TALKING":
            try:
                from interaction.voice.speak import interrupt_speech
                interrupt_speech()
            except Exception:
                pass
            emit_event("VOICE_SPEECH_STOPPED", {
                "session_id": self.session_id,
                "timestamp": time.time(),
            })
            self._transition_to_waiting_for_user()
            return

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

        # Authoritative semantic classification belongs strictly to MainAgent inside UnifiedInputPipeline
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
                interaction_type=None,
                source="VOICE",
                metadata={"request_id": req_id},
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
            self._start_processing_watchdog(
                expected_epoch=expected_epoch,
                expected_turn_id=turn_id,
            )

        with self._lock:
            if (
                not self._is_active
                or not self.is_runtime_current()
                or self._turn_epoch != expected_epoch
                or self._active_turn_id != turn_id
                or self.state == ConversationSessionState.INTERRUPTING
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

        # If synchronous pipeline submission completed without queueing TTS (e.g. background task admitted
        # or request ignored/handled without audio) and turn wasn't interrupted/superseded, return immediately
        # to WAITING_FOR_USER instead of lingering in PROCESSING until the 15s watchdog.
        with self._lock:
            if (
                self._turn_epoch == expected_epoch
                and self._active_turn_id == turn_id
                and self.state == ConversationSessionState.PROCESSING
            ):
                tts_busy = False
                try:
                    from services.tts_service import get_tts_service
                    tts_svc = get_tts_service()
                    if tts_svc and tts_svc.is_speaking_or_queued():
                        tts_busy = True
                except Exception:
                    pass
                if not tts_busy:
                    self._transition_to_waiting_for_user(reason="turn_pipeline_returned_idle")

    def _submit_to_pipeline(self, text: str, turn_id: Optional[str] = None, request_id: Optional[str] = None) -> str:
        """Submits transcribed user command to UnifiedInputPipeline."""
        t_id = turn_id or self._active_turn_id or f"turn_{self._turn_count}"
        r_id = request_id or self._active_request_id or generate_request_id()

        active_turn = None
        for t in reversed(self.session_context.turns):
            if t.turn_id == t_id:
                active_turn = t
                break

        now_mono = time.monotonic()
        tts_active = bool(self._active_playback_request_id) or (self.state == ConversationSessionState.SPEAKING)
        try:
            from interaction.voice.tts import get_tts_runtime  # noqa: PLC0415
            if get_tts_runtime().is_speaking():
                tts_active = True
        except Exception:
            pass
        recent_speech = (
            tts_active
            or (self._last_tts_end_mono > 0.0 and (now_mono - self._last_tts_end_mono) <= 10.0)
            or (self._last_barge_in_mono > 0.0 and (now_mono - self._last_barge_in_mono) <= 10.0)
        )

        meta = {
            "session_id": self.session_id,
            "conversation_id": self.conversation_id,
            "turn_id": t_id,
            "request_id": r_id,
            "generation_id": getattr(active_turn, "generation_id", None) or self._active_generation_id,
            "response_generation": self._response_generation,
            "turn_cancellation_token": self._active_turn_cancellation_token or getattr(self.session_context, "active_cancellation_token", None),
            "conversation_mode": True,
            "speech_playback_active": tts_active,
            "recent_speech_or_barge_in": recent_speech,
            "active_playback_request_id": self._active_playback_request_id,
            "session_context": self.session_context,
            "turn_context": active_turn,
            "display_text": getattr(active_turn, "user_input", text) if active_turn else text,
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
        pending_notif: Optional[Tuple[str, str]] = None
        curr_gen: Optional[int] = None
        with self._lock:
            if self._active_turn_id:
                self.session_context.complete_turn(turn_id=self._active_turn_id)
            if self.state in (ConversationSessionState.SPEAKING, ConversationSessionState.PROCESSING):
                self._transition_to_waiting_for_user()
                return
            if (
                self.state == ConversationSessionState.WAITING_FOR_USER
                and self._pending_task_notifications
                and self._is_active
            ):
                pending_notif = self._pending_task_notifications.popleft()
                curr_gen = self._response_generation
        notifications_allowed = (not os.getenv("TESTING")) or bool(getattr(self, "_enable_notifications_in_test", False))
        if pending_notif and notifications_allowed:
            nid, phrase = pending_notif
            self._speak_notification_safe(
                phrase,
                request_id=nid,
                response_generation=curr_gen,
            )

    @property
    def conversation_history(self) -> List[Dict[str, Any]]:
        """Delegates to authoritative SessionContext conversation history."""
        return self.session_context.conversation_history

    def _is_tts_event_current_locked(self, payload: Dict[str, Any]) -> bool:
        ev_sess = payload.get("session_id")
        if ev_sess and ev_sess != self.session_id:
            return False
        ev_resp_gen = payload.get("response_generation")
        if ev_resp_gen is not None and int(ev_resp_gen) < int(self._response_generation):
            return False
        ev_turn = payload.get("turn_id")
        req_id = str(payload.get("request_id") or "")
        if ev_turn and self._active_turn_id and str(ev_turn) != str(self._active_turn_id):
            if not req_id.startswith("NOTIFY-"):
                return False
        return True

    def _on_tts_started(self, event_type: str, data: Any) -> None:
        payload = extract_event_payload(data)
        with self._lock:
            if not self._is_tts_event_current_locked(payload):
                logger.debug(
                    f"[SESSION] Ignoring stale {event_type} (turn={payload.get('turn_id')}, "
                    f"gen={payload.get('response_generation')}, current_gen={self._response_generation})"
                )
                return
            req_id = payload.get("request_id")
            if req_id:
                self._active_playback_request_id = str(req_id)
            txt = payload.get("text")
        if isinstance(txt, str) and txt.strip():
            self.record_assistant_speech(txt)
        self.notify_tts_started()

    def _on_tts_completed(self, event_type: str, data: Any) -> None:
        payload = extract_event_payload(data)
        with self._lock:
            # Always update TTS end timestamp for echo suppression even on cross-turn NOTIFY-* speech.
            self._last_tts_end_mono = time.monotonic()
            if not self._is_tts_event_current_locked(payload):
                logger.debug(
                    f"[SESSION] Ignoring stale {event_type} (turn={payload.get('turn_id')}, "
                    f"gen={payload.get('response_generation')}, current_gen={self._response_generation})"
                )
                return
            req_id = payload.get("request_id")
            if req_id and req_id == self._active_playback_request_id:
                self._active_playback_request_id = None
            if event_type != "TTS_INTERRUPTED":
                if payload.get("has_more_segments"):
                    return
                try:
                    from services.tts_service import get_tts_service
                    tts_svc = get_tts_service()
                    if tts_svc and tts_svc.is_speaking_or_queued():
                        return
                except Exception:
                    pass
        self.notify_tts_completed()

    def _transition_to_waiting_for_user(self, reason: str = "ready_for_follow_up") -> None:
        """Transitions to WAITING_FOR_USER and starts rolling inactivity timer."""
        pending_notif: Optional[Tuple[str, str]] = None
        curr_gen: Optional[int] = None
        with self._lock:
            logger.info(f"[SESSION] {self.state.value} -> WAITING_FOR_USER")
            self._set_state(ConversationSessionState.WAITING_FOR_USER, reason=reason)
            self.turn_manager.start_turn()
            self._turn_audio_chunks.clear()
            self._start_inactivity_timer()
            if self._pending_task_notifications and self._is_active:
                pending_notif = self._pending_task_notifications.popleft()
                curr_gen = self._response_generation
        notifications_allowed = (not os.getenv("TESTING")) or bool(getattr(self, "_enable_notifications_in_test", False))
        if pending_notif and notifications_allowed:
            nid, phrase = pending_notif
            self._speak_notification_safe(
                phrase,
                request_id=nid,
                response_generation=curr_gen,
            )

    def _start_inactivity_timer(self) -> None:
        """Starts optional inactivity timer when positive timeout is explicitly configured."""
        self._cancel_inactivity_timer()
        if not self.inactivity_timeout_seconds or self.inactivity_timeout_seconds <= 0.0:
            logger.debug("[ConversationSession] Continuous session active (inactivity auto-exit disabled).")
            return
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
