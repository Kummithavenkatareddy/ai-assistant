"""
Speech-to-Text (STT) Engine abstraction and Faster-Whisper implementation for Sam.

Provides fast, non-blocking audio transcription, confidence scoring,
and cancellation tokens.
"""

import time
import os
import threading
from abc import ABC, abstractmethod
from typing import Optional, Dict, Any, List, Tuple
from dataclasses import dataclass, field

import numpy as np
from logs.logger import logger
from config.settings import load_settings, WHISPER_MODEL_SIZE


@dataclass
class TranscriptionResult:
    """Structured transcription result."""
    text: str = ""
    confidence: str = "HIGH"  # HIGH | MEDIUM | LOW
    avg_logprob: float = 0.0
    no_speech_prob: float = 0.0
    duration_sec: float = 0.0
    latency_sec: float = 0.0
    language: str = "en"
    segments: List[Dict[str, Any]] = field(default_factory=list)


class SpeechToTextEngine(ABC):
    """Abstract base class for Speech-to-Text engines."""

    @abstractmethod
    def start(self) -> bool:
        """Initializes and pre-warms the STT engine."""
        pass

    @abstractmethod
    def stop(self) -> None:
        """Stops the engine and releases model memory."""
        pass

    @abstractmethod
    def transcribe(
        self,
        audio_data: np.ndarray,
        cancellation_token: Optional[threading.Event] = None,
        beam_size: int = 1,
        language: Optional[str] = None,
        initial_prompt: Optional[str] = None,
        condition_on_previous_text: bool = False,
        temperature: float = 0.0,
    ) -> TranscriptionResult:
        """Transcribes audio samples (16kHz mono float32) into text."""
        pass

    @abstractmethod
    def health_check(self) -> Dict[str, Any]:
        """Returns status and readiness of STT engine."""
        pass


