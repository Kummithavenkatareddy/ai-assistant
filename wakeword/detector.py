"""
Wake word detector for Buddy.

Strategy:
  - For "hey_jarvis" (and other OpenWakeWord models): use neural ONNX inference
    via the openwakeword library, streaming raw PCM audio from the microphone.
  - For "buddy" / "hey buddy": no pre-trained OpenWakeWord model exists, so we
    fall back to a quick SpeechRecognition + Whisper transcription check every
    few seconds.  This is configurable via config/settings.json.
"""

import os
import struct
import time
import threading
from datetime import datetime
from typing import Optional

import numpy as np
try:
    import pyaudio
except ImportError:
    pyaudio = None
import speech_recognition as sr
from openwakeword.model import Model as OWWModel

from config.settings import load_settings
from logs.logger import logger
from wakeword.diagnostics import get_diagnostics
from speech.audio_lock import acquire_microphone

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SAMPLE_RATE = 16_000          # Hz – required by OpenWakeWord
CHANNELS = 1
SAMPLE_WIDTH = 2              # 16-bit PCM
CHUNK_MS = 80                 # milliseconds per audio frame fed to OWW
CHUNK_SAMPLES = int(SAMPLE_RATE * CHUNK_MS / 1000)  # 1 280 samples per frame


def _find_model_file(filename: str) -> Optional[str]:
    """Resolve the absolute path to an OpenWakeWord ONNX model file."""
    import openwakeword
    model_dir = os.path.join(os.path.dirname(openwakeword.__file__), "resources", "models")
    full_path = os.path.join(model_dir, filename)
    if os.path.exists(full_path):
        return full_path
    logger.error(f"Wake word model file not found: {full_path}")
    return None


