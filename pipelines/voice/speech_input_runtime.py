"""
Speech Input Runtime for Sam.

Coordinates Microphone capture, VAD, Faster-Whisper STT, and Wake Word detection.
Features strict automatic suppression during active TTS playback to prevent mic bleed
and false self-triggering.
"""

import time
import threading
from typing import Optional, List, Dict, Any
import numpy as np
from logs.logger import logger
from services.voice.runtime_state import SpeechInputState, TTSState
from services.audio.audio_input import AudioInput
from pipelines.voice.tts_runtime import get_tts_runtime


class SpeechInputRuntime:
    """
    Coordinates speech input, push-to-talk, Whisper transcription, and TTS suppression.
    """

    def __init__(self):
        self._audio_input = AudioInput()
        self._state = SpeechInputState.IDLE
        self._state_lock = threading.Lock()
        self._event_bus = None
        self._ptt_frames: List[np.ndarray] = []
        self._ptt_active = False
        self._barge_in_enabled = False  # Keep disabled initially as per Phase 10 safety rule
        self._subscribed = False

    def _get_bus(self):
        if self._event_bus is None:
            try:
                from core.event_bus import get_event_bus
                self._event_bus = get_event_bus()
                if not self._subscribed:
                    self._event_bus.subscribe("TTS_STARTED", self._on_tts_started)
                    self._event_bus.subscribe("TTS_PLAYING", self._on_tts_started)
                    self._event_bus.subscribe("TTS_COMPLETED", self._on_tts_ended)
                    self._event_bus.subscribe("TTS_INTERRUPTED", self._on_tts_ended)
                    self._event_bus.subscribe("TTS_FAILED", self._on_tts_ended)
                    self._subscribed = True
            except Exception:
                pass
        return self._event_bus

    def _set_state(self, new_state: SpeechInputState) -> None:
        with self._state_lock:
            if self._state == new_state:
                return
            prev_state = self._state
            self._state = new_state
        logger.info(f"[SPEECH_INPUT] State transition: {prev_state.value} -> {new_state.value}")
        bus = self._get_bus()
        if bus:
            bus.publish("STATE_CHANGED", {
                "state": new_state.value,
                "previous_state": prev_state.value,
            })

    def get_state(self) -> SpeechInputState:
        with self._state_lock:
            return self._state

    def _on_tts_started(self, event_type: str, data: Any) -> None:
        """Enforces suppression during active speech output."""
        with self._state_lock:
            if self._state != SpeechInputState.SUPPRESSED:
                logger.info("[VOICE][SUPPRESSION_START] Reason: TTS playback started.")
                self._state = SpeechInputState.SUPPRESSED

    def _on_tts_ended(self, event_type: str, data: Any) -> None:
        """Lifts suppression when speech output finishes."""
        with self._state_lock:
            if self._state == SpeechInputState.SUPPRESSED:
                logger.info("[VOICE][SUPPRESSION_END] Reason: TTS playback ended.")
                self._state = SpeechInputState.IDLE

    def start_push_to_talk(self) -> None:
        """Initiates push-to-talk microphone recording."""
        with self._state_lock:
            if self._ptt_active:
                return
            self._ptt_active = True
            self._ptt_frames = []
            self._set_state(SpeechInputState.CAPTURING)

        def _on_frame(samples: np.ndarray, rms: float) -> None:
            if self._ptt_active:
                self._ptt_frames.append(samples.copy())
                bus = self._get_bus()
                if bus:
                    bus.publish("MIC_LEVEL", {"rms": rms})

        self._audio_input.start(frame_callback=_on_frame)
        logger.info("[SPEECH_INPUT] Push-to-talk capture STARTED.")

    def stop_push_to_talk(self) -> None:
        """Stops push-to-talk, transcribes audio asynchronously, and submits to pipeline."""
        with self._state_lock:
            if not self._ptt_active:
                return
            self._ptt_active = False
            self._set_state(SpeechInputState.TRANSCRIBING)

        self._audio_input.stop()
        logger.info(f"[SPEECH_INPUT] Push-to-talk capture STOPPED. Recorded {len(self._ptt_frames)} frames.")

        # Run transcription on background worker thread (NEVER on UI thread)
        threading.Thread(
            target=self._transcribe_and_submit,
            args=(list(self._ptt_frames),),
            name="STTWorkerThread",
            daemon=True,
        ).start()

    def _transcribe_and_submit(self, frames: List[np.ndarray]) -> None:
        """Transcribes recorded audio and sends recognized text to UnifiedInputPipeline."""
        try:
            if not frames:
                logger.warning("[SPEECH_INPUT] Empty recording discarded.")
                self._set_state(SpeechInputState.IDLE)
                return

            audio_data = np.concatenate(frames)
            logger.info(f"[SPEECH_INPUT] Transcribing {len(audio_data)} samples ({len(audio_data)/16000.0:.2f}s)...")

            from providers.stt.stt_provider import get_active_stt_engine
            stt = get_active_stt_engine()
            res = stt.transcribe(audio_data)
            text = res.text.strip() if hasattr(res, "text") else str(res).strip()

            logger.info(f"[SPEECH_INPUT] Transcription complete: \"{text}\"")

            if text:
                from core.unified_input_pipeline import get_unified_pipeline
                pipeline = get_unified_pipeline()
                req_id = pipeline.submit(source="VOICE", text=text)
                bus = self._get_bus()
                if bus:
                    bus.publish("COMMAND_SUBMITTED", {
                        "request_id": req_id,
                        "text": text,
                        "source": "VOICE",
                    })
        except Exception as e:
            logger.error(f"[SPEECH_INPUT] Transcription error: {e}", exc_info=True)
        finally:
            self._set_state(SpeechInputState.IDLE)

    def trigger_barge_in(self) -> None:
        """Explicit controlled barge-in: requests TTSRuntime to stop."""
        if not self._barge_in_enabled:
            return
        logger.info("[SPEECH_INPUT] Controlled barge-in triggered.")
        get_tts_runtime().stop()

    def set_barge_in_enabled(self, enabled: bool) -> None:
        self._barge_in_enabled = enabled
        logger.info(f"[SPEECH_INPUT] Barge-in enabled: {enabled}")

    def shutdown(self) -> None:
        """Shuts down speech input subsystem."""
        logger.info("[SPEECH_INPUT] Shutting down SpeechInputRuntime...")
        self._audio_input.shutdown()
        self._set_state(SpeechInputState.IDLE)


_global_speech_input_runtime: Optional[SpeechInputRuntime] = None
_speech_lock = threading.Lock()


def get_speech_input_runtime() -> SpeechInputRuntime:
    """Returns singleton SpeechInputRuntime instance."""
    global _global_speech_input_runtime
    if _global_speech_input_runtime is None:
        with _speech_lock:
            if _global_speech_input_runtime is None:
                _global_speech_input_runtime = SpeechInputRuntime()
    return _global_speech_input_runtime
