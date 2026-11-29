"""
TTS Runtime implementation for Sam.

Coordinates Kokoro speech synthesis, manages the TTS state machine,
emits lifecycle events through EventBus, and routes PCM playback strictly
through AudioRuntime.
"""

import contextlib
import contextvars
import os
import time
import queue
import threading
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

        self._task_queue = queue.Queue()
        self._state = TTSState.IDLE
        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._running = True
        self._active_request_id: Optional[str] = None
        self._last_request_id: Optional[str] = None
        self._stream_generation: int = 0
        self._interrupted_generations: set[int] = set()
        self._last_speech_time = 0.0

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

        payload = {
            "request_id": request_id,
            "state": new_state.value,
            "previous_state": prev_state.value,
        }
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

    def synthesize(self, text: str) -> Tuple[np.ndarray, int]:
        """
        Synthesizes text to PCM using Kokoro.
        Returns (samples: np.ndarray, sample_rate: int).
        """
        if not self._ensure_kokoro():
            raise RuntimeError("Kokoro model not initialized.")
        samples, sample_rate = self._kokoro.create(
            text,
            voice=self.voice,
            speed=self.speed,
            lang=self.lang,
        )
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

    def speak(
        self,
        text: str,
        request_id: Optional[str] = None,
        completed_event: Optional[threading.Event] = None,
        interrupt: bool = False,
    ) -> str:
        """Enqueues text for speech synthesis and playback."""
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

        req_id = request_id or _generate_tts_id()
        try:
            from core.request_context import get_request_id
            from core.latency_instrumentation import mark
            latency_request_id = get_request_id()
            if latency_request_id:
                _latency_request_by_tts[req_id] = latency_request_id
                mark(latency_request_id, "TTS_REQUEST_START")
        except Exception:
            pass
        logger.debug(f"[TTSRuntime][REQUEST] request_id={req_id} text=\"{text[:60]}\"")
        logger.debug(f"[TTS][{req_id}][QUEUED] text=\"{text[:60]}\"")
        self._set_state(TTSState.QUEUED, req_id, {"text": text})
        self._task_queue.put((req_id, text, completed_event))
        return req_id

    def on_client_playback_started(self, request_id: Optional[str] = None) -> None:
        """Called when connected frontend reports that audio playback has begun."""
        if request_id and self._active_request_id and request_id != self._active_request_id:
            return
        req_id = request_id or self._active_request_id or "UNKNOWN"
        self._set_state(TTSState.PLAYING, req_id)

    def on_client_playback_completed(self, request_id: Optional[str] = None) -> None:
        """Called when connected frontend reports that audio playback has completed."""
        if request_id and self._active_request_id and request_id != self._active_request_id:
            return
        req_id = request_id or self._active_request_id or "UNKNOWN"
        self._set_state(TTSState.COMPLETED, req_id)
        if self._client_playback_event:
            self._client_playback_event.set()

    def on_client_playback_interrupted(self, request_id: Optional[str] = None) -> None:
        """Called when connected frontend reports that audio playback was interrupted."""
        if request_id and self._active_request_id and request_id != self._active_request_id:
            return
        req_id = request_id or self._active_request_id or "UNKNOWN"
        self._set_state(TTSState.INTERRUPTED, req_id)
        if self._client_playback_event:
            self._client_playback_event.set()

    def stop(self) -> None:
        """Interrupts ongoing synthesis and playback immediately."""
        self._stop_event.set()
        with self._state_lock:
            self._interrupted_generations.add(self._stream_generation)
            self._stream_generation += 1
            req_id = self._active_request_id or self._last_request_id or "STOP"
        logger.debug(f"[TTS][{req_id}][INTERRUPTED]")

        # Cancel frontend playback via registered transport egress handler
        try:
            with _egress_lock:
                cancel_fn = _audio_egress_cancel
            if callable(cancel_fn):
                cancel_fn(req_id)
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
        self._set_state(TTSState.INTERRUPTED, req_id)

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

            req_id, raw_text, completed_evt = item
            with self._state_lock:
                self._active_request_id = req_id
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
                # Sanitize text against unsupported scripts
                text = self._sanitize_or_fallback_text(raw_text)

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

                if self._stop_event.is_set():
                    logger.debug(f"[TTS][{req_id}][INTERRUPTED] before synthesis completed.")
                    self._set_state(TTSState.INTERRUPTED, req_id)
                    continue

                samples, sample_rate = self.synthesize(text)
                if latency_request_id:
                    from core.latency_instrumentation import mark
                    mark(latency_request_id, "TTS_FIRST_AUDIO_READY")
                _capture_p019_pcm(audio_test_id, samples, sample_rate, 2)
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

                # Hard safety limit: maximum synthesized duration = 15 seconds
                dur_sec = len(samples) / float(sample_rate) if sample_rate > 0 else 0.0
                if dur_sec > 15.0:
                    logger.error(f"[TTS][REJECT] reason=AUDIO_DURATION_LIMIT duration={dur_sec:.2f}s > 15.0s")
                    self._set_state(TTSState.FAILED, req_id, {"error": "AUDIO_DURATION_LIMIT"})
                    continue

                if self._stop_event.is_set():
                    logger.debug(f"[TTS][{req_id}][INTERRUPTED] before playback start.")
                    self._set_state(TTSState.INTERRUPTED, req_id)
                    continue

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

                if has_client:
                    # Client-Owned Audio: Stream audio egress to connected frontend
                    self._set_state(TTSState.PLAYBACK_STARTING, req_id)
                    logger.debug(f"[TTS][{req_id}][CLIENT_EGRESS] Streaming {len(samples)} samples to frontend (sr={sample_rate})...")

                    self._client_playback_event = threading.Event()
                    sent = send_fn(
                        request_id=req_id,
                        samples=samples,
                        sample_rate=sample_rate,
                        should_abort=lambda gen=current_generation: (
                            self._stop_event.is_set() or gen in self._interrupted_generations
                        ),
                    )

                    if not sent:
                        self._set_state(TTSState.FAILED, req_id, {"error": "Failed to stream TTS audio to client"})
                        logger.error(f"[TTS][{req_id}][FAILED] WebSocket audio egress failed")
                    else:
                        expected_dur = (len(samples) / float(sample_rate)) if sample_rate > 0 else 1.0
                        # Worker waits for frontend to signal completion or timeout
                        self._client_playback_event.wait(timeout=expected_dur + 4.0)

                        if self._stop_event.is_set():
                            if callable(cancel_fn):
                                cancel_fn(req_id)
                            self._set_state(TTSState.INTERRUPTED, req_id)
                            logger.debug(f"[TTS][{req_id}][INTERRUPTED]")
                        else:
                            self._set_state(TTSState.COMPLETED, req_id)
                            logger.debug(f"[TTSRuntime][COMPLETED] request_id={req_id}")
                            logger.debug(f"[TTS][{req_id}][COMPLETED]")

                else:
                    # Standalone hardware playback fallback (isolated tests or headless mode)
                    self._set_state(TTSState.PLAYBACK_STARTING, req_id)
                    logger.debug(f"[TTS][{req_id}][PLAYBACK_START]")

                    self._set_state(TTSState.PLAYING, req_id)
                    logger.debug(f"[TTS][{req_id}][PLAYING]")

                    # Emit real TTS audio level for UI voice orb visualization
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

                    # Delegate to AudioRuntime (blocking so worker waits for full drain)
                    success = self._audio_runtime.play(
                        pcm=samples,
                        sample_rate=sample_rate,
                        channels=2,
                        request_id=req_id,
                        audio_test_id=audio_test_id,
                        blocking=True,
                    )

                    if self._stop_event.is_set():
                        self._set_state(TTSState.INTERRUPTED, req_id)
                        logger.debug(f"[TTS][{req_id}][INTERRUPTED]")
                    elif success:
                        # 4. Draining
                        self._set_state(TTSState.DRAINING, req_id)
                        logger.debug(f"[TTS][{req_id}][DRAINING]")
                        time.sleep(0.05)
                        # 5. Completed
                        self._set_state(TTSState.COMPLETED, req_id)
                        logger.debug(f"[TTSRuntime][COMPLETED] request_id={req_id}")
                        logger.debug(f"[TTS][{req_id}][COMPLETED]")
                    else:
                        self._set_state(TTSState.FAILED, req_id, {"error": "AudioRuntime playback returned False"})
                        logger.error(f"[TTS][{req_id}][FAILED]")

            except Exception as e:
                logger.error(f"[TTS][{req_id}][FAILED] error={e}", exc_info=True)
                self._set_state(TTSState.FAILED, req_id, {"error": str(e)})
            finally:
                self._last_speech_time = time.time()
                if completed_evt:
                    completed_evt.set()
                self._task_queue.task_done()
                self._active_request_id = None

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
