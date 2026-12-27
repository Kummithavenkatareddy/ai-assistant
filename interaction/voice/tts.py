"""
TTS Runtime implementation for Sam.

Coordinates Kokoro speech synthesis, manages the TTS state machine,
emits lifecycle events through EventBus, and routes PCM playback strictly
through AudioRuntime.
"""

import contextlib
import contextvars
import inspect
import os
import re
import time
import queue
import threading
from collections import deque
from pathlib import Path
from typing import Optional, Tuple, List, Dict, Any, Iterator
import numpy as np
from logs.logger import logger
from interaction.voice.runtime_state import TTSState

_tts_req_counter = 0
_tts_req_lock = threading.Lock()
_audio_test_counter = 0
_audio_test_lock = threading.Lock()
_p019_capture_lock = threading.Lock()
_latency_request_by_tts: Dict[str, str] = {}


_egress_lock = threading.Lock()
_audio_egress_has_clients = None
_audio_egress_send = None
_audio_egress_cancel = None
_SCOPED_AUDIO_EGRESS: contextvars.ContextVar[Optional[Tuple[Any, Any, Any]]] = contextvars.ContextVar(
    "sam_scoped_audio_egress",
    default=None,
)


def register_audio_egress_handler(has_clients=None, send_audio=None, cancel_audio=None) -> None:
    """Registers WebSocket/remote audio egress handlers without coupling TTSRuntime to transport."""
    global _audio_egress_has_clients, _audio_egress_send, _audio_egress_cancel
    with _egress_lock:
        _audio_egress_has_clients = has_clients
        _audio_egress_send = send_audio
        _audio_egress_cancel = cancel_audio


@contextlib.contextmanager
def audio_egress_scope(has_clients=None, send_audio=None, cancel_audio=None) -> Iterator[None]:
    """Bind runtime-scoped audio egress handlers via ContextVar without mutating globals."""
    token = _SCOPED_AUDIO_EGRESS.set((has_clients, send_audio, cancel_audio))
    try:
        yield
    finally:
        _SCOPED_AUDIO_EGRESS.reset(token)


_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE00-\U0000FE0F"
    "\U0000200D"
    "]+",
    flags=re.UNICODE,
)


def normalize_text_for_speech(text: str) -> str:
    """Normalizes Markdown, formatting symbols, and emoji-only segments before TTS synthesis."""
    if not text:
        return ""
    s = str(text)
    # Remove markdown links keeping readable label: [label](url) -> label
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    # Remove inline markdown code backticks, bold, italics, headers, bullet prefixes
    s = re.sub(r"`{1,3}([^`]*)`{1,3}", r"\1", s)
    s = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", s)
    s = re.sub(r"_{1,3}([^_]+)_{1,3}", r"\1", s)
    s = re.sub(r"(?m)^\s{0,3}#{1,6}\s+", "", s)
    s = re.sub(r"(?m)^\s*[-*•+]\s+", "", s)
    s = re.sub(r"(?m)^\s*>\s+", "", s)
    # Strip remaining stray markdown characters
    s = s.replace("*", "").replace("`", "")
    # Strip emojis / pictographs cleanly so Kokoro never receives bare emoji tokens
    s = _EMOJI_RE.sub(" ", s)
    s = " ".join(s.split()).strip()
    # Drop pure punctuation / whitespace fragments with no speakable characters
    if not s or not any(ch.isalnum() for ch in s):
        return ""
    return s


