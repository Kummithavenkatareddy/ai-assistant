"""
WakeWordEngine abstraction and implementation for Sam.

Provides continuous, non-blocking wake-word detection for the canonical phrase "hey sam".
Supports custom OpenWakeWord neural models (if trained/placed into model directory)
and provides an isolated keyword fallback detector.
"""

import os
import re
import time
import struct
import threading
from abc import ABC, abstractmethod
from typing import Optional, Dict, Any, List

import numpy as np
import scipy.signal
from services.audio.pyaudio_compat import pyaudio
import speech_recognition as sr

from logs.logger import logger
from config.settings import load_settings
from services.wakeword.diagnostics import get_diagnostics
from services.audio.audio_lock import acquire_microphone

SAMPLE_RATE = 16_000
CHANNELS = 1
SAMPLE_WIDTH = 2
CHUNK_MS = 80
CHUNK_SAMPLES = int(SAMPLE_RATE * CHUNK_MS / 1000)  # 1280 samples per frame


def is_hey_sam_match(text: str) -> bool:
    """
    Strict normalized matching for 'hey sam'.
    Normalizes lowercase, punctuation, and whitespace.
    Rejects standalone 'sam' or arbitrary phrases not containing 'hey sam'.
    Supports acoustic and phonetic variations produced by Faster-Whisper.
    """
    if not text:
        return False
    # Replace non-alphanumeric with spaces and split
    cleaned = re.sub(r"[^\w\s]", " ", text.lower())
    words = cleaned.split()
    if not words:
        return False

    prefix_tokens = {"hey", "hay", "hi", "ay", "a"}
    sam_tokens = {"sam", "sem", "sammy", "samm", "psalm"}
    fused_tokens = {"heysam", "haysam", "hisam"}

    for i in range(len(words) - 1):
        if words[i] in prefix_tokens and words[i + 1] in sam_tokens:
            return True
    for w in words:
        if w in fused_tokens:
            return True
    return False


def is_confirmed_wake_phrase(value: str, configured_phrase: str = "hey sam") -> bool:
    """Accept only the configured wake phrase at the command handoff boundary."""
    clean = re.sub(r"[^\w\s]", " ", (value or "").lower()).strip()
    clean_target = re.sub(r"[^\w\s]", " ", (configured_phrase or "").lower()).strip()
    return " ".join(clean.split()) == " ".join(clean_target.split())


class WakeWordEngine(ABC):
    """Abstract base class for wake-word detection engines."""

    @abstractmethod
    def start(self) -> bool:
        """Starts the wake-word engine and acquires listening resources."""
        pass

    @abstractmethod
    def stop(self) -> None:
        """Stops the wake-word engine and releases resources."""
        pass

    @abstractmethod
    def pause(self) -> None:
        """Pauses wake-word monitoring (e.g., to yield microphone)."""
        pass

    @abstractmethod
    def resume(self) -> None:
        """Resumes wake-word monitoring."""
        pass

    @abstractmethod
    def is_awake(self) -> bool:
        """Returns True if the engine is currently in an active/awake state."""
        pass

    @abstractmethod
    def process_audio(self, audio_data: np.ndarray) -> Optional[str]:
        """Processes a single audio frame and returns detected wake phrase if matched."""
        pass

    @abstractmethod
    def health_check(self) -> Dict[str, Any]:
        """Returns the health and status report of the wake-word engine."""
        pass