class WakeWordDetector:
    """
    Hybrid wake word detector.

    1. Streams audio to OpenWakeWord for neural model-based detection
       (e.g. 'hey_jarvis').
    2. Optionally runs a periodic keyword check using SpeechRecognition +
       Whisper for phrases that have no pre-trained ONNX model
       (e.g. 'buddy', 'hey buddy').
    """

    def __init__(self):
        settings = load_settings()
        ww_cfg = settings["wake_words"]

        self._response_phrase: str = ww_cfg.get("response_phrase", "Yes?")
        self._wake_response_enabled: bool = ww_cfg.get("wake_response_enabled", True)
        self._wake_response_text: str = ww_cfg.get("wake_response_text", "Yes?")
        self._listen_timeout: int = ww_cfg.get("listen_timeout_after_wake", 8)

        # ---- Neural models (OpenWakeWord) ----------------------------------
        self._oww_model: Optional[OWWModel] = None
        self._oww_names: list[str] = []         # model keys used in predictions

        enabled_models = {
            name: cfg
            for name, cfg in ww_cfg.get("models", {}).items()
            if cfg.get("enabled", False)
        }

        if enabled_models:
            model_paths: list[str] = []
            for name, cfg in enabled_models.items():
                path = _find_model_file(cfg["model_file"])
                if not path:
                    logger.info(f"Model file '{cfg['model_file']}' not found. Attempting dynamic download...")
                    try:
                        import openwakeword.utils
                        openwakeword.utils.download_models()
                        path = _find_model_file(cfg["model_file"])
                    except Exception as download_err:
                        logger.error(f"Failed to dynamically download openwakeword models: {download_err}")
                if path:
                    model_paths.append(path)
                    self._oww_names.append(name)

            if model_paths:
                try:
                    self._oww_model = OWWModel(
                        wakeword_models=model_paths,
                        inference_framework="onnx",
                    )
                    logger.info(
                        f"Loaded OpenWakeWord neural models: {self._oww_names}"
                    )
                except Exception as exc:
                    logger.error(f"Failed to load OpenWakeWord model: {exc}")
                    self._oww_model = None

        # Store per-model thresholds
        self._thresholds: dict[str, float] = {
            name: cfg.get("threshold", 0.5)
            for name, cfg in enabled_models.items()
        }

        # ---- Keyword fallback (SpeechRecognition) --------------------------
        fb_cfg = ww_cfg.get("keyword_fallback", {})
        self._fallback_enabled: bool = fb_cfg.get("enabled", True)
        self._keywords: list[str] = [kw.lower() for kw in fb_cfg.get("keywords", [])]
        self._sr_recognizer = sr.Recognizer()

        if self._oww_model is None and not (self._fallback_enabled and self._keywords):
            raise RuntimeError(
                "No wake word strategy is configured. "
                "Enable at least one model or enable keyword fallback."
            )

        # For asynchronous background keyword fallback checks
        self._detected_keyword: Optional[str] = None
        self._fallback_checking: bool = False
        self._kw_lock = threading.Lock()  # Guards _detected_keyword and _fallback_checking
        self.last_detection_time_ms: float = 0.0
        self.last_detection_timestamp: float = 0.0

        # Pause/resume support: when cleared, the streaming loop exits to release the mic
        self._pause_event = threading.Event()
        self._pause_event.set()  # Not paused by default

        logger.info(
            f"WakeWordDetector ready | "
            f"neural={'yes' if self._oww_model else 'no'} | "
            f"keyword fallback={'yes, keywords=' + str(self._keywords) if self._fallback_enabled else 'no'}"
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def pause(self):
        """Signal the detector to release the microphone and stop streaming."""
        logger.info("[WakeWord] Pause requested by external component.")
        self._pause_event.clear()

    def resume(self):
        """Allow the detector to proceed on next wait_for_wake_word() call."""
        logger.info("[WakeWord] Resume requested — detector will re-acquire mic on next loop.")
        self._pause_event.set()


    def wait_for_wake_word(self, should_stop=None) -> Optional[str]:
        """
        Block until a wake word is detected or the stop condition is met.

        Returns:
            str: Name of the detected wake word (e.g. 'hey_jarvis' or 'buddy'), or None if stopped.
        """
        if pyaudio is None:
            logger.error("PyAudio is not installed. Wake word detection is unavailable.")
            raise RuntimeError("PyAudio is not installed. Wake word detection is unavailable.")

        with acquire_microphone("WakeWordDetector"):
            pa = pyaudio.PyAudio()
            try:
                from speech.audio_utils import get_best_input_device_index
                input_device_idx = get_best_input_device_index(pa)
                device_info = pa.get_device_info_by_index(input_device_idx)
                logger.info(f"[Audio] Selected input device: {device_info.get('name')} (Index: {input_device_idx})")
            except Exception as e:
                logger.warning(f"[Audio] Failed to get selected input device info: {e}")
                input_device_idx = None

            stream = pa.open(
                rate=SAMPLE_RATE,
                channels=CHANNELS,
                format=pyaudio.paInt16,
                input=True,
                input_device_index=input_device_idx,
                frames_per_buffer=CHUNK_SAMPLES,
            )
            logger.info("[Audio] Device Opened")

            # A small rolling audio buffer for the SR-based fallback
            fallback_buffer: list[bytes] = []
            # How many chunks to accumulate before running SR (~2 s)
            fallback_chunks_needed = int(2_000 / CHUNK_MS)
            fallback_counter = 0

            try:
                while True:
                    if should_stop and should_stop():
                        logger.info("[WakeWord] Stop condition met, exiting wait_for_wake_word loop.")
                        return None

                    # Check if paused by another component needing the mic
                    if not self._pause_event.is_set():
                        logger.info("[WakeWord] Paused — releasing microphone for another component.")
                        return None

                    with self._kw_lock:
                        if self._detected_keyword:
                            detected = self._detected_keyword
                            self._detected_keyword = None
                            self._on_detected(detected, 1.0)
                            # logger.info(f"[WakeWord] Wake event emitted: '{detected}'")
                            return detected

                    raw_chunk = stream.read(CHUNK_SAMPLES, exception_on_overflow=False)
                    # logger.debug(f"[Audio] Samples Received: {len(raw_chunk)} bytes")
                    
                    from ws.events import increment_audio_frames
                    increment_audio_frames()

                    # Record audio frame amplitude for diagnostics
                    audio_int16_raw = np.frombuffer(raw_chunk, dtype=np.int16)
                    peak_amp = float(np.max(np.abs(audio_int16_raw))) / 32768.0
                    get_diagnostics().record_audio_frame(peak_amp)

                    # ---- Neural model check -----------------------------------
                    if self._oww_model is not None:
                        audio_int16 = np.frombuffer(raw_chunk, dtype=np.int16)
                        predict_start = time.time()
                        predictions = self._oww_model.predict(audio_int16)
                        predict_dur_ms = (time.time() - predict_start) * 1000
                        for model_name, score in predictions.items():
                            cfg_key = self._resolve_config_key(model_name)
                            threshold = self._thresholds.get(cfg_key, 0.5)
                            # Record diagnostic data
                            get_diagnostics().record_neural_check(cfg_key or model_name, score, threshold)
                            logger.debug(
                                f"[WakeWord] Neural: model={cfg_key or model_name}, "
                                f"score={score:.4f}, threshold={threshold}, "
                                f"result={'PASS' if score >= threshold else 'BELOW'}"
                            )
                            if score >= threshold:
                                detected_name = cfg_key or model_name
                                detection_latency = (time.time() - predict_start) * 1000
                                get_diagnostics().record_detection_latency(detection_latency)
                                self._on_detected(detected_name, score)
                                self.last_detection_time_ms = predict_dur_ms
                                # logger.info(f"[WakeWord] Wake event emitted: '{detected_name}' (latency={detection_latency:.1f}ms)")
                                return detected_name

                    # ---- Keyword fallback (run every ~2 s) --------------------
                    if self._fallback_enabled and self._keywords:
                        fallback_buffer.append(raw_chunk)
                        fallback_counter += 1
                        if fallback_counter >= fallback_chunks_needed:
                            with self._kw_lock:
                                should_run = not self._fallback_checking
                                if should_run:
                                    self._fallback_checking = True
                            if should_run:
                                logger.debug("[WakeWord] Keyword fallback running")
                                chunks_copy = list(fallback_buffer)
                                
                                def run_check():
                                    try:
                                        detected = self._check_keyword_in_audio(chunks_copy, pa)
                                        if detected:
                                            with self._kw_lock:
                                                self._detected_keyword = detected
                                    finally:
                                        with self._kw_lock:
                                            self._fallback_checking = False
                                        
                                threading.Thread(target=run_check, daemon=True).start()
                            else:
                                logger.debug("[WakeWord] Skipping keyword fallback check because the previous query is still in progress.")
                                
                            fallback_buffer.clear()
                            fallback_counter = 0

            except KeyboardInterrupt:
                logger.info("Wake word listening interrupted.")
                raise
            except Exception as exc:
                logger.error(f"Error in wake word detection loop: {exc}")
                raise
            finally:
                stream.stop_stream()
                stream.close()
                pa.terminate()

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _resolve_config_key(self, oww_model_name: str) -> str:
        """
        OpenWakeWord returns keys like 'hey_jarvis_v0.1'; map to our
        config key (e.g. 'hey_jarvis').
        """
        for cfg_name in self._oww_names:
            if cfg_name in oww_model_name:
                return cfg_name
        return oww_model_name

    def _check_keyword_in_audio(
        self, chunks: list[bytes], pa: pyaudio.PyAudio
    ) -> Optional[str]:
        """
        Transcribe the buffered chunks using SpeechRecognition and check for
        keywords.
        """
        try:
            # Pass raw PCM frames directly to sr.AudioData (avoiding double WAV header wrap/corruption)
            audio_data = sr.AudioData(
                b"".join(chunks), SAMPLE_RATE, SAMPLE_WIDTH
            )

            # Use the SR built-in backend for a very fast check first
            try:
                recognize_start = time.time()
                text = self._sr_recognizer.recognize_google(audio_data).lower()
                recognize_dur_ms = (time.time() - recognize_start) * 1000
                logger.debug(f"[WakeWord] Google transcript: '{text}' ({recognize_dur_ms:.0f}ms)")
            except sr.UnknownValueError:
                logger.debug("[WakeWord] Google transcript: (UnknownValueError - no speech detected)")
                get_diagnostics().record_fallback_check(None, None, error="UnknownValueError")
                return None
            except sr.RequestError as exc:
                logger.error(f"[WakeWord] Google transcript: (RequestError: {exc})")
                get_diagnostics().record_fallback_check(None, None, error=str(exc))
                return None

            for kw in self._keywords:
                if kw in text:
                    logger.info(f"[WakeWord] Keyword matched: '{kw}' in '{text}'")
                    get_diagnostics().record_fallback_check(text, kw)
                    get_diagnostics().record_detection_latency(recognize_dur_ms)
                    self.last_detection_time_ms = recognize_dur_ms
                    return kw
            
            # No keyword matched
            get_diagnostics().record_fallback_check(text, None)
        except Exception as exc:
            logger.error(f"[WakeWord] Keyword fallback exception: {exc}", exc_info=True)
            get_diagnostics().record_fallback_check(None, None, error=str(exc))

        return None

    def _on_detected(self, name: str, score: float) -> None:
        self.last_detection_timestamp = time.time()
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        logger.info(
            f"[{ts}] Wake word detected: '{name}' (score={score:.3f})"
        )