def _call_with_supported_kwargs(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Invokes fn forwarding only kwargs accepted by its signature (preserves mock compatibility)."""
    try:
        sig = inspect.signature(fn)
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if accepts_var_kw:
            return fn(*args, **kwargs)
        filtered = {k: v for k, v in kwargs.items() if k in sig.parameters}
        return fn(*args, **filtered)
    except (ValueError, TypeError):
        return fn(*args, **kwargs)


def clear_audio_egress_handler() -> None:
    """Clears registered audio egress handlers (for test isolation & shutdown)."""
    register_audio_egress_handler(None, None, None)


def _generate_tts_id() -> str:
    global _tts_req_counter
    with _tts_req_lock:
        _tts_req_counter += 1
        return f"TTS-{_tts_req_counter:06d}"


def _generate_audio_test_id() -> str:
    global _audio_test_counter
    with _audio_test_lock:
        _audio_test_counter += 1
        return f"SAM-AUDIO-{_audio_test_counter:03d}"


def is_audio_debug_dump_enabled() -> bool:
    """Diagnostic PCM audio dumps are strictly opt-in (may contain private user speech)."""
    return os.environ.get("SAM_DEBUG_AUDIO_DUMP", "").strip() == "1"


def resolve_audio_debug_dir() -> Path:
    """Resolves isolated diagnostic output directory; never targets repository root."""
    explicit = os.environ.get("SAM_DEBUG_AUDIO_DIR", "").strip()
    if explicit:
        return Path(os.path.abspath(explicit))
    data_dir = os.environ.get("SAM_DATA_DIR", "").strip()
    if data_dir:
        return Path(os.path.abspath(os.path.join(data_dir, "diagnostics", "audio")))
    log_dir = os.environ.get("SAM_LOG_DIR", "").strip()
    if log_dir:
        return Path(os.path.abspath(os.path.join(log_dir, "audio_debug")))
    repo_root = Path(__file__).resolve().parents[2]
    return repo_root / "logs" / "audio_debug"


def write_debug_wav(path: Path, sample_rate: int, values: np.ndarray) -> None:
    """Writes a standard PCM WAV file using Python stdlib wave (no heavy C-ext imports)."""
    import wave

    arr = np.asarray(values)
    if np.issubdtype(arr.dtype, np.floating):
        clipped = np.clip(arr, -1.0, 1.0)
        pcm16 = (clipped * 32767.0).astype(np.int16)
    else:
        pcm16 = arr.astype(np.int16)
    channels = pcm16.shape[1] if pcm16.ndim > 1 else 1
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm16.tobytes())


def _capture_p019_pcm(audio_test_id: str, samples: np.ndarray, sample_rate: int, channels: int) -> None:
    values = np.asarray(samples)
    finite = values[np.isfinite(values)] if np.issubdtype(values.dtype, np.floating) else values
    frames = int(values.shape[0]) if values.ndim else int(values.size)
    rms = float(np.sqrt(np.mean(np.square(finite)))) if finite.size else 0.0
    peak = float(np.max(np.abs(finite))) if finite.size else 0.0
    logger.info(
        f"[AUDIO][{audio_test_id}][TTS]\n"
        f"SAMPLE_RATE={sample_rate}\nCHANNELS={channels}\nSAMPLES={values.size}\n"
        f"FRAMES={frames}\nBYTES={values.nbytes}\nDTYPE={values.dtype}\n"
        f"MIN={float(np.min(values)) if values.size else 0.0}\n"
        f"MAX={float(np.max(values)) if values.size else 0.0}\nRMS={rms}\nPEAK={peak}\n"
        f"NONZERO_RATIO={float(np.count_nonzero(values) / values.size) if values.size else 0.0}"
    )
    if not is_audio_debug_dump_enabled():
        return
    with _p019_capture_lock:
        try:
            out_dir = resolve_audio_debug_dir()
            out_dir.mkdir(parents=True, exist_ok=True)
            safe_id = "".join(c for c in str(audio_test_id) if c.isalnum() or c in ("-", "_")) or "tts"
            path = out_dir / f"debug_p019_{safe_id}_{int(time.time() * 1000)}.wav"
            write_debug_wav(path, sample_rate, values)
            logger.info(f"[AUDIO][{audio_test_id}][TTS] EXACT_PCM_CAPTURE={path}")
        except Exception as exc:
            logger.error(f"[AUDIO][{audio_test_id}][TTS] EXACT_PCM_CAPTURE_FAILED={exc}")


def _load_tts_config() -> Dict[str, Any]:
    try:
        from config.settings import load_settings
        settings = load_settings()
        return settings.get("tts", {})
    except Exception:
        return {}


class TTSRuntime:
    """
    Dedicated Text-to-Speech runtime owning synthesis and worker scheduling.
    Delegates hardware output exclusively to AudioRuntime.
    """

    def __init__(
        self,
        model_path: Optional[str] = None,
        voices_path: Optional[str] = None,
        voice: Optional[str] = None,
        speed: Optional[float] = None,
        lang: Optional[str] = None,
    ):
        cfg = _load_tts_config()
        self.model_path = model_path or cfg.get("model_path", "models/kokoro/kokoro-v1.0.onnx")
        self.voices_path = voices_path or cfg.get("voices_path", "models/kokoro/voices-v1.0.bin")
        self.voice = voice or cfg.get("voice", "af_heart")
        self.config_speed: float = float(cfg.get("speed", 1.0))
        self.speed: float = float(speed if speed is not None else self.config_speed)
        self.lang = lang or cfg.get("lang", "en-us")

        self._kokoro = None
        self._available_voices: List[str] = []
        self._kokoro_lock = threading.RLock()
        self._cue_pcm_cache: Dict[tuple, Tuple[np.ndarray, int]] = {}
        self._cue_cache_lock = threading.Lock()
        self._disconnected_sessions: deque = deque(maxlen=64)
        self._session_aliases: Dict[str, str] = {}

        self._task_queue = queue.Queue()
        self._state = TTSState.IDLE
        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._running = True
        self._active_request_id: Optional[str] = None
        self._active_client_session_id: Optional[str] = None
        self._active_turn_id: Optional[str] = None
        self._active_response_generation: Optional[int] = None
        self._last_request_id: Optional[str] = None
        self._stream_generation: int = 0
        self._interrupted_generations: set[int] = set()
        self._superseded_session_generations: Dict[str, int] = {}
        self._handled_stop_ack_keys: deque = deque(maxlen=128)
        self._last_speech_time = 0.0
        self.max_queued_segments: int = 64

        from services.audio.audio_runtime import get_audio_runtime

        self._audio_runtime = get_audio_runtime()
        self._event_bus = None
        self._client_playback_event: Optional[threading.Event] = None

        # Start persistent TTS worker thread
        self._worker_thread = threading.Thread(
            target=self._worker_loop,
            daemon=True,
            name="TTSRuntimeWorkerThread",
        )
        self._worker_thread.start()

    def _get_bus(self):
        if self._event_bus is None:
            try:
                from events.bus import get_event_bus
                self._event_bus = get_event_bus()
            except Exception:
                pass
        return self._event_bus

    def _set_state(self, new_state: TTSState, request_id: str, extra_data: Optional[Dict[str, Any]] = None) -> None:
        """Transitions state and emits EventBus lifecycle events."""
        with self._state_lock:
            prev_state = self._state
            self._state = new_state
            active_sess = self._active_client_session_id
            active_turn = self._active_turn_id
            active_resp_gen = self._active_response_generation
            playback_gen = self._stream_generation

        event_map = {
            TTSState.QUEUED: "TTS_QUEUED",
            TTSState.SYNTHESIZING: "TTS_STARTED",
            TTSState.PLAYBACK_STARTING: "TTS_STARTED",
            TTSState.PLAYING: "TTS_PLAYING",
            TTSState.DRAINING: "TTS_DRAINING",
            TTSState.COMPLETED: "TTS_COMPLETED",
            TTSState.INTERRUPTED: "TTS_INTERRUPTED",
            TTSState.FAILED: "TTS_FAILED",
        }

        payload: Dict[str, Any] = {
            "request_id": request_id,
            "state": new_state.value,
            "previous_state": prev_state.value,
            "playback_generation_id": playback_gen,
        }
        if active_sess:
            payload["session_id"] = active_sess
        if active_turn:
            payload["turn_id"] = active_turn
        if active_resp_gen is not None:
            payload["response_generation"] = active_resp_gen
        if extra_data:
            payload.update(extra_data)

        bus = self._get_bus()
        if bus is not None:
            mapped_event = event_map.get(new_state)
            if mapped_event:
                bus.publish(mapped_event, payload)
            bus.publish("TTS_STATE_CHANGED", payload)

    def get_state(self) -> TTSState:
        with self._state_lock:
            return self._state

    def is_speaking(self) -> bool:
        with self._state_lock:
            return self._state not in (TTSState.IDLE, TTSState.COMPLETED, TTSState.INTERRUPTED, TTSState.FAILED)

    def is_speaking_or_queued(self) -> bool:
        return self.is_speaking() or not self._task_queue.empty()

    def is_speaking_or_cooldown(self, cooldown_sec: float = 0.3) -> bool:
        if self.is_speaking_or_queued():
            return True
        return (time.time() - self._last_speech_time) < cooldown_sec

    def _ensure_kokoro(self) -> bool:
        with self._kokoro_lock:
            if self._kokoro is not None:
                return True
            if not os.path.exists(self.model_path) or not os.path.exists(self.voices_path):
                logger.error(f"[TTS] Kokoro model missing at '{self.model_path}' or '{self.voices_path}'")
                return False
            try:
                logger.info(f"[TTS] Initializing Kokoro model from '{self.model_path}'...")
                t0 = time.time()
                from kokoro_onnx import Kokoro
                self._kokoro = Kokoro(self.model_path, self.voices_path)
                self._available_voices = self._kokoro.get_voices()
                logger.info(f"[TTS] Kokoro initialized in {time.time() - t0:.2f}s with voice '{self.voice}'")
                return True
            except Exception as e:
                logger.error(f"[TTS] Failed to initialize Kokoro: {e}", exc_info=True)
                return False

    def warmup_wake_cues(self, phrases: Optional[List[str]] = None) -> None:
        """Pre-synthesizes and caches brief local wakeword acknowledgements once Kokoro is ready."""
        cues = list(phrases or ("Yes?", "Listening.", "I'm here."))
        if not self._ensure_kokoro():
            return
        for phrase in cues:
            try:
                self.synthesize(phrase)
            except Exception:
                pass

    def synthesize(self, text: str) -> Tuple[np.ndarray, int]:
        """
        Synthesizes text to PCM using Kokoro, caching tiny wake cues for sub-10ms replay.
        Returns (samples: np.ndarray, sample_rate: int).
        """
        clean = (text or "").strip()
        cache_key = (self.voice, round(float(self.speed), 2), self.lang, clean)
        if len(clean) <= 32:
            with self._cue_cache_lock:
                cached = self._cue_pcm_cache.get(cache_key)
            if cached is not None:
                return cached[0].copy(), cached[1]
        if not self._ensure_kokoro():
            raise RuntimeError("Kokoro model not initialized.")
        samples, sample_rate = self._kokoro.create(
            text,
            voice=self.voice,
            speed=self.speed,
            lang=self.lang,
        )
        if len(clean) <= 32:
            with self._cue_cache_lock:
                if len(self._cue_pcm_cache) >= 32:
                    self._cue_pcm_cache.pop(next(iter(self._cue_pcm_cache)))
                self._cue_pcm_cache[cache_key] = (np.asarray(samples).copy(), int(sample_rate))
        return samples, sample_rate

    def _sanitize_or_fallback_text(self, text: str) -> str:
        """Detects unsupported scripts for Kokoro af_heart (English) and provides safe fallback."""
        if not text:
            return ""

        # Check for non-Latin / Indic scripts (Telugu, Hindi, Bengali, Tamil, etc.)
        for ch in text:
            cp = ord(ch)
            if 0x0900 <= cp <= 0x0D7F or 0x0590 <= cp <= 0x08FF or 0x4E00 <= cp <= 0x9FFF:
                logger.warning(
                    f"[TTS][UNSUPPORTED_SCRIPT] text=\"{text[:60]}\" action=FALLBACK_ENGLISH "
                    f"reason=\"Kokoro af_heart only supports English phonemes\""
                )
                return "I received your message, but spoken voice in this language is currently unsupported."
        return text

    def effective_segment_char_limit(self) -> int:
        """Computes a speed-aware character budget so synthesized segments stay well under 15.0s."""
        try:
            speed = max(0.5, min(1.5, float(getattr(self, "speed", 1.0) or 1.0)))
        except Exception:
            speed = 1.0
        return max(100, min(175, int(round(165.0 * speed))))

    @staticmethod
    def _split_text_in_half(text: str) -> List[str]:
        """Splits an oversized speech segment cleanly into two balanced halves at punctuation or word boundary."""
        clean = " ".join((text or "").split())
        words = clean.split()
        if len(words) < 4:
            return [clean] if clean else []
        mid_char = len(clean) // 2
        best_idx = -1
        best_dist = len(clean)
        for sep in (", ", "; ", ": ", " - ", " "):
            start = 0
            while True:
                pos = clean.find(sep, start)
                if pos == -1:
                    break
                split_pt = pos + len(sep)
                if 15 <= split_pt <= len(clean) - 15:
                    dist = abs(split_pt - mid_char)
                    if sep != " ":
                        dist = int(dist * 0.5)
                    if dist < best_dist:
                        best_dist = dist
                        best_idx = split_pt
                start = pos + 1
        if best_idx != -1:
            left = clean[:best_idx].strip()
            right = clean[best_idx:].strip()
            if left and right:
                return [left, right]
        mid_word = len(words) // 2
        return [" ".join(words[:mid_word]), " ".join(words[mid_word:])]

    @staticmethod
    def segment_text(text: str, max_chars: int = 240) -> List[str]:
        """Normalizes and segments long text at natural sentence boundaries so every sentence plays."""
        normalized = normalize_text_for_speech(text)
        clean = " ".join(normalized.split())
        if not clean:
            return []
        if len(clean) <= max_chars:
            return [clean]

        raw_sentences = re.split(r"(?<=[.!?])\s+", clean)
        segments: List[str] = []
        current = ""
        for sent in raw_sentences:
            sent = normalize_text_for_speech(sent)
            if not sent:
                continue
            if len(sent) > max_chars:
                # Split extra-long sentence further at clauses or word boundaries
                parts = re.split(r"(?<=[,;:])\s+", sent)
                for part in parts:
                    part = part.strip()
                    while len(part) > max_chars:
                        split_at = part.rfind(" ", 0, max_chars)
                        if split_at <= 0:
                            split_at = max_chars
                        segments.append(part[:split_at].strip())
                        part = part[split_at:].strip()
                    if part:
                        if current and len(current) + 1 + len(part) <= max_chars:
                            current = f"{current} {part}"
                        else:
                            if current:
                                segments.append(current)
                            current = part
                continue
            if current and len(current) + 1 + len(sent) <= max_chars:
                current = f"{current} {sent}"
            else:
                if current:
                    segments.append(current)
                current = sent
        if current:
            segments.append(current)
        return [s for s in (normalize_text_for_speech(seg) for seg in segments) if s]

    def speak(
        self,
        text: str,
        request_id: Optional[str] = None,
        completed_event: Optional[threading.Event] = None,
        interrupt: bool = False,
        session_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        response_generation: Optional[int] = None,
    ) -> str:
        """Enqueues text (sentence-segmented for long utterances) for synthesis and playback."""
        if not text or not text.strip():
            if completed_event:
                completed_event.set()
            return ""

        from config.settings import get_voice_engine
        if get_voice_engine() in ("GEMINI_LIVE", "CLOUD", "LIVE"):
            if completed_event:
                completed_event.set()
            return ""

        if interrupt:
            self.stop()

        segments = self.segment_text(text, max_chars=self.effective_segment_char_limit())
        if not segments:
            if completed_event:
                completed_event.set()
            return ""

        # Record spoken assistant text into ConversationSession echo window cleanly
        try:
            from interaction.voice.session import get_conversation_session
            get_conversation_session().record_assistant_speech(text)
        except Exception:
            pass

        base_req_id = request_id or _generate_tts_id()
        try:
            from core.request_context import get_request_id
            from core.latency_instrumentation import mark
            latency_request_id = get_request_id()
            if latency_request_id:
                for idx in range(len(segments)):
                    seg_id = base_req_id if len(segments) == 1 else f"{base_req_id}-p{idx + 1}"
                    _latency_request_by_tts[seg_id] = latency_request_id
                mark(latency_request_id, "TTS_REQUEST_START")
        except Exception:
            pass

        # Enforce bounded queue without crashing
        while self._task_queue.qsize() >= self.max_queued_segments:
            try:
                dropped = self._task_queue.get_nowait()
                if dropped and len(dropped) >= 3 and dropped[2]:
                    dropped[2].set()
                self._task_queue.task_done()
            except Exception:
                break

        if response_generation is not None and session_id:
            with self._state_lock:
                min_gen = self._superseded_session_generations.get(session_id)
            if min_gen is not None and response_generation <= min_gen:
                logger.info(
                    f"[TTSRuntime][{base_req_id}] Dropping stale queued speech for superseded generation "
                    f"{response_generation} <= {min_gen} (session={session_id})."
                )
                if completed_event:
                    completed_event.set()
                return ""

        logger.debug(f"[TTSRuntime][REQUEST] request_id={base_req_id} segments={len(segments)} text=\"{text[:60]}\"")
        queued_extra: Dict[str, Any] = {"text": text, "segments": len(segments)}
        if session_id:
            queued_extra["session_id"] = session_id
        if turn_id:
            queued_extra["turn_id"] = turn_id
        if response_generation is not None:
            queued_extra["response_generation"] = response_generation
        self._set_state(TTSState.QUEUED, base_req_id, queued_extra)

        for idx, seg_text in enumerate(segments):
            seg_req_id = base_req_id if len(segments) == 1 else f"{base_req_id}-p{idx + 1}"
            is_final_seg = (idx == len(segments) - 1)
            seg_evt = completed_event if is_final_seg else None
            # Tuple shape: (req_id, seg_text, seg_evt, session_id, turn_id, response_generation)
            self._task_queue.put((seg_req_id, seg_text, seg_evt, session_id or "", turn_id or "", response_generation))
        return base_req_id

    def invalidate_generation(self, session_id: str, response_generation: int) -> None:
        """Mark all speech belonging to <= response_generation for session_id as obsolete."""
        if not session_id:
            return
        with self._state_lock:
            prev = self._superseded_session_generations.get(session_id, -1)
            if response_generation > prev:
                self._superseded_session_generations[session_id] = int(response_generation)
            while len(self._superseded_session_generations) > 64:
                self._superseded_session_generations.pop(next(iter(self._superseded_session_generations)))

    def has_queued_for_generation(self, session_id: Optional[str], response_generation: Optional[int]) -> bool:
        """Returns True if queued segments remain for the same (session_id, response_generation)."""
        with self._task_queue.mutex:
            queued = list(self._task_queue.queue)
        if not queued:
            return False
        if session_id and response_generation is not None:
            return any(
                (len(q) > 5 and q[3] == session_id and q[5] == response_generation)
                for q in queued
            )
        return bool(queued)

    def register_session_alias(self, ingress_session_id: str, conversation_session_id: str) -> None:
        """Links a WebSocket audio-ingress session ID to its active ConversationSession ID."""
        if not ingress_session_id or not conversation_session_id:
            return
        with self._state_lock:
            if len(self._session_aliases) >= 64:
                self._session_aliases.pop(next(iter(self._session_aliases)))
            self._session_aliases[str(ingress_session_id)] = str(conversation_session_id)

    def _sessions_match_locked(self, incoming_session_id: Optional[str], active_session_id: Optional[str]) -> bool:
        if not incoming_session_id or not active_session_id:
            return True
        if incoming_session_id == active_session_id:
            return True
        if self._session_aliases.get(incoming_session_id) == active_session_id:
            return True
        if self._session_aliases.get(active_session_id) == incoming_session_id:
            return True
        return False

    def _matches_active_playback(
        self,
        request_id: Optional[str],
        session_id: Optional[str] = None,
        response_generation: Optional[int] = None,
    ) -> bool:
        with self._state_lock:
            active_req = self._active_request_id
            active_sess = self._active_client_session_id
            active_gen = self._active_response_generation
            sess_ok = self._sessions_match_locked(session_id, active_sess)

        if request_id:
            if not active_req:
                return False
            exact_or_sub = (request_id == active_req) or request_id.startswith(f"{active_req}-s") or active_req.startswith(f"{request_id}-s")
            if not exact_or_sub:
                return False
            if response_generation is not None and active_gen is not None:
                if int(response_generation) != int(active_gen):
                    return False
                # Matching generation + exact request_id authorizes callback across ingress/conv session IDs
                return True
            return sess_ok

        if not sess_ok:
            return False
        if response_generation is not None and active_gen is not None and int(response_generation) != int(active_gen):
            return False
        return True

    def on_client_playback_started(
        self,
        request_id: Optional[str] = None,
        session_id: Optional[str] = None,
        response_generation: Optional[int] = None,
    ) -> None:
        """Called when connected frontend reports that audio playback has begun."""
        if not self._matches_active_playback(request_id, session_id, response_generation):
            return
        req_id = request_id or self._active_request_id or "UNKNOWN"
        with self._state_lock:
            if session_id and not self._active_client_session_id:
                self._active_client_session_id = session_id
        latency_request_id = _latency_request_by_tts.get(req_id)
        if latency_request_id:
            try:
                from core.latency_instrumentation import mark
                mark(latency_request_id, "AUDIO_PLAYBACK_START")
            except Exception:
                pass
        self._set_state(TTSState.PLAYING, req_id)

    def on_client_playback_completed(
        self,
        request_id: Optional[str] = None,
        session_id: Optional[str] = None,
        response_generation: Optional[int] = None,
    ) -> None:
        """Called when connected frontend reports that audio playback has completed."""
        if not self._matches_active_playback(request_id, session_id, response_generation):
            return
        req_id = request_id or self._active_request_id or "UNKNOWN"
        with self._state_lock:
            has_more = self.has_queued_for_generation(self._active_client_session_id, self._active_response_generation) or not self._task_queue.empty()
        self._set_state(TTSState.COMPLETED, req_id, {"has_more_segments": has_more, "playback_acked": True})
        with self._state_lock:
            if self._active_request_id == req_id:
                self._active_request_id = None
            if self._last_request_id == req_id:
                self._last_request_id = None
        if self._client_playback_event:
            self._client_playback_event.set()

    def on_client_playback_interrupted(
        self,
        request_id: Optional[str] = None,
        session_id: Optional[str] = None,
        response_generation: Optional[int] = None,
    ) -> None:
        """Called when connected frontend reports that audio playback was interrupted."""
        if not self._matches_active_playback(request_id, session_id, response_generation):
            return
        req_id = request_id or self._active_request_id or "UNKNOWN"
        self._set_state(TTSState.INTERRUPTED, req_id, {"playback_acked": True})
        if self._client_playback_event:
            self._client_playback_event.set()

    def on_client_playback_stopped_ack(
        self,
        request_id: Optional[str] = None,
        session_id: Optional[str] = None,
        response_generation: Optional[int] = None,
        latency_ms: Optional[float] = None,
    ) -> None:
        """Confirms frontend AudioPlaybackManager actually halted playback and muted gain."""
        if request_id == "STOP" and response_generation is None:
            logger.debug(
                f"[TTS][PLAYBACK_STOPPED_ACK_IGNORED_BARE_STOP] session_id={session_id}"
            )
            return

        gen_norm = int(response_generation) if response_generation is not None else None
        ack_key = (request_id or "", session_id or "", gen_norm)
        with self._state_lock:
            active_gen = self._active_response_generation
            superseded_gen = (
                self._superseded_session_generations.get(session_id)
                if session_id
                else None
            )
            if gen_norm is not None and active_gen is not None and gen_norm < int(active_gen):
                logger.debug(
                    f"[TTS][PLAYBACK_STOPPED_ACK_STALE_GEN] request_id={request_id} "
                    f"gen={gen_norm} < active_gen={active_gen}"
                )
                return
            if gen_norm is not None and superseded_gen is not None and gen_norm < int(superseded_gen):
                logger.debug(
                    f"[TTS][PLAYBACK_STOPPED_ACK_SUPERSEDED] request_id={request_id} "
                    f"gen={gen_norm} < superseded_gen={superseded_gen}"
                )
                return
            if ack_key in self._handled_stop_ack_keys:
                logger.debug(
                    f"[TTS][PLAYBACK_STOPPED_ACK_DUPLICATE] request_id={request_id} "
                    f"session_id={session_id} response_generation={response_generation}"
                )
                return

        logger.info(
            f"[TTS][PLAYBACK_STOPPED_ACK] request_id={request_id} session_id={session_id} "
            f"response_generation={response_generation} latency_ms={latency_ms}"
        )
        if not self._matches_active_playback(request_id, session_id, response_generation):
            with self._state_lock:
                self._handled_stop_ack_keys.append(ack_key)
            return
        with self._state_lock:
            self._handled_stop_ack_keys.append(ack_key)
        req_id = request_id or self._active_request_id or "UNKNOWN"
        extra: Dict[str, Any] = {"playback_stopped_ack": True}
        if latency_ms is not None:
            extra["stop_latency_ms"] = latency_ms
        self._set_state(TTSState.INTERRUPTED, req_id, extra)
        if self._client_playback_event:
            self._client_playback_event.set()

    def on_client_disconnected(self, session_id: Optional[str] = None, has_remaining_clients: bool = False) -> None:
        """Marks session disconnected and wakes waiting TTS worker promptly when WS drops cleanly."""
        with self._state_lock:
            if session_id and session_id not in self._disconnected_sessions:
                self._disconnected_sessions.append(session_id)
            active_sess = self._active_client_session_id
            req_id = self._active_request_id
            should_release = (not has_remaining_clients) or (session_id is not None and active_sess == session_id)
        if should_release and self._client_playback_event is not None and not self._client_playback_event.is_set():
            logger.info(f"[TTS] Releasing playback wait due to client disconnect (req_id={req_id}, sess={session_id})")
            if req_id:
                self._set_state(TTSState.INTERRUPTED, req_id, {"reason": "client_disconnected"})
            self._client_playback_event.set()

    def stop(
        self,
        request_id: Optional[str] = None,
        session_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        response_generation: Optional[int] = None,
    ) -> None:
        """Interrupts ongoing synthesis and playback immediately across backend and frontend."""
        self._stop_event.set()
        if session_id and response_generation is not None:
            self.invalidate_generation(session_id, int(response_generation))
        with self._state_lock:
            self._interrupted_generations.add(self._stream_generation)
            self._stream_generation += 1
            req_id = request_id or self._active_request_id or self._last_request_id or "STOP"
            eff_sess = session_id or self._active_client_session_id
            eff_turn = turn_id or self._active_turn_id
            eff_gen = response_generation if response_generation is not None else self._active_response_generation
        logger.debug(
            f"[TTS][{req_id}][INTERRUPTED] session_id={eff_sess} turn_id={eff_turn} response_generation={eff_gen}"
        )

        # Cancel frontend playback via registered transport egress handler
        try:
            scoped_egress = _SCOPED_AUDIO_EGRESS.get()
            if scoped_egress is not None:
                cancel_fn = scoped_egress[2]
            else:
                with _egress_lock:
                    cancel_fn = _audio_egress_cancel
            if callable(cancel_fn):
                _call_with_supported_kwargs(
                    cancel_fn,
                    req_id,
                    session_id=eff_sess,
                    turn_id=eff_turn,
                    response_generation=eff_gen,
                )
        except Exception:
            pass
        if self._client_playback_event:
            self._client_playback_event.set()

        # Clear queued tasks
        while not self._task_queue.empty():
            try:
                queued_item = self._task_queue.get_nowait()
                if queued_item and len(queued_item) >= 3 and queued_item[2]:
                    queued_item[2].set()
                self._task_queue.task_done()
            except Exception:
                break

        # Stop physical speaker
        self._audio_runtime.stop_playback(req_id)
        try:
            latency_req = _latency_request_by_tts.get(req_id)
            if latency_req:
                from core.latency_instrumentation import mark
                mark(latency_req, "PLAYBACK_STOPPED")
        except Exception:
            pass
        interrupted_extra: Dict[str, Any] = {}
        if eff_sess:
            interrupted_extra["session_id"] = eff_sess
        if eff_turn:
            interrupted_extra["turn_id"] = eff_turn
        if eff_gen is not None:
            interrupted_extra["response_generation"] = eff_gen
        self._set_state(TTSState.INTERRUPTED, req_id, interrupted_extra)

    def _deliver_segment(
        self,
        req_id: str,
        raw_text: str,
        item_session_id: str,
        current_generation: int,
        audio_test_id: str,
        latency_request_id: Optional[str],
        *,
        split_depth: int = 0,
    ) -> None:
        """Synthesizes and plays/streams one segment, adaptively splitting before ever rejecting over 15.0s."""
        text = self._sanitize_or_fallback_text(raw_text)
        has_queued_more = lambda: not self._task_queue.empty()

        # 1. Synthesizing
        self._set_state(TTSState.SYNTHESIZING, req_id, {"text": text})
        logger.debug(f"[TTSRuntime][SYNTHESIS_START] request_id={req_id}")
        if latency_request_id:
            from core.latency_instrumentation import mark
            mark(latency_request_id, "TTS_SYNTHESIS_START")
        logger.debug(f"[TTS][{req_id}][SYNTH_START] text=\"{text[:60]}\"")
        t_synth_start = time.time()

        if not self._ensure_kokoro():
            raise RuntimeError("Kokoro TTS engine could not be loaded.")

        if self._stop_event.is_set() or current_generation in self._interrupted_generations:
            logger.debug(f"[TTS][{req_id}][INTERRUPTED] before synthesis completed.")
            self._set_state(TTSState.INTERRUPTED, req_id)
            return

        samples, sample_rate = self.synthesize(text)
        if latency_request_id:
            from core.latency_instrumentation import mark
            mark(latency_request_id, "TTS_FIRST_AUDIO_READY")
        _arr_chk = np.asarray(samples)
        _gen_channels = 1 if _arr_chk.ndim == 1 else max(1, int(_arr_chk.shape[1]))
        _capture_p019_pcm(audio_test_id, samples, sample_rate, _gen_channels)
        synth_duration = (time.time() - t_synth_start) * 1000
        logger.debug(f"[TTSRuntime][SYNTHESIS_COMPLETE] request_id={req_id} synth_ms={synth_duration:.1f} samples={len(samples)} sr={sample_rate}")
        logger.debug(f"[TTS][{req_id}][SYNTH_COMPLETE] synth_ms={synth_duration:.1f} samples={len(samples)} sr={sample_rate}")

        # Structured effective speed diagnostic
        in_frames = len(samples)
        out_frames = int(in_frames * (48000 / sample_rate)) if sample_rate else in_frames
        actual_dur_ms = (in_frames / float(sample_rate) * 1000.0) if sample_rate > 0 else 0.0
        actual_dur_sec = actual_dur_ms / 1000.0
        play_dur_ms = (out_frames / 48000.0 * 1000.0)
        play_dur_sec = play_dur_ms / 1000.0
        dur_ratio = (play_dur_ms / actual_dur_ms) if actual_dur_ms > 0 else 1.0

        logger.debug(
            f"[TTS][DIAGNOSTIC]\n"
            f"tts_request_id={req_id}\n"
            f"text_length={len(text)}\n"
            f"config_speed={self.config_speed:.2f}\n"
            f"effective_speed={self.speed:.2f}\n"
            f"generated_sample_rate={sample_rate}\n"
            f"generated_channels=1\n"
            f"generated_duration_seconds={actual_dur_sec:.4f}\n"
            f"playback_sample_rate=48000\n"
            f"playback_channels=2\n"
            f"playback_duration_seconds={play_dur_sec:.4f}\n"
            f"resampling_from={sample_rate}Hz_1ch\n"
            f"resampling_to=48000Hz_2ch\n"
            f"kokoro_input_sample_rate={sample_rate}\n"
            f"kokoro_output_sample_rate={sample_rate}\n"
            f"input_frames={in_frames}\n"
            f"output_frames={out_frames}\n"
            f"expected_duration_ms={actual_dur_ms:.2f}\n"
            f"actual_pcm_duration_ms={actual_dur_ms:.2f}\n"
            f"resample_applied=yes\n"
            f"playback_duration_ms={play_dur_ms:.2f}\n"
            f"duration_ratio={dur_ratio:.3f}"
        )

        # Safety limit per chunk: split cleanly if over 15.0s; fail closed only if unsplittable
        dur_sec = len(samples) / float(sample_rate) if sample_rate > 0 else 0.0
        if dur_sec > 15.0:
            halves = self._split_text_in_half(text) if split_depth < 3 else []
            if len(halves) == 2:
                logger.info(
                    f"[TTS][ADAPTIVE_SPLIT] request_id={req_id} duration={dur_sec:.2f}s > 15.0s -> splitting into 2 sub-segments"
                )
                for sub_idx, sub_txt in enumerate(halves):
                    if self._stop_event.is_set() or current_generation in self._interrupted_generations:
                        self._set_state(TTSState.INTERRUPTED, req_id)
                        return
                    sub_req = f"{req_id}-s{sub_idx + 1}"
                    with self._state_lock:
                        self._active_request_id = sub_req
                    self._deliver_segment(
                        sub_req,
                        sub_txt,
                        item_session_id,
                        current_generation,
                        audio_test_id,
                        latency_request_id,
                        split_depth=split_depth + 1,
                    )
                with self._state_lock:
                    self._active_request_id = req_id
                return
            logger.error(f"[TTS][REJECT] reason=AUDIO_DURATION_LIMIT duration={dur_sec:.2f}s > 15.0s")
            self._set_state(
                TTSState.FAILED,
                req_id,
                {"error": "AUDIO_DURATION_LIMIT", "has_more_segments": has_queued_more()},
            )
            return

        if self._stop_event.is_set() or current_generation in self._interrupted_generations:
            logger.debug(f"[TTS][{req_id}][INTERRUPTED] before playback start.")
            self._set_state(TTSState.INTERRUPTED, req_id)
            return

        # 2. Check if desktop frontend client is connected via registered egress handler
        scoped_egress = _SCOPED_AUDIO_EGRESS.get()
        if scoped_egress is not None:
            has_clients_fn, send_fn, cancel_fn = scoped_egress
        else:
            with _egress_lock:
                has_clients_fn = _audio_egress_has_clients
                send_fn = _audio_egress_send
                cancel_fn = _audio_egress_cancel
        try:
            has_client = bool(callable(has_clients_fn) and has_clients_fn() and callable(send_fn))
        except Exception:
            has_client = False

        is_client_ingress_mode = False
        try:
            from services.audio.audio_input_runtime import resolve_effective_audio_mode
            # Use authoritative mode resolver (env SAM_AUDIO_MODE beats unstarted lazy singleton!)
            is_client_ingress_mode = (resolve_effective_audio_mode() == "CLIENT_INGRESS")
        except Exception:
            pass

        if item_session_id and item_session_id in self._disconnected_sessions:
            logger.info(f"[TTS][{req_id}] Suppressing stale response for disconnected session={item_session_id}.")
            self._set_state(TTSState.INTERRUPTED, req_id)
            return

        # In BACKEND_MIC mode, backend owns speaker playback directly (never wait on React ACK!).
        if has_client and is_client_ingress_mode:
            # Client-Owned Audio: Stream audio egress to connected frontend
            with self._state_lock:
                self._active_request_id = req_id
                active_turn = self._active_turn_id
                active_resp_gen = self._active_response_generation
            self._set_state(TTSState.PLAYBACK_STARTING, req_id)
            logger.debug(f"[TTS][{req_id}][CLIENT_EGRESS] Streaming {len(samples)} samples to frontend (sr={sample_rate})...")

            self._client_playback_event = threading.Event()
            sent = _call_with_supported_kwargs(
                send_fn,
                request_id=req_id,
                samples=samples,
                sample_rate=sample_rate,
                should_abort=lambda gen=current_generation: (
                    self._stop_event.is_set() or gen in self._interrupted_generations
                ),
                session_id=item_session_id or None,
                turn_id=active_turn,
                response_generation=active_resp_gen,
            )

            if not sent:
                self._set_state(
                    TTSState.FAILED,
                    req_id,
                    {"error": "Failed to stream TTS audio to client", "has_more_segments": has_queued_more()},
                )
                logger.error(f"[TTS][{req_id}][FAILED] WebSocket audio egress failed")
            else:
                expected_dur = (len(samples) / float(sample_rate)) if sample_rate > 0 else 1.0
                deadline = time.monotonic() + expected_dur + 4.0
                while not self._client_playback_event.is_set():
                    rem = deadline - time.monotonic()
                    if rem <= 0.0 or self._stop_event.is_set() or not self._running:
                        break
                    if callable(has_clients_fn) and not has_clients_fn():
                        logger.info(f"[TTS][{req_id}] Client disconnected during playback wait; releasing worker.")
                        break
                    self._client_playback_event.wait(timeout=min(0.15, rem))

                acked = self._client_playback_event.is_set()
                if self._stop_event.is_set() or current_generation in self._interrupted_generations:
                    if callable(cancel_fn):
                        _call_with_supported_kwargs(
                            cancel_fn,
                            req_id,
                            session_id=item_session_id or None,
                            turn_id=active_turn,
                            response_generation=active_resp_gen,
                        )
                    self._set_state(TTSState.INTERRUPTED, req_id, {"playback_acked": acked})
                    logger.debug(f"[TTS][{req_id}][INTERRUPTED]")
                else:
                    if not acked:
                        logger.warning(
                            f"[TTS][{req_id}][PLAYBACK_ACK_TIMEOUT] Frontend did not ACK completion within "
                            f"{expected_dur + 4.0:.2f}s (gen={active_resp_gen})."
                        )
                    self._set_state(
                        TTSState.COMPLETED,
                        req_id,
                        {"has_more_segments": has_queued_more(), "playback_acked": acked},
                    )
                    with self._state_lock:
                        if self._active_request_id == req_id:
                            self._active_request_id = None
                        if self._last_request_id == req_id:
                            self._last_request_id = None
                    logger.debug(f"[TTSRuntime][COMPLETED] request_id={req_id} acked={acked}")
                    logger.debug(f"[TTS][{req_id}][COMPLETED]")

        elif callable(has_clients_fn) and is_client_ingress_mode:
            logger.info(
                f"[TTS][{req_id}] Suppressing late CLIENT_INGRESS audio playback: no active WebSocket client."
            )
            self._set_state(TTSState.INTERRUPTED, req_id)

        else:
            # Standalone hardware playback fallback (isolated tests or headless mode)
            self._set_state(TTSState.PLAYBACK_STARTING, req_id)
            logger.debug(f"[TTS][{req_id}][PLAYBACK_START]")

            self._set_state(TTSState.PLAYING, req_id)
            logger.debug(f"[TTS][{req_id}][PLAYING]")

            tts_rms = float(np.sqrt(np.mean(samples ** 2))) if len(samples) > 0 else 0.0
            norm_tts_level = min(1.0, float(tts_rms * 3.5))

            def _tts_level_pulse():
                start_pulse_time = time.time()
                total_samples = len(samples)
                sample_stride = 96000
                while self._audio_runtime.is_playing() and not self._stop_event.is_set():
                    try:
                        elapsed = time.time() - start_pulse_time
                        idx = int(elapsed * sample_stride)
                        chunk = samples[idx : idx + 4800] if idx < total_samples else None
                        if chunk is not None and len(chunk) > 0:
                            cur_rms = float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2)))
                            cur_level = min(1.0, float(cur_rms * 3.8))
                        else:
                            cur_rms = tts_rms
                            cur_level = norm_tts_level

                        from events.state import emit_event
                        emit_event("AUDIO_LEVEL", {
                            "source": "TTS",
                            "level": round(cur_level, 3),
                            "rms": round(cur_rms, 4),
                            "is_speech": True,
                            "timestamp": time.time(),
                        })
                    except Exception:
                        pass
                    time.sleep(0.05)
                try:
                    from events.state import emit_event
                    emit_event("AUDIO_LEVEL", {
                        "source": "TTS",
                        "level": 0.0,
                        "rms": 0.0,
                        "is_speech": False,
                        "timestamp": time.time(),
                    })
                except Exception:
                    pass

            pulse_thread = threading.Thread(target=_tts_level_pulse, daemon=True, name=f"TTSLevelPulse-{req_id}")
            pulse_thread.start()

            success = self._audio_runtime.play(
                pcm=samples,
                sample_rate=sample_rate,
                channels=2,
                request_id=req_id,
                audio_test_id=audio_test_id,
                blocking=True,
            )

            if self._stop_event.is_set() or current_generation in self._interrupted_generations:
                self._set_state(TTSState.INTERRUPTED, req_id)
                logger.debug(f"[TTS][{req_id}][INTERRUPTED]")
            elif success:
                self._set_state(TTSState.DRAINING, req_id)
                logger.debug(f"[TTS][{req_id}][DRAINING]")
                time.sleep(0.05)
                self._set_state(TTSState.COMPLETED, req_id, {"has_more_segments": has_queued_more()})
                logger.debug(f"[TTSRuntime][COMPLETED] request_id={req_id}")
                logger.debug(f"[TTS][{req_id}][COMPLETED]")
            else:
                self._set_state(
                    TTSState.FAILED,
                    req_id,
                    {"error": "AudioRuntime playback returned False", "has_more_segments": has_queued_more()},
                )
                logger.error(f"[TTS][{req_id}][FAILED]")

    def _worker_loop(self) -> None:
        """Main worker loop processing speech tasks sequentially."""
        while self._running:
            try:
                item = self._task_queue.get(timeout=0.2)
            except queue.Empty:
                with self._state_lock:
                    if self._state in (TTSState.COMPLETED, TTSState.INTERRUPTED, TTSState.FAILED):
                        self._state = TTSState.IDLE
                continue

            req_id, raw_text, completed_evt = item[0], item[1], item[2]
            item_session_id = item[3] if len(item) > 3 else ""
            item_turn_id = item[4] if len(item) > 4 else ""
            item_resp_gen = item[5] if len(item) > 5 else None

            if item_session_id and item_resp_gen is not None:
                with self._state_lock:
                    superseded = self._superseded_session_generations.get(item_session_id)
                if superseded is not None and item_resp_gen <= superseded:
                    logger.info(
                        f"[TTS][{req_id}] Discarding superseded queued speech gen={item_resp_gen} <= {superseded} "
                        f"(session={item_session_id}, turn={item_turn_id})"
                    )
                    if completed_evt:
                        completed_evt.set()
                    self._task_queue.task_done()
                    continue

            with self._state_lock:
                self._active_request_id = req_id
                self._active_client_session_id = item_session_id or None
                self._active_turn_id = item_turn_id or None
                self._active_response_generation = item_resp_gen
                self._last_request_id = req_id
                self._stream_generation += 1
                current_generation = self._stream_generation
            audio_test_id = _generate_audio_test_id()
            latency_request_id = _latency_request_by_tts.get(req_id)
            if latency_request_id:
                from core.latency_instrumentation import bind_audio
                bind_audio(audio_test_id, latency_request_id)
            self._stop_event.clear()

            try:
                self._deliver_segment(
                    req_id,
                    raw_text,
                    item_session_id,
                    current_generation,
                    audio_test_id,
                    latency_request_id,
                )
            except Exception as e:
                logger.error(f"[TTS][{req_id}][FAILED] error={e}", exc_info=True)
                self._set_state(TTSState.FAILED, req_id, {"error": str(e), "has_more_segments": not self._task_queue.empty()})
            finally:
                self._last_speech_time = time.time()
                if completed_evt:
                    completed_evt.set()
                self._task_queue.task_done()
                with self._state_lock:
                    self._active_request_id = None
                    self._active_client_session_id = None
                    self._active_turn_id = None
                    self._active_response_generation = None

    def test_voice(self, text: str = "Hello. This is Sam.") -> bool:
        """
        Diagnostic voice test speaking a known sentence and blocking until complete.
        Flow: TTSRuntime -> Kokoro -> fresh PCM -> AudioRuntime -> Realtek speaker.
        """
        logger.info(f"[TTS] TEST_VOICE initiated with text='{text}'...")
        completed_evt = threading.Event()
        req_id = self.speak(text, request_id="DIAG-VOICE-TEST", completed_event=completed_evt)
        completed_evt.wait(timeout=15.0)
        success = (self.get_state() == TTSState.COMPLETED)
        logger.info(f"[TTS] TEST_VOICE finished (result={success}, state={self.get_state()}).")
        return success

    def shutdown(self) -> None:
        """Cleanly stops the TTS worker thread."""
        logger.info("[TTS] Shutting down TTSRuntime...")
        self._running = False
        self.stop()
        if self._worker_thread.is_alive():
            self._worker_thread.join(timeout=1.0)
        logger.info("[TTS] TTSRuntime shut down cleanly.")


_global_tts_runtime: Optional[TTSRuntime] = None
_tts_init_lock = threading.Lock()


def get_tts_runtime() -> TTSRuntime:
    """Returns the singleton TTSRuntime instance."""
    global _global_tts_runtime
    if (
        _global_tts_runtime is None
        or not _global_tts_runtime._running
        or not _global_tts_runtime._worker_thread.is_alive()
    ):
        with _tts_init_lock:
            if (
                _global_tts_runtime is None
                or not _global_tts_runtime._running
                or not _global_tts_runtime._worker_thread.is_alive()
            ):
                _global_tts_runtime = TTSRuntime()
    return _global_tts_runtime


def reset_tts_runtime() -> None:
    """Shuts down and resets the singleton TTSRuntime cleanly."""
    global _global_tts_runtime
    with _tts_init_lock:
        if _global_tts_runtime is not None:
            try:
                _global_tts_runtime.shutdown()
            except Exception:
                pass
            _global_tts_runtime = None
    clear_audio_egress_handler()