class SamWakeWordEngine(WakeWordEngine):
    """
    Authoritative wake-word engine for Sam.
    
    Canonical wake phrase: "hey sam"
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None, audio_device=None):
        if config is None:
            settings = load_settings()
            config = settings.get("wake_words", {})
            
        self.config = config
        from services.audio.audio_utils import AudioDeviceManager, AudioInputDevice
        if audio_device is None:
            try:
                from services.audio.audio_input_runtime import get_audio_input_runtime
                air_mode = get_audio_input_runtime().mode
            except Exception:
                air_mode = "CLIENT_INGRESS"
            if air_mode == "CLIENT_INGRESS":
                self.audio_device = AudioInputDevice(
                    name="Frontend Microphone (Client Ingress)",
                    hostapi="ClientIngress",
                    device_index=-1,
                    samplerate=16000,
                    channels=1,
                )
            else:
                self.audio_device = AudioDeviceManager.get_input_device(caller="SamWakeWordEngine", purpose="wake_detection")
        else:
            self.audio_device = audio_device

        self.phrase = config.get("phrase", "hey sam").lower()
        self.response_phrase = config.get("response_phrase", "Yes?")
        self.wake_response_enabled = config.get("wake_response_enabled", True)
        self.wake_response_text = config.get("wake_response_text", "Yes?")
        self.listen_timeout = config.get("listen_timeout_after_wake", 8)

        self._running = True
        self._is_active = False
        self._pause_event = threading.Event()
        self._pause_event.set()

        # Neural OpenWakeWord & Personalized Verifier setup
        from config.settings import (
            get_wakeword_mode,
            get_wakeword_model_path,
            get_wakeword_verifier_path,
            get_wakeword_threshold,
            get_wakeword_verifier_threshold,
        )
        self.mode = get_wakeword_mode()
        self.custom_model_path = get_wakeword_model_path()
        self.custom_verifier_path = get_wakeword_verifier_path()
        self.wake_threshold = get_wakeword_threshold()
        self.verifier_threshold = get_wakeword_verifier_threshold()

        self.custom_detector = None
        self.speaker_verifier = None
        self._custom_model_loaded = False
        self._verifier_loaded = False
        self.active_detector_type = "keyword_fallback"

        # Check and initialize detectors based on mode
        self._init_detectors()

        # Keyword Fallback setup — strictly "hey sam" and phonetic variants (no standalone "sam")
        fb_cfg = self.config.get("keyword_fallback", {})
        self._fallback_enabled = fb_cfg.get("enabled", True)
        self._keywords = ["hey sam", "hey, sam", "heysam"]
            
        self._sr_recognizer = sr.Recognizer()
        self._detected_keyword: Optional[str] = None
        self._fallback_checking = False
        self._kw_lock = threading.Lock()
        self._was_tts_suppressed = False

        self.last_detection_time_ms: float = 0.0
        self.last_detection_timestamp: float = 0.0
        self._total_frames = 0
        self._processed_audio_seconds = 0.0

        # Metrics and VAD gating
        self._stt_call_timestamps: List[float] = []
        self._stt_durations_ms: List[float] = []
        self._speech_active_seconds: float = 0.0
        self._silent_seconds: float = 0.0
        self._t_last_skip_log: float = 0.0
        self._vad = None
        try:
            from services.audio.vad import SileroVADDetector
            self._vad = SileroVADDetector(threshold=0.45)
        except Exception:
            self._vad = None

        logger.info(f"[WAKE] phrase='{self.phrase}'")
        logger.info(f"[WAKE] mode={self.mode}")
        logger.info(f"[WAKE] detector={self.active_detector_type}")
        logger.info("[WAKE] state=PASSIVE")
        if self.active_detector_type == "keyword_fallback":
            logger.info("[VOICE] WAKE_FALLBACK_ACTIVE mode=keyword_fallback")

    def _init_detectors(self) -> None:
        """Initializes wake detectors according to configured mode (FALLBACK, CUSTOM, AUTO)."""
        from services.wakeword.speaker_verifier import SpeakerWakeVerifier
        from providers.wakeword.openwakeword_provider import OpenWakeWordDetector

        if self.mode == "FALLBACK":
            self.active_detector_type = "keyword_fallback"
            logger.info("[WAKE] Operating in forced keyword fallback mode (VAD-gated Faster-Whisper).")
            return

        # Resolve paths: if a path with directory is given, only use fallback if it's just a filename
        if os.path.exists(self.custom_model_path):
            model_path = self.custom_model_path
        elif not os.path.dirname(self.custom_model_path):
            model_path = self._find_custom_model_file(self.custom_model_path) or self.custom_model_path
        else:
            model_path = self.custom_model_path

        if os.path.exists(self.custom_verifier_path):
            verifier_path = self.custom_verifier_path
        elif not os.path.dirname(self.custom_verifier_path):
            verifier_path = self._find_custom_model_file(self.custom_verifier_path) or self.custom_verifier_path
        else:
            verifier_path = self.custom_verifier_path

        model_exists = bool(model_path and os.path.exists(model_path))
        verifier_exists = bool(verifier_path and os.path.exists(verifier_path))

        if not model_exists:
            missing_str = f"base_model='{model_path}'"
            if self.mode == "CUSTOM":
                self.active_detector_type = "custom_unavailable"
                self._custom_model_loaded = False
                self._verifier_loaded = False
                logger.error(
                    f"[WAKE] CUSTOM mode active but artifacts missing: {missing_str}. "
                    "Wake detection is DEGRADED/UNAVAILABLE. To enable, train models or switch to AUTO/FALLBACK."
                )
                return
            else:
                self.active_detector_type = "keyword_fallback"
                logger.warning(
                    f"[WAKE] AUTO mode: Custom base model missing ({missing_str}). "
                    "Safely falling back to VAD-gated Faster-Whisper keyword fallback."
                )
                return

        try:
            if verifier_exists:
                self.speaker_verifier = SpeakerWakeVerifier(
                    verifier_path=verifier_path,
                    threshold=self.verifier_threshold,
                )
                self._verifier_loaded = self.speaker_verifier.is_loaded
            else:
                self.speaker_verifier = None
                self._verifier_loaded = False

            self.custom_detector = OpenWakeWordDetector(
                model_path=model_path,
                wake_threshold=self.wake_threshold,
                verifier=self.speaker_verifier,
            )
            self._custom_model_loaded = self.custom_detector.start()

            if self._custom_model_loaded:
                if self.speaker_verifier and self._verifier_loaded:
                    self.active_detector_type = "openwakeword_personalized"
                    logger.info(
                        f"[WAKE] Successfully loaded two-stage personalized wake system: "
                        f"model='{model_path}', verifier='{verifier_path}'"
                    )
                else:
                    self.active_detector_type = "openwakeword_neural"
                    logger.info(
                        f"[WAKE] Successfully loaded OpenWakeWord neural model: '{model_path}' "
                        f"(threshold={self.wake_threshold})"
                    )
            else:
                raise RuntimeError("Failed to load base model session.")

        except Exception as exc:
            logger.error(f"[WAKE] Failed to load custom wake pipeline: {exc}")
            if self.mode == "CUSTOM":
                self.active_detector_type = "custom_unavailable"
                self.custom_detector = None
                self.speaker_verifier = None
                logger.error("[WAKE] CUSTOM mode: Operating in DEGRADED/UNAVAILABLE state.")
            else:
                self.active_detector_type = "keyword_fallback"
                self.custom_detector = None
                self.speaker_verifier = None
                logger.warning("[WAKE] AUTO mode: Safely falling back to VAD-gated Faster-Whisper keyword fallback.")

    def _find_custom_model_file(self, filename: str) -> Optional[str]:
        """Resolves custom wake word model path in models/ or openwakeword directory."""
        candidates = [
            os.path.join("models", "wakeword", filename),
            os.path.join("models", filename),
            os.path.join("assets", "models", filename)
        ]
        try:
            import openwakeword
            oww_dir = os.path.join(os.path.dirname(openwakeword.__file__), "resources", "models")
            candidates.append(os.path.join(oww_dir, filename))
        except Exception:
            pass

        for p in candidates:
            if os.path.exists(p):
                return p
        return None

    def start(self) -> bool:
        self._running = True
        self._is_active = False
        logger.info(f"[WAKE] phrase='{self.phrase}'")
        logger.info(f"[WAKE] detector={self.active_detector_type}")
        logger.info("[WAKE] state=PASSIVE")
        return True

    def stop(self) -> None:
        self._running = False
        self._is_active = False
        logger.info("[WAKE] state=STOPPED")

    def pause(self) -> None:
        logger.info("[WAKE] state=PAUSED (microphone yielded)")
        self._pause_event.clear()

    def resume(self) -> None:
        logger.info("[WAKE] state=PASSIVE (monitoring resumed)")
        self._pause_event.set()

    def is_awake(self) -> bool:
        return self._is_active

    def reset_scores(self) -> None:
        """Resets scores without wiping preprocessor feature buffers."""
        self._is_active = False
        if self.custom_detector is not None and hasattr(self.custom_detector, "reset_scores"):
            self.custom_detector.reset_scores()

    def reset(self, clear_preprocessor: bool = False) -> None:
        """Resets wake word engine state."""
        self._is_active = False
        if self.custom_detector is not None and hasattr(self.custom_detector, "reset"):
            self.custom_detector.reset(clear_preprocessor=clear_preprocessor)

    def process_audio(self, audio_data: np.ndarray) -> Optional[str]:
        """Processes audio array for neural inference if active, with fallback keyword support."""
        if self.custom_detector is not None and self.custom_detector.is_running:
            res = self.custom_detector.feed_audio(audio_data)
            if res and res.get("status") == "WAKE_CONFIRMED":
                self._on_detected("hey sam", float(res.get("score", 1.0)))
                return "hey sam"
            return None

        # Fallback keyword checking when custom neural detector is not loaded
        with self._kw_lock:
            if self._detected_keyword:
                detected = self._detected_keyword
                self._detected_keyword = None
                self._on_detected(detected, 1.0)
                return detected

        if self.active_detector_type == "keyword_fallback" and self._fallback_enabled:
            if audio_data.dtype in (np.float32, np.float64):
                f_chunk = audio_data.astype(np.float32)
            else:
                f_chunk = audio_data.astype(np.float32) / 32768.0

            if not hasattr(self, "_fb_rolling_buffer"):
                self._fb_rolling_buffer = []
                self._t_last_fb_check = 0.0

            self._fb_rolling_buffer.append(f_chunk)
            if len(self._fb_rolling_buffer) > int(2000 / CHUNK_MS):
                self._fb_rolling_buffer.pop(0)

            now = time.time()
            if len(self._fb_rolling_buffer) >= int(800 / CHUNK_MS) and (now - self._t_last_fb_check >= 0.8):
                window_audio = np.concatenate(self._fb_rolling_buffer)
                window_rms = float(np.sqrt(np.mean(window_audio ** 2)))
                if window_rms >= 0.008:
                    with self._kw_lock:
                        if not self._fallback_checking:
                            self._fallback_checking = True
                            self._t_last_fb_check = now
                            threading.Thread(
                                target=self._run_keyword_check_async,
                                args=(np.array(window_audio, copy=True),),
                                daemon=True,
                                name="WakeWordKeywordCheckStreamThread",
                            ).start()

        return None

    def wait_for_wake_word(self, should_stop=None) -> Optional[str]:
        """
        Continuous passive monitoring loop. Returns detected wake phrase when heard.
        """
        self._running = True
        while not self._pause_event.is_set():
            if should_stop and should_stop():
                return None
            time.sleep(0.05)

        # 1. Single Microphone Owner: if AudioInputRuntime is streaming, consume from it directly
        try:
            from services.audio.audio_input_runtime import get_audio_input_runtime
            air = get_audio_input_runtime()
            if air and air.is_streaming():
                import queue
                frame_q = queue.Queue(maxsize=100)
                def _ww_consumer(chunk_f32, rms):
                    try:
                        frame_q.put_nowait((chunk_f32, rms))
                    except queue.Full:
                        pass
                air.add_consumer("SamWakeWordEngineQueue", _ww_consumer)
                try:
                    while self._running:
                        if should_stop and should_stop():
                            return None
                        if not self._pause_event.is_set():
                            return None
                        with self._kw_lock:
                            if self._detected_keyword:
                                detected = self._detected_keyword
                                self._detected_keyword = None
                                self._on_detected(detected, 1.0)
                                return detected
                        try:
                            chunk_f32, rms = frame_q.get(timeout=0.1)
                        except queue.Empty:
                            continue
                        int16_chunk = np.clip(chunk_f32 * 32768.0, -32768, 32767).astype(np.int16)
                        matched = self.process_audio(int16_chunk)
                        if matched:
                            return matched
                finally:
                    air.remove_consumer("SamWakeWordEngineQueue")
                return None
        except Exception as air_exc:
            logger.debug(f"[WakeWord] AudioInputRuntime consumer fallback: {air_exc}")

        if pyaudio is None:
            logger.error("[WakeWord] PyAudio is not installed.")
            return None

        with acquire_microphone("SamWakeWordEngine"):
            from services.audio.audio_utils import AudioDeviceManager, validate_audio_device
            pa = AudioDeviceManager.get_pyaudio()
            if pa is None:
                logger.error("[WakeWord] PyAudio is not available.")
                time.sleep(1.0)
                return None

            dev_meta = self.audio_device
            input_device_idx = dev_meta.device_index
            native_rate = dev_meta.samplerate
            native_channels = dev_meta.channels

            val_res = validate_audio_device(
                pa,
                direction="INPUT",
                device_index=input_device_idx,
                rate=native_rate,
                channels=native_channels
            )

            # Attempt to open stream (prefer native rate/channels of resolved device)
            stream = None
            for rate_try, ch_try in [
                (native_rate, native_channels),
                (48000, 2),
                (44100, 2),
                (SAMPLE_RATE, CHANNELS),
            ]:
                try:
                    frames_per_buf = int(CHUNK_SAMPLES * (rate_try / SAMPLE_RATE))
                    stream = pa.open(
                        rate=rate_try,
                        channels=ch_try,
                        format=pyaudio.paInt16,
                        input=True,
                        input_device_index=input_device_idx,
                        frames_per_buffer=frames_per_buf,
                    )
                    native_rate = rate_try
                    native_channels = ch_try
                    break
                except Exception:
                    continue

            if stream is None:
                logger.error(
                    f"[AUDIO_DEVICE] LOST\n"
                    f"device_index={input_device_idx}\n"
                    f"[AUDIO_DEVICE] UNAVAILABLE\n"
                    f"assistant_state=VOICE_DEGRADED"
                )
                logger.error("[WakeWord] Failed to open microphone stream with resolved device.")
                time.sleep(1.0)
                return None

            logger.info("[VOICE] AUDIO_STREAM_OPENED")
            logger.info(
                f"[VOICE] DETECTOR_FORMAT\n"
                f"sample_rate={SAMPLE_RATE}\n"
                f"channels=1\n"
                f"dtype=float32\n"
                f"frame_samples={CHUNK_SAMPLES}"
            )

            # Check for diagnostic mode
            if os.getenv("VOICE_DIAGNOSTIC_MODE", "false").lower().strip() == "true":
                self._run_voice_diagnostic(stream, native_rate, native_channels)

            native_chunk_samples = int(CHUNK_SAMPLES * (native_rate / SAMPLE_RATE))
            rolling_buffer: List[np.ndarray] = []
            max_rolling_chunks = int(2_000 / CHUNK_MS)  # 2.0s rolling window = 25 chunks of 80ms
            min_check_chunks = int(800 / CHUNK_MS)      # minimum 800ms before first check
            
            t_last_heartbeat = time.time()
            t_last_fallback_heartbeat = time.time()
            t_last_check = 0.0
            heartbeat_samples: List[float] = []
            first_frame = True

            try:
                while self._running:
                    if should_stop and should_stop():
                        return None

                    if not self._pause_event.is_set():
                        return None

                    with self._kw_lock:
                        if self._detected_keyword:
                            detected = self._detected_keyword
                            self._detected_keyword = None
                            self._on_detected(detected, 1.0)
                            return detected

                    try:
                        raw_chunk = stream.read(native_chunk_samples, exception_on_overflow=False)
                    except Exception as exc:
                        logger.debug(f"[WakeWord] Stream read warning: {exc}")
                        continue

                    if first_frame:
                        first_frame = False
                        logger.debug("[VOICE] AUDIO_FRAME_RECEIVED")

                    self._total_frames += 1
                    from events.state import increment_audio_frames
                    increment_audio_frames()

                    # Convert to 16kHz mono int16 array in memory
                    raw_int16 = np.frombuffer(raw_chunk, dtype=np.int16)
                    if native_channels > 1 and len(raw_int16) % native_channels == 0:
                        raw_int16 = raw_int16.reshape(-1, native_channels).mean(axis=1).astype(np.int16)

                    if native_rate != SAMPLE_RATE:
                        raw_float = raw_int16.astype(np.float32)
                        num_target = int(len(raw_float) * SAMPLE_RATE / native_rate)
                        resampled = scipy.signal.resample(raw_float, num_target)
                        audio_int16 = np.clip(resampled, -32768, 32767).astype(np.int16)
                    else:
                        audio_int16 = raw_int16

                    float_chunk = audio_int16.astype(np.float32) / 32768.0
                    peak_amp = float(np.max(np.abs(float_chunk)))
                    rms_val = float(np.sqrt(np.mean(float_chunk**2))) if len(float_chunk) > 0 else 0.0
                    get_diagnostics().record_audio_frame(peak_amp)

                    heartbeat_samples.append(rms_val)

                    # Periodic Audio Heartbeat (~every 2.0 seconds)
                    now = time.time()
                    if now - t_last_heartbeat >= 2.0:
                        hb_rms = float(np.mean(heartbeat_samples)) if heartbeat_samples else 0.0
                        hb_peak = float(np.max(heartbeat_samples)) if heartbeat_samples else 0.0
                        elapsed_sec = (self._total_frames * CHUNK_MS) / 1000.0

                        # Calculate calls/minute and avg STT duration
                        cutoff = now - 60.0
                        self._stt_call_timestamps = [t for t in self._stt_call_timestamps if t >= cutoff]
                    # Check TTS audio ownership state
                    is_tts_active = False
                    barge_in_enabled = False
                    try:
                        from services.tts_service import get_tts_service
                        tts_svc = get_tts_service()
                        is_tts_active = tts_svc.is_playback_active() or tts_svc.is_speaking_or_cooldown(0.3)
                        barge_in_enabled = tts_svc.is_barge_in_enabled()
                    except Exception:
                        pass

                    # 10s Heartbeat Check (suppressed during active TTS playback to prevent log contention)
                    if not is_tts_active and (now - t_last_heartbeat >= 2.0):
                        elapsed_sec = self._total_frames / (SAMPLE_RATE / CHUNK_SAMPLES)
                        if heartbeat_samples:
                            heartbeat_array = np.asarray(heartbeat_samples)
                            logger.debug(
                                f"[WakeWord][HEARTBEAT_INPUT]\n"
                                f"variable=heartbeat_samples\n"
                                f"type={type(heartbeat_samples).__name__}\n"
                                f"item_type={type(heartbeat_samples[0]).__name__}\n"
                                f"dtype={heartbeat_array.dtype}\n"
                                f"shape={heartbeat_array.shape}\n"
                                f"ndim={heartbeat_array.ndim}\n"
                                f"length={len(heartbeat_samples)}\n"
                                f"detector_expected_frame_samples={CHUNK_SAMPLES}"
                            )
                            hb_audio = heartbeat_array.reshape(-1).astype(np.float32, copy=False)
                        else:
                            hb_audio = np.array([], dtype=np.float32)
                        hb_rms = float(np.sqrt(np.mean(hb_audio**2))) if len(hb_audio) > 0 else 0.0
                        hb_peak = float(np.max(np.abs(hb_audio))) if len(hb_audio) > 0 else 0.0
                        stt_calls_min = len(self._stt_call_timestamps)
                        recent_durs = self._stt_durations_ms[-10:] if self._stt_durations_ms else []
                        avg_stt_ms = (sum(recent_durs) / len(recent_durs)) if recent_durs else 0.0

                        logger.debug(
                            f"[VOICE] AUDIO_HEARTBEAT frames={self._total_frames} "
                            f"seconds={elapsed_sec:.1f} rms={hb_rms:.5f} peak={hb_peak:.5f} "
                            f"device_index={input_device_idx} sample_rate={native_rate} channels={native_channels} "
                            f"stt_calls_min={stt_calls_min} avg_stt_ms={avg_stt_ms:.1f} "
                            f"speech_sec={self._speech_active_seconds:.1f} silent_sec={self._silent_seconds:.1f}"
                        )
                        heartbeat_samples.clear()
                        t_last_heartbeat = now
                    elif is_tts_active:
                        heartbeat_samples.clear()
                        t_last_heartbeat = now

                    # 1. Personalized custom OpenWakeWord detector path
                    if self.custom_detector is not None and self.custom_detector.is_running and not is_tts_active:
                        t0 = time.time()
                        event = self.custom_detector.feed_audio(audio_int16)
                        dur_ms = (time.time() - t0) * 1000
                        if event and event.get("status") == "WAKE_CONFIRMED":
                            self.last_detection_time_ms = dur_ms
                            self._on_detected("hey sam", float(event.get("score", 1.0)))
                            return "hey sam"

                    # 2. Keyword fallback path (VAD-gated rolling window to avoid CPU saturation)
                    elif self.active_detector_type == "keyword_fallback" and self._fallback_enabled and self._keywords:
                        rolling_buffer.append(float_chunk)
                        if len(rolling_buffer) > max_rolling_chunks:
                            rolling_buffer.pop(0)

                        self._processed_audio_seconds += (CHUNK_MS / 1000.0)

                        # Periodic Fallback Heartbeat (~every 10s)
                        if not is_tts_active and (now - t_last_fallback_heartbeat >= 10.0):
                            logger.debug(
                                f"[VOICE] WAKE_FALLBACK_HEARTBEAT processed_audio_seconds={self._processed_audio_seconds:.1f}"
                            )
                            t_last_fallback_heartbeat = now
                        elif is_tts_active:
                            t_last_fallback_heartbeat = now

                        # Energy & VAD check on rolling window: only evaluate when speech is detected
                        if len(rolling_buffer) >= min_check_chunks and (now - t_last_check >= 0.8):
                            window_audio = np.concatenate(rolling_buffer)
                            window_rms = float(np.sqrt(np.mean(window_audio**2)))
                            window_peak = float(np.max(np.abs(window_audio)))

                            # VAD / Speech Activity Gate:
                            is_speech = False
                            if window_rms >= 0.008 and window_peak >= 0.025:
                                if self._vad:
                                    try:
                                        speech_segs = self._vad.get_speech_segments(window_audio)
                                        is_speech = len(speech_segs) > 0
                                    except Exception:
                                        is_speech = True
                                else:
                                    is_speech = True

                            # Under active TTS, enforce TTS_SUPPRESSION
                            if is_tts_active:
                                logger.debug(
                                    f"[WAKE_DURING_TTS] rms={window_rms:.5f} speech={is_speech} "
                                    f"tts_active=true barge_in_enabled={barge_in_enabled} "
                                    f"barge_in_triggered=false reason=TTS_SUPPRESSION"
                                )
                                t_last_check = now
                                continue

                            if not is_speech:
                                self._silent_seconds += (now - t_last_check)
                                if now - self._t_last_skip_log >= 2.0:
                                    logger.debug("[WAKE][SKIP] reason=NO_SPEECH")
                                    self._t_last_skip_log = now
                                t_last_check = now
                            else:
                                self._speech_active_seconds += (now - t_last_check)
                                logger.debug(f"[WAKE][VAD] speech=true rms={window_rms:.5f}")
                                logger.debug(
                                    "[WAKE][PASSIVE] vad=true wake_confirmed=false action=DISCARD"
                                )
                                with self._kw_lock:
                                    should_run = not self._fallback_checking
                                    if should_run:
                                        self._fallback_checking = True
                                    else:
                                        self._pending_audio = np.array(window_audio, copy=True)
                                if should_run:
                                    t_last_check = now
                                    audio_copy = np.array(window_audio, copy=True)
                                    threading.Thread(
                                        target=self._run_keyword_check_async,
                                        args=(audio_copy,),
                                        daemon=True,
                                        name="WakeWordKeywordCheckThread"
                                    ).start()

            except Exception as exc:
                logger.error(f"[WakeWord] Exception in loop: {exc}")
                return None
            finally:
                if stream is not None:
                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception:
                        pass

        return None

    def _run_voice_diagnostic(self, stream, native_rate: int, native_channels: int) -> None:
        """Captures ~5.0s audio for hardware diagnostic report."""
        try:
            logger.info("[VOICE_DIAGNOSTIC] Starting 5.0s microphone capture diagnostic...")
            native_chunk_samples = int(CHUNK_SAMPLES * (native_rate / SAMPLE_RATE))
            total_chunks = int(5.0 / (CHUNK_MS / 1000.0))
            diag_chunks = []
            for _ in range(total_chunks):
                raw = stream.read(native_chunk_samples, exception_on_overflow=False)
                diag_chunks.append(raw)

            full_bytes = b"".join(diag_chunks)
            arr = np.frombuffer(full_bytes, dtype=np.int16)
            if native_channels > 1 and len(arr) % native_channels == 0:
                arr = arr.reshape(-1, native_channels).mean(axis=1).astype(np.int16)
            float_diag = arr.astype(np.float32) / 32768.0
            rms = float(np.sqrt(np.mean(float_diag**2))) if len(float_diag) > 0 else 0.0
            peak = float(np.max(np.abs(float_diag))) if len(float_diag) > 0 else 0.0
            non_silent_ratio = float(np.count_nonzero(np.abs(float_diag) > 0.01)) / max(len(float_diag), 1)
            logger.debug(
                f"[VOICE_DIAGNOSTIC] duration=5.0s sample_rate={native_rate} "
                f"rms={rms:.5f} peak={peak:.5f} non_silent_ratio={non_silent_ratio:.2f}"
            )
        except Exception as exc:
            logger.warning(f"[VOICE_DIAGNOSTIC] Diagnostic failed: {exc}")

    def _run_keyword_check_async(self, audio_arr: np.ndarray) -> None:
        """Runs fast local speech recognition keyword check with TTS feedback suppression."""
        try:
            # TTS Suppression Guard
            try:
                from services.tts_service import get_tts_service
                tts_svc = get_tts_service()
                if tts_svc.is_speaking_or_cooldown(0.5):
                    if not self._was_tts_suppressed:
                        logger.debug("[VOICE] WAKE_SUPPRESSED reason=TTS")
                        self._was_tts_suppressed = True
                    return
                else:
                    if self._was_tts_suppressed:
                        logger.debug("[VOICE] WAKE_RESUMED")
                        self._was_tts_suppressed = False
            except Exception:
                pass

            # VAD check guard: Skip STT immediately if audio is silence
            rms = float(np.sqrt(np.mean(audio_arr**2))) if len(audio_arr) > 0 else 0.0
            peak = float(np.max(np.abs(audio_arr))) if len(audio_arr) > 0 else 0.0
            if rms < 0.008 and peak < 0.025:
                logger.debug("[WAKE][SKIP] reason=NO_SPEECH")
                return

            # Peak-normalize the audio segment with safe gain cap
            from services.audio.audio_utils import normalize_audio
            norm_audio = normalize_audio(audio_arr, target_peak=0.9, max_gain=3.0)

            candidate_dur_ms = (len(audio_arr) / float(SAMPLE_RATE)) * 1000.0
            t0 = time.time()
            from providers.stt.stt_provider import get_active_stt_engine
            stt = get_active_stt_engine()
            res = stt.transcribe(
                norm_audio,
                language="en",
                initial_prompt="Hey Sam.",
                condition_on_previous_text=False,
                temperature=0.0
            )
            text = res.text.lower().strip()
            dur_ms = (time.time() - t0) * 1000

            now_ts = time.time()
            self._stt_call_timestamps.append(now_ts)
            self._stt_durations_ms.append(dur_ms)

            logger.debug(f"[WAKE][STT] candidate_duration_ms={candidate_dur_ms:.0f} transcription_ms={dur_ms:.0f}")

            if text:
                logger.debug(f"[WakeWord] Keyword check transcript: '{text}' ({dur_ms:.0f}ms)")
                # Strict matching for "hey sam"
                if is_hey_sam_match(text):
                    logger.info(f"[VOICE] WAKE_CANDIDATE phrase=\"{self.phrase}\"")
                    logger.info(f"[VOICE] WAKE_DETECTED phrase=\"{self.phrase}\"")
                    get_diagnostics().record_fallback_check(text, "hey sam")
                    self.last_detection_time_ms = dur_ms
                    with self._kw_lock:
                        self._detected_keyword = self.phrase
                    return
                logger.debug(
                    f"[STT][PASSIVE_DISCARD] transcript_length={len(text)} "
                    f"reason=\"wake_not_confirmed\""
                )
        except Exception as exc:
            logger.debug(f"[WakeWord] Local keyword check error: {exc}")
        finally:
            with self._kw_lock:
                pending = getattr(self, "_pending_audio", None)
                self._pending_audio = None
                if pending is not None and self._running and not self._detected_keyword:
                    threading.Thread(
                        target=self._run_keyword_check_async,
                        args=(pending,),
                        daemon=True,
                        name="WakeWordKeywordCheckPendingThread"
                    ).start()
                else:
                    self._fallback_checking = False

    def _on_detected(self, name: str, score: float) -> None:
        self.last_detection_timestamp = time.time()
        self._is_active = True
        logger.info(f"[WAKE] detected phrase='{self.phrase}' (matched='{name}', score={score:.2f})")
        logger.info("[WAKE] state=ACTIVE")

    def health_check(self) -> Dict[str, Any]:
        return {
            "status": "RUNNING" if self._running else "STOPPED",
            "phrase": self.phrase,
            "mode": getattr(self, "mode", "AUTO"),
            "detector": self.active_detector_type,
            "active": self._is_active,
            "last_detection_ms": self.last_detection_time_ms,
            "last_detection_ts": self.last_detection_timestamp,
            "custom_model_loaded": getattr(self, "_custom_model_loaded", False),
            "verifier_loaded": getattr(self, "_verifier_loaded", False),
            "custom_detector": self.custom_detector.health_check() if getattr(self, "custom_detector", None) else None,
            "speaker_verifier": self.speaker_verifier.health_check() if getattr(self, "speaker_verifier", None) else None,
        }
