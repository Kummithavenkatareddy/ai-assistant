"""
Push-to-Talk and Microphone Controller for Sam Desktop Control Center.

Coordinates manual speech capture, real-time RMS amplitude calculation,
hardware-synchronized wake-word yielding, Faster-Whisper STT invocation,
and unified input pipeline command submission.
"""

import time
import threading
from typing import Optional, List, Any
import numpy as np
import scipy.signal

from PySide6.QtCore import QObject, Signal
from logs.logger import logger
from core.events import emit_event
from services.audio.audio_lock import acquire_microphone
from services.audio.audio_utils import AudioDeviceManager
from providers.stt.faster_whisper import get_stt_engine
from core.unified_input_pipeline import get_unified_pipeline


class PushToTalkController(QObject):
    """
    Manages push-to-talk audio recording, audio waveform emission,
    STT transcription, and mic hardware coordination.
    """

    # Signals for UI feedback
    status_changed = Signal(str)         # Status text: "microphone connected", "listening", etc.
    recording_started = Signal()
    recording_finished = Signal()
    transcription_complete = Signal(str) # Transcribed command string
    error_occurred = Signal(str)

    def __init__(self, assistant_manager: Any, event_bridge: Any, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.assistant = assistant_manager
        self.event_bridge = event_bridge
        self.mic_enabled: bool = True
        self._is_recording: bool = False
        self._record_thread: Optional[threading.Thread] = None
        self._stop_record_event = threading.Event()
        self._captured_chunks: List[bytes] = []
        self._device_info: Optional[Any] = None

        self._check_initial_device()

    def _check_initial_device(self) -> None:
        """Queries the canonical audio input device on startup."""
        try:
            dev = AudioDeviceManager.get_input_device(caller="PushToTalk.init", purpose="device_query")
            self._device_info = dev
            self.status_changed.emit("microphone connected")
            logger.info(f"[PushToTalk] Initialized using device: {dev.name} ({dev.samplerate}Hz, {dev.channels}ch)")
        except Exception as exc:
            logger.warning(f"[PushToTalk] Initial audio device resolution warning: {exc}")
            self.status_changed.emit("microphone error")

    def toggle_mic(self) -> bool:
        """Toggles microphone enabled state (MIC ON/OFF). Returns new mic_enabled state."""
        self.mic_enabled = not self.mic_enabled
        if self.mic_enabled:
            # Resume wake-word detection if available
            if self.assistant and hasattr(self.assistant, "wake_word") and hasattr(self.assistant.wake_word, "engine"):
                try:
                    self.assistant.wake_word.engine.resume()
                except Exception:
                    pass
            self.status_changed.emit("microphone connected")
            self.event_bridge.log_activity("VOICE", "Microphone enabled.")
        else:
            # Pause wake-word detection to release hardware
            if self.assistant and hasattr(self.assistant, "wake_word") and hasattr(self.assistant.wake_word, "engine"):
                try:
                    self.assistant.wake_word.engine.pause()
                except Exception:
                    pass
            self.status_changed.emit("microphone disabled")
            self.event_bridge.log_activity("VOICE", "Microphone disabled.")
        return self.mic_enabled

    def start_push_to_talk(self) -> None:
        """Begins manual Push-To-Talk speech capture (mouse down / Ctrl+Space down)."""
        if not self.mic_enabled:
            self.status_changed.emit("microphone disabled")
            logger.info("[PushToTalk] Microphone is disabled; ignoring push-to-talk.")
            return

        if self._is_recording:
            return

        self._is_recording = True
        self._stop_record_event.clear()
        self._captured_chunks = []

        # Pause wake word engine if running to yield physical microphone lock
        if self.assistant and hasattr(self.assistant, "wake_word") and hasattr(self.assistant.wake_word, "engine"):
            try:
                self.assistant.wake_word.engine.pause()
            except Exception as e:
                logger.debug(f"[PushToTalk] Pause wake word error: {e}")

        # Update UI state to LISTENING
        emit_event("LISTENING", {"status": "recording", "source": "PUSH_TO_TALK"})
        self.status_changed.emit("listening")
        self.recording_started.emit()
        self.event_bridge.log_activity("VOICE", "Push-to-talk active: listening...")

        # Spawn non-blocking background capture thread
        self._record_thread = threading.Thread(
            target=self._capture_audio_worker,
            daemon=True,
            name="PushToTalkCaptureThread"
        )
        self._record_thread.start()

    def stop_push_to_talk(self) -> None:
        """Stops Push-To-Talk capture and triggers background STT (mouse up / Ctrl+Space up)."""
        if not self._is_recording:
            return

        self._is_recording = False
        self._stop_record_event.set()
        self.status_changed.emit("STT processing")
        self.recording_finished.emit()
        emit_event("THINKING", {"status": "transcribing"})

        # Spawn background processing worker to transcribe and submit without blocking Qt GUI
        threading.Thread(
            target=self._process_recorded_audio_worker,
            daemon=True,
            name="PushToTalkSTTWorker"
        ).start()

    def _capture_audio_worker(self) -> None:
        """Background audio capture loop acquiring microphone stream via single canonical AudioDeviceManager."""
        try:
            with acquire_microphone("PushToTalkListener", timeout=5.0):
                pa = AudioDeviceManager.get_pyaudio()
                if pa is None:
                    logger.error("[PushToTalk] PyAudio unavailable.")
                    self.error_occurred.emit("PyAudio unavailable")
                    return

                dev_meta = AudioDeviceManager.get_input_device(caller="PushToTalk", purpose="push_to_talk")
                device_idx = dev_meta.device_index
                native_rate = dev_meta.samplerate
                native_channels = dev_meta.channels

                CHUNK = max(int(native_rate * 0.032), 512)
                import pyaudio
                stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=native_channels,
                    rate=native_rate,
                    input=True,
                    input_device_index=device_idx,
                    frames_per_buffer=CHUNK
                )

                try:
                    while not self._stop_record_event.is_set():
                        raw_data = stream.read(CHUNK, exception_on_overflow=False)
                        self._captured_chunks.append(raw_data)

                        # Calculate RMS amplitude for real-time visualizer waveform
                        samples = np.frombuffer(raw_data, dtype=np.int16).astype(np.float32) / 32768.0
                        if native_channels >= 2 and len(samples) % native_channels == 0:
                            samples = samples.reshape(-1, native_channels).mean(axis=1)

                        rms = float(np.sqrt(np.mean(samples ** 2)))
                        # Scale rms up slightly for better visual feedback (clamp 0.0-1.0)
                        scaled_amp = min(1.0, rms * 4.5)
                        self.event_bridge.audio_rms_updated.emit(scaled_amp)

                finally:
                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception:
                        pass

        except Exception as exc:
            logger.error(f"[PushToTalk] Audio capture error: {exc}", exc_info=True)
            self.error_occurred.emit(f"Microphone error: {exc}")

    def _process_recorded_audio_worker(self) -> None:
        """Transcribes captured audio frames with FasterWhisperSTT and submits to UnifiedInputPipeline."""
        try:
            if not self._captured_chunks:
                logger.info("[PushToTalk] No audio chunks recorded.")
                emit_event("IDLE")
                self.status_changed.emit("microphone connected")
                return

            raw_bytes = b"".join(self._captured_chunks)
            dev_meta = self._device_info or AudioDeviceManager.get_input_device(caller="PushToTalk.process", purpose="process")
            native_rate = dev_meta.samplerate
            native_channels = dev_meta.channels
            TARGET_RATE = 16000

            # Convert to numpy array
            arr = np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32) / 32768.0

            # Convert multi-channel to mono
            if native_channels >= 2 and len(arr) % native_channels == 0:
                arr = arr.reshape(-1, native_channels).mean(axis=1)

            # Resample to 16kHz
            if native_rate != TARGET_RATE and len(arr) > 0:
                target_len = int(len(arr) * TARGET_RATE / native_rate)
                if target_len > 0:
                    arr = scipy.signal.resample(arr, target_len).astype(np.float32)

            # Minimum audio length check (e.g. at least 0.3s of audio)
            if len(arr) < int(TARGET_RATE * 0.3):
                logger.info("[PushToTalk] Audio clip too short to transcribe.")
                emit_event("IDLE")
                self.status_changed.emit("microphone connected")
                return

            logger.info(f"[PushToTalk] Transcribing {len(arr) / TARGET_RATE:.2f}s of audio...")
            stt_engine = get_stt_engine()
            stt_res = stt_engine.transcribe(arr)
            text = (stt_res.text if hasattr(stt_res, "text") else str(stt_res)).strip()

            if text:
                logger.info(f"[PushToTalk] Recognized text: \"{text}\"")
                self.transcription_complete.emit(text)
                self.event_bridge.log_activity("VOICE", f"Push-to-talk recognized: \"{text}\"")

                # Submit to canonical UnifiedInputPipeline
                pipeline = get_unified_pipeline()
                req_id = pipeline.submit(source="VOICE", text=text)
                logger.info(f"[PushToTalk] Submitted to UnifiedInputPipeline -> request_id={req_id}")
            else:
                logger.info("[PushToTalk] Silence or unrecognized utterance.")
                self.event_bridge.log_activity("VOICE", "Push-to-talk: silence / no speech recognized.")
                emit_event("IDLE")

        except Exception as exc:
            logger.error(f"[PushToTalk] Transcription worker error: {exc}", exc_info=True)
            self.error_occurred.emit(f"STT error: {exc}")
            emit_event("IDLE")

        finally:
            self.status_changed.emit("microphone connected")
            # Resume wake word engine monitoring if mic is enabled
            if self.mic_enabled and self.assistant and hasattr(self.assistant, "wake_word") and hasattr(self.assistant.wake_word, "engine"):
                try:
                    self.assistant.wake_word.engine.resume()
                except Exception:
                    pass