class FasterWhisperSTT(SpeechToTextEngine):
    """
    Primary Faster-Whisper STT implementation.
    Optimized for low latency and high accuracy on desktop command phrases.
    """

    def __init__(
        self,
        model_size: Optional[str] = None,
        device: str = "cpu",
        compute_type: str = "int8",
        language: str = "en"
    ):
        settings = load_settings()
        stt_cfg = settings.get("stt", {})

        self.model_size = model_size or stt_cfg.get("model", WHISPER_MODEL_SIZE or "tiny.en")
        self.device = device or stt_cfg.get("device", "cpu")
        self.compute_type = compute_type or stt_cfg.get("compute_type", "int8")
        self.language = language or stt_cfg.get("language", "en")
        self.beam_size = stt_cfg.get("beam_size", 2)
        self.initial_prompt = stt_cfg.get("initial_prompt", "Sam, open Spotify, play songs, Chrome, YouTube, search, Windows, start, pause, stop.")

        self._model = None
        self._model_lock = threading.Lock()
        self._is_loaded = False
        self.last_metrics: Dict[str, Any] = {}

    def _load_model(self) -> bool:
        if self._is_loaded and self._model is not None:
            return True

        with self._model_lock:
            if self._model is None:
                logger.info("[STT] INITIALIZING")
                logger.info(f"[FasterWhisperSTT] Loading model='{self.model_size}', device='{self.device}', compute_type='{self.compute_type}'...")
                t0 = time.time()
                try:
                    from faster_whisper import WhisperModel
                    self._model = WhisperModel(
                        self.model_size,
                        device=self.device,
                        compute_type=self.compute_type
                    )
                    self._is_loaded = True
                    load_dur = time.time() - t0
                    logger.info(f"[FasterWhisperSTT] Model loaded successfully in {load_dur:.2f}s.")
                    logger.info("[STT] READY")
                    return True
                except Exception as exc:
                    logger.error(f"[FasterWhisperSTT] Failed to load Whisper model: {exc}")
                    self._model = None
                    self._is_loaded = False
                    return False
        return self._is_loaded

    def start(self) -> bool:
        return self._load_model()

    def stop(self) -> None:
        with self._model_lock:
            self._model = None
            self._is_loaded = False
            logger.info("[FasterWhisperSTT] Stopped and unloaded.")

    def transcribe(
        self,
        audio_data: np.ndarray,
        cancellation_token: Optional[threading.Event] = None,
        beam_size: Optional[int] = None,
        language: Optional[str] = None,
        initial_prompt: Optional[str] = None,
        condition_on_previous_text: bool = False,
        temperature: float = 0.0,
    ) -> TranscriptionResult:
        """
        Transcribes 16kHz float32 audio numpy array.
        """
        if audio_data is None or len(audio_data) == 0:
            return TranscriptionResult(text="", confidence="LOW")

        if cancellation_token and cancellation_token.is_set():
            logger.info("[FasterWhisperSTT] Transcription cancelled prior to inference.")
            return TranscriptionResult(text="", confidence="LOW")

        if not self._load_model():
            logger.error("[FasterWhisperSTT] Model not available for transcription.")
            return TranscriptionResult(text="", confidence="LOW")

        use_beam = beam_size if beam_size is not None else self.beam_size
        use_lang = language or self.language
        audio_dur = len(audio_data) / 16000.0

        t0 = time.time()
        try:
            transcribe_kwargs = {
                "beam_size": use_beam,
                "language": use_lang,
                "vad_filter": True,
                "condition_on_previous_text": condition_on_previous_text,
                "temperature": temperature,
            }
            prompt_to_use = initial_prompt if initial_prompt is not None else self.initial_prompt
            if prompt_to_use:
                transcribe_kwargs["initial_prompt"] = prompt_to_use

            segments, info = self._model.transcribe(
                audio_data,
                **transcribe_kwargs
            )
            segment_list = []
            for seg in segments:
                if cancellation_token and cancellation_token.is_set():
                    logger.info("[FasterWhisperSTT] Transcription cancelled during stream.")
                    return TranscriptionResult(text="", confidence="LOW")
                segment_list.append(seg)

            latency = time.time() - t0
            raw_text = "".join(s.text for s in segment_list).strip()

            avg_logprob = sum(s.avg_logprob for s in segment_list) / len(segment_list) if segment_list else 0.0
            no_speech_prob = sum(s.no_speech_prob for s in segment_list) / len(segment_list) if segment_list else 0.0

            if avg_logprob >= -0.4 and no_speech_prob < 0.5:
                confidence = "HIGH"
            elif avg_logprob >= -0.8 and no_speech_prob < 0.7:
                confidence = "MEDIUM"
            else:
                confidence = "LOW"

            res = TranscriptionResult(
                text=raw_text,
                confidence=confidence,
                avg_logprob=avg_logprob,
                no_speech_prob=no_speech_prob,
                duration_sec=audio_dur,
                latency_sec=latency,
                language=info.language if hasattr(info, "language") else self.language,
                segments=[{"text": s.text, "start": s.start, "end": s.end} for s in segment_list]
            )

            self.last_metrics = {
                "whisper_sec": latency,
                "confidence": confidence,
                "transcript": raw_text,
                "audio_len_sec": audio_dur,
                "rtf": latency / max(audio_dur, 0.001)
            }

            logger.info(
                f"[STT] transcript='{raw_text}' confidence={confidence} "
                f"latency={latency:.2f}s audio={audio_dur:.2f}s rtf={self.last_metrics['rtf']:.2f}"
            )

            return res
        except Exception as exc:
            logger.error(f"[FasterWhisperSTT] Transcription error: {exc}", exc_info=True)
            return TranscriptionResult(text="", confidence="LOW")

    def health_check(self) -> Dict[str, Any]:
        return {
            "provider": "faster_whisper",
            "model": self.model_size,
            "device": self.device,
            "compute_type": self.compute_type,
            "loaded": self._is_loaded,
            "status": "READY" if self._is_loaded else "IDLE"
        }


_stt_engine_instance: Optional[SpeechToTextEngine] = None
_stt_lock = threading.Lock()


def get_stt_engine() -> SpeechToTextEngine:
    global _stt_engine_instance
    if _stt_engine_instance is None:
        with _stt_lock:
            if _stt_engine_instance is None:
                _stt_engine_instance = FasterWhisperSTT()
    return _stt_engine_instance
