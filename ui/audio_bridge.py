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
from providers.stt.stt_provider import get_active_stt_engine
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

    def _on_ptt_frame(self, frame: np.ndarray, rms: float) -> None:
        """Frame subscriber callback from AudioInputRuntime."""
        if self._is_recording:
            self._captured_chunks.append(frame.copy())
            scaled_amp = min(1.0, float(rms) * 4.5)
            self.event_bridge.audio_rms_updated.emit(scaled_amp)

    def start_push_to_talk(self) -> None:
        """Starts Push-To-Talk capture by subscribing to AudioInputRuntime (mouse down / Ctrl+Space down)."""
        if self._is_recording:
            return

        self._is_recording = True
        self._stop_record_event.clear()
        self._captured_chunks = []

        # Pause wake-word background detector to prevent conflicts
        if self.mic_enabled and self.assistant and hasattr(self.assistant, "wake_word") and hasattr(self.assistant.wake_word, "engine"):
            try:
                self.assistant.wake_word.engine.pause()
            except Exception as e:
                logger.debug(f"[PushToTalk] Pause wake word error: {e}")

        # Update UI state to LISTENING
        emit_event("LISTENING", {"status": "recording", "source": "PUSH_TO_TALK"})
        self.status_changed.emit("listening")
        self.recording_started.emit()
        self.event_bridge.log_activity("VOICE", "Push-to-talk active: listening...")

        from services.audio.audio_input_runtime import get_audio_input_runtime
        air = get_audio_input_runtime()
        if not air.is_streaming():
            air.start()
        air.add_consumer("PushToTalk", self._on_ptt_frame)

    def stop_push_to_talk(self) -> None:
        """Stops Push-To-Talk capture and triggers background STT (mouse up / Ctrl+Space up)."""
        if not self._is_recording:
            return

        self._is_recording = False
        self._stop_record_event.set()

        from services.audio.audio_input_runtime import get_audio_input_runtime
        try:
            get_audio_input_runtime().remove_consumer("PushToTalk")
        except Exception:
            pass

        self.status_changed.emit("STT processing")
        self.recording_finished.emit()
        emit_event("THINKING", {"status": "transcribing"})

        # Spawn background processing worker to transcribe and submit without blocking Qt GUI
        threading.Thread(
            target=self._process_recorded_audio_worker,
            daemon=True,
            name="PushToTalkSTTWorker"
        ).start()

    def _process_recorded_audio_worker(self) -> None:
        """Transcribes captured audio frames with FasterWhisperSTT and submits to UnifiedInputPipeline."""
        try:
            if not self._captured_chunks:
                logger.info("[PushToTalk] No audio chunks recorded.")
                emit_event("IDLE")
                self.status_changed.emit("microphone connected")
                return

            # Combine 16kHz mono float32 frames
            arr = np.concatenate(self._captured_chunks)
            TARGET_RATE = 16000

            # Minimum audio length check (e.g. at least 0.3s of audio)
            if len(arr) < int(TARGET_RATE * 0.3):
                logger.info("[PushToTalk] Audio clip too short to transcribe.")
                emit_event("IDLE")
                self.status_changed.emit("microphone connected")
                return

            logger.info(f"[PushToTalk] Transcribing {len(arr) / TARGET_RATE:.2f}s of audio...")
            stt_engine = get_active_stt_engine()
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
