"""
Local Voice Pipeline for Sam (Production Phase 8F Default Architecture).

Components:
- Wake: Local wake detector ('hey sam')
- STT: Faster-Whisper / StreamingSTTEngine
- TTS: Kokoro-82M ONNX TTS
- Session: VoiceSessionManager
- Execution: UnifiedInputPipeline -> Sam V2
"""

from __future__ import annotations

import time
import threading
from typing import Optional, Dict, Any
import numpy as np

from logs.logger import logger
from interaction.voice.base_pipeline import VoicePipeline


class LocalVoicePipeline(VoicePipeline):
    """
    Local Voice Pipeline (Production Phase 8F default).
    
    Coordinates the complete local offline voice conversation stack.
    """

    def __init__(
        self,
        voice_session_manager: Optional[Any] = None,
        wake_word_service: Optional[Any] = None,
        speech_service: Optional[Any] = None,
        tts_service: Optional[Any] = None,
    ):
        self._running = False
        self._lock = threading.RLock()
        self._vsm = voice_session_manager
        self._wake_word = wake_word_service
        self._speech = speech_service
        self._tts = tts_service
        self._input_pipeline = None

    @property
    def pipeline_type(self) -> str:
        return "LOCAL"

    @property
    def provider_name(self) -> str:
        return "LOCAL"

    def _get_input_pipeline(self):
        if self._input_pipeline is None:
            from interaction.input_pipeline import get_unified_pipeline
            self._input_pipeline = get_unified_pipeline()
        return self._input_pipeline

    def speak(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        """Speaks response text via Kokoro TTS."""
        if not text or not text.strip():
            if completed_event:
                completed_event.set()
            return
        if self._tts is None:
            try:
                from services.tts_service import get_tts_service
                self._tts = get_tts_service()
            except Exception as exc:
                logger.warning(f"[LocalVoicePipeline] Could not get TTSService for speak: {exc}")
        if self._tts is not None:
            self._tts.speak(text, completed_event=completed_event)
        elif completed_event:
            completed_event.set()

    def handle_user_transcript(self, text: str, metadata: Optional[Dict[str, Any]] = None) -> str:
        """Submits finalized local speech transcript to UnifiedInputPipeline."""
        clean_text = (text or "").strip()
        if not clean_text:
            return ""
        uip = self._get_input_pipeline()
        try:
            from config.settings import get_stt_provider
            stt_name = get_stt_provider()
        except Exception:
            stt_name = "OPENVINO"

        meta = {
            "voice_pipeline": "LOCAL",
            "provider": "LOCAL",
            "stt": stt_name,
            "tts": "KOKORO",
        }
        if metadata:
            meta.update(metadata)
        return uip.submit(source="VOICE", text=clean_text, metadata=meta)


    def start(self) -> None:
        with self._lock:
            if self._running:
                logger.warning("[LocalVoicePipeline] Already running.")
                return

            try:
                from config.settings import get_stt_provider
                stt_name = get_stt_provider()
            except Exception:
                stt_name = "OPENVINO"

            logger.info(
                f"[VOICE] PIPELINE=LOCAL\n"
                f"[VOICE] WAKE=LOCAL\n"
                f"[VOICE] STT={stt_name}\n"
                f"[VOICE] TTS=KOKORO"
            )

            # Lazy-init local components if not injected
            if self._vsm is None:
                try:
                    from interaction.voice.turn_manager import get_voice_session_manager
                    self._vsm = get_voice_session_manager()
                except Exception as exc:
                    logger.warning(f"[LocalVoicePipeline] VoiceSessionManager init warning: {exc}")

            if self._tts is None:
                try:
                    from services.tts_service import get_tts_service
                    self._tts = get_tts_service()
                    _ = self._tts.runtime  # Prime TTS runtime
                except Exception as exc:
                    logger.warning(f"[LocalVoicePipeline] TTSService init warning: {exc}")

            if self._vsm is not None and hasattr(self._vsm, "start_session"):
                try:
                    self._vsm.start_session()
                except Exception as exc:
                    logger.warning(f"[LocalVoicePipeline] VSM start_session warning: {exc}")

            self._running = True
            logger.info("[LocalVoicePipeline] Started successfully.")

    def stop(self) -> None:
        with self._lock:
            if not self._running:
                return
            logger.info("[LocalVoicePipeline] Stopping local voice pipeline...")
            if self._vsm is not None and hasattr(self._vsm, "stop_session"):
                try:
                    self._vsm.stop_session(reason="pipeline_stopped")
                except Exception as exc:
                    logger.warning(f"[LocalVoicePipeline] VSM stop error: {exc}")

            self._running = False
            logger.info("[LocalVoicePipeline] Stopped.")

    def interrupt(self) -> None:
        """Interrupts local TTS output immediately without re-entering speak.interrupt_speech."""
        try:
            from services.tts_service import get_tts_service
            get_tts_service().interrupt(source="local_voice_pipeline")
        except Exception as exc:
            logger.debug(f"[LocalVoicePipeline] interrupt error: {exc}")

    def send_audio(self, audio_chunk: bytes | np.ndarray) -> None:
        """Forwards audio frame to local VoiceSessionManager."""
        if not self._running:
            return
        if self._vsm is not None and hasattr(self._vsm, "process_audio_chunk"):
            if isinstance(audio_chunk, bytes):
                chunk_np = np.frombuffer(audio_chunk, dtype=np.int16).astype(np.float32) / 32768.0
            else:
                chunk_np = audio_chunk
            self._vsm.process_audio_chunk(chunk_np)

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def health_check(self) -> Dict[str, Any]:
        try:
            from config.settings import get_stt_provider
            stt_name = get_stt_provider()
        except Exception:
            stt_name = "OPENVINO"
        return {
            "pipeline": "LOCAL",
            "wake": "LOCAL",
            "stt": stt_name,
            "tts": "KOKORO",
            "running": self.is_running(),
            "vsm_active": self._vsm.is_session_active() if self._vsm and hasattr(self._vsm, "is_session_active") else False,
        }
