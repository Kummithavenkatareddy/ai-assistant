"""
Speech-to-Text (STT) Engine abstraction and Faster-Whisper implementation for Sam (Phase B Hardening).

Upgraded to Whisper Large-v3 with:
- Dedicated decoding parameters (beam_size=3, vad_filter=True, condition_on_previous_text=False)
- Strict hallucination and phantom speech filtering
- Explicit transcription status classification: VALID_TRANSCRIPT, NO_SPEECH, LOW_CONFIDENCE, HALLUCINATION_FILTERED
- Rejection of weak/empty/noisy audio before downstream Orchestrator dispatch
- Structured diagnostics for observability
"""

import time
import os
import re
import threading
from enum import Enum
from abc import ABC, abstractmethod
from typing import Optional, Dict, Any, List, Tuple
from dataclasses import dataclass, field

import numpy as np
from logs.logger import logger
from config.settings import load_settings, WHISPER_MODEL_SIZE


class TranscriptionStatus(str, Enum):
    """Authoritative classification of STT outcome."""
    VALID_TRANSCRIPT = "VALID_TRANSCRIPT"
    NO_SPEECH = "NO_SPEECH"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    HALLUCINATION_FILTERED = "HALLUCINATION_FILTERED"


# Known subtitle and training artifact phrases commonly hallucinated on silence or low-energy audio
_HALLUCINATION_PATTERNS = [
    re.compile(r"^(?:thank you(?:\s+very\s+much)?|thank you for watching|thanks for watching|please subscribe|subscribe|like and subscribe|watching)[\.\!\?]*$", re.IGNORECASE),
    re.compile(r"^(?:you)[\.\!\?]*$", re.IGNORECASE),
    re.compile(r"^\[(?:music|applause|laughter|silence|noise|sound|cheering|coughing|screaming|groaning)\]$", re.IGNORECASE),
    re.compile(r"^(?:yeah\s+okay\s+so|okay\s+so|so\s+yeah|um|uh|ah|oh|er|hmm)[\.\!\?]*$", re.IGNORECASE),
    re.compile(r"^(?:subtitles\s+by|translated\s+by|captioning\s+by|amara\.org|opensubtitles)[\.\!\?]*$", re.IGNORECASE),
]

_SHORT_GREETING_PHANTOM_WORDS = frozenset({"hello", "hi", "hey", "bye", "goodbye", "see you"})


@dataclass
class TranscriptionResult:
    """Structured transcription result with quality and rejection metadata."""
    text: str = ""
    confidence: str = "HIGH"  # HIGH | MEDIUM | LOW
    status: TranscriptionStatus = TranscriptionStatus.VALID_TRANSCRIPT
    rejection_reason: Optional[str] = None
    speech_prob: float = 1.0
    avg_logprob: float = 0.0
    no_speech_prob: float = 0.0
    compression_ratio: float = 0.0
    duration_sec: float = 0.0
    latency_sec: float = 0.0
    language: str = "en"
    segments: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return self.status == TranscriptionStatus.VALID_TRANSCRIPT and bool(self.text.strip())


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
        beam_size: int = 3,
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
    Faster-Whisper STT implementation upgraded to Whisper Large-v3.
    Optimized for high transcription accuracy on local CPU with int8 quantization.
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

        self.model_size = model_size or stt_cfg.get("model", WHISPER_MODEL_SIZE or "large-v3")
        self.device = device or stt_cfg.get("device", "cpu")
        self.compute_type = compute_type or stt_cfg.get("compute_type", "int8")
        self.language = language or stt_cfg.get("language", "en")
        self.beam_size = int(stt_cfg.get("beam_size", 3))
        self.no_speech_threshold = float(stt_cfg.get("no_speech_threshold", 0.6))
        self.log_prob_threshold = float(stt_cfg.get("log_prob_threshold", -1.0))
        self.compression_ratio_threshold = float(stt_cfg.get("compression_ratio_threshold", 2.4))
        self.initial_prompt = stt_cfg.get(
            "initial_prompt",
            "Sam, open Spotify, play songs, Chrome, YouTube, search, Windows, start, pause, stop, WhatsApp, message."
        )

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
                logger.info(
                    f"[FasterWhisperSTT] Loading model='{self.model_size}', device='{self.device}', "
                    f"compute_type='{self.compute_type}'..."
                )
                t0 = time.time()
                try:
                    from faster_whisper import WhisperModel
                    from config.settings import load_settings
                    stt_cfg = load_settings().get("stt", {})
                    cpu_threads = int(stt_cfg.get("cpu_threads", 0)) if isinstance(stt_cfg, dict) else 0
                    num_workers = int(stt_cfg.get("num_workers", 1)) if isinstance(stt_cfg, dict) else 1
                    self._model = WhisperModel(
                        self.model_size,
                        device=self.device,
                        compute_type=self.compute_type,
                        cpu_threads=cpu_threads if cpu_threads > 0 else 4,
                        num_workers=num_workers,
                    )
                    self._is_loaded = True
                    load_dur = time.time() - t0
                    logger.info(f"[FasterWhisperSTT] Model '{self.model_size}' loaded successfully in {load_dur:.2f}s (threads={cpu_threads or 4}).")
                    logger.info("[STT] READY")
                    return True
                except Exception as exc:
                    logger.error(f"[FasterWhisperSTT] Failed to load Whisper model '{self.model_size}': {exc}", exc_info=True)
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

    def _check_hallucination(self, text: str, avg_logprob: float, no_speech_prob: float, audio_dur: float, compression_ratio: float) -> Optional[str]:
        """
        Inspects decoded text for common hallucination patterns, subtitle artifacts, and repetition loops.
        Returns a rejection reason if hallucinated, or None if valid.
        """
        clean = text.strip()
        if not clean:
            return "EMPTY_TEXT"

        # Check compression ratio (repetitive loops like 'play play play play')
        if compression_ratio > self.compression_ratio_threshold:
            return f"HIGH_COMPRESSION_RATIO_{compression_ratio:.2f}"

        # Check for immediate word repetition loops (e.g. 'the the the the')
        words = clean.split()
        if len(words) >= 4:
            unique_ratio = len(set(w.lower() for w in words)) / len(words)
            if unique_ratio < 0.35:
                return "WORD_REPETITION_LOOP"

        clean_lower = clean.lower().rstrip(".!?")

        # Check known hallucination patterns on low-energy, short audio, or borderline speech probability
        for pat in _HALLUCINATION_PATTERNS:
            if pat.match(clean):
                # Known subtitle/video artifacts are almost always hallucinations unless speech evidence is overwhelmingly strong
                if clean_lower in ("thank you for watching", "thanks for watching", "please subscribe", "subscribe", "like and subscribe", "watching", "subtitles by", "translated by", "captioning by"):
                    if no_speech_prob > 0.15 or avg_logprob < -0.35 or audio_dur < 3.0:
                        return f"PHANTOM_ARTIFACT_MATCH_{clean}"
                elif audio_dur < 1.2 or avg_logprob < -0.4 or no_speech_prob > 0.3:
                    return f"PHANTOM_ARTIFACT_MATCH_{clean}"

        # Additional gate: Short borderline phrases with high no_speech / low confidence
        if len(words) <= 3 and (no_speech_prob > 0.40 or avg_logprob < -0.70):
            # If not a recognized direct command verb, reject borderline short utterance
            first_word = words[0].lower().rstrip(".!?")
            command_verbs = {"open", "launch", "start", "stop", "play", "pause", "resume", "send", "message", "tell", "search", "close", "mute", "unmute", "volume", "yes", "no", "cancel", "retry", "hey", "sam"}
            if first_word not in command_verbs:
                return f"BORDERLINE_LOW_CONFIDENCE_{clean}"

        return None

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
        Transcribes 16kHz float32 audio numpy array with quality gating and hallucination filtering.
        """
        t_total_start = time.time()

        if audio_data is None or len(audio_data) == 0:
            return TranscriptionResult(
                text="",
                confidence="LOW",
                status=TranscriptionStatus.NO_SPEECH,
                rejection_reason="EMPTY_AUDIO"
            )

        if cancellation_token and cancellation_token.is_set():
            logger.info("[FasterWhisperSTT] Transcription cancelled prior to inference.")
            return TranscriptionResult(
                text="",
                confidence="LOW",
                status=TranscriptionStatus.NO_SPEECH,
                rejection_reason="CANCELLED"
            )

        # Stage 1: Preprocessing & energy checks
        t_prep_start = time.time()
        audio_dur = len(audio_data) / 16000.0
        rms = float(np.sqrt(np.mean(audio_data ** 2))) if len(audio_data) > 0 else 0.0
        peak = float(np.max(np.abs(audio_data))) if len(audio_data) > 0 else 0.0

        if audio_dur < 0.2:
            logger.debug(f"[FasterWhisperSTT] Audio duration {audio_dur:.2f}s is below minimum threshold (0.2s).")
            return TranscriptionResult(
                text="",
                confidence="LOW",
                status=TranscriptionStatus.NO_SPEECH,
                rejection_reason="AUDIO_TOO_SHORT",
                duration_sec=audio_dur,
            )

        # Near-zero energy check
        if rms < 0.002 and peak < 0.008:
            logger.debug(f"[FasterWhisperSTT] Audio energy is near-zero (rms={rms:.5f}, peak={peak:.5f}) -> NO_SPEECH.")
            return TranscriptionResult(
                text="",
                confidence="LOW",
                status=TranscriptionStatus.NO_SPEECH,
                rejection_reason="SILENCE_ENERGY_BELOW_THRESHOLD",
                duration_sec=audio_dur,
            )

        if not self._load_model():
            logger.error("[FasterWhisperSTT] Model not available for transcription.")
            return TranscriptionResult(
                text="",
                confidence="LOW",
                status=TranscriptionStatus.LOW_CONFIDENCE,
                rejection_reason="MODEL_UNAVAILABLE"
            )

        use_beam = beam_size if beam_size is not None else self.beam_size
        use_lang = language or self.language
        t_prep_dur = time.time() - t_prep_start

        # Stage 2: Faster-Whisper Inference
        t_inf_start = time.time()
        try:
            transcribe_kwargs = {
                "beam_size": use_beam,
                "language": use_lang,
                "vad_filter": True,
                "vad_parameters": dict(min_silence_duration_ms=500, speech_pad_ms=200),
                "condition_on_previous_text": False,  # Strict: never condition on previous text to prevent repetition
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
                    return TranscriptionResult(
                        text="",
                        confidence="LOW",
                        status=TranscriptionStatus.NO_SPEECH,
                        rejection_reason="CANCELLED"
                    )
                segment_list.append(seg)

            t_inf_dur = time.time() - t_inf_start

            # Stage 3: Postprocessing
            t_post_start = time.time()
            raw_text = "".join(s.text for s in segment_list).strip()

            avg_logprob = sum(s.avg_logprob for s in segment_list) / len(segment_list) if segment_list else -2.0
            no_speech_prob = sum(s.no_speech_prob for s in segment_list) / len(segment_list) if segment_list else 1.0
            compression_ratio = sum(s.compression_ratio for s in segment_list) / len(segment_list) if segment_list else 1.0
            speech_prob = max(0.0, min(1.0, 1.0 - no_speech_prob))
            t_post_dur = time.time() - t_post_start

            # Stage 4: Quality & Hallucination Policy Evaluation
            t_gate_start = time.time()
            status = TranscriptionStatus.VALID_TRANSCRIPT
            rejection_reason = None

            if not raw_text or not segment_list:
                status = TranscriptionStatus.NO_SPEECH
                rejection_reason = "NO_SPEECH_DETECTED"
            elif no_speech_prob >= self.no_speech_threshold:
                status = TranscriptionStatus.NO_SPEECH
                rejection_reason = f"HIGH_NO_SPEECH_PROB_{no_speech_prob:.2f}"
            elif avg_logprob < self.log_prob_threshold:
                status = TranscriptionStatus.LOW_CONFIDENCE
                rejection_reason = f"LOW_LOG_PROB_{avg_logprob:.2f}"
            else:
                hallucination_reason = self._check_hallucination(
                    raw_text, avg_logprob, no_speech_prob, audio_dur, compression_ratio
                )
                if hallucination_reason:
                    status = TranscriptionStatus.HALLUCINATION_FILTERED
                    rejection_reason = hallucination_reason

            # Assign Confidence Rating
            if avg_logprob >= -0.4 and no_speech_prob < 0.35 and status == TranscriptionStatus.VALID_TRANSCRIPT:
                confidence = "HIGH"
            elif avg_logprob >= -0.8 and no_speech_prob < 0.50 and status == TranscriptionStatus.VALID_TRANSCRIPT:
                confidence = "MEDIUM"
            else:
                confidence = "LOW"

            final_text = raw_text if status == TranscriptionStatus.VALID_TRANSCRIPT else ""
            t_gate_dur = time.time() - t_gate_start
            t_total_dur = time.time() - t_total_start
            rtf = t_total_dur / max(audio_dur, 0.001)

            res = TranscriptionResult(
                text=final_text,
                confidence=confidence,
                status=status,
                rejection_reason=rejection_reason,
                speech_prob=speech_prob,
                avg_logprob=avg_logprob,
                no_speech_prob=no_speech_prob,
                compression_ratio=compression_ratio,
                duration_sec=audio_dur,
                latency_sec=t_total_dur,
                language=info.language if hasattr(info, "language") else self.language,
                segments=[{"text": s.text, "start": s.start, "end": s.end} for s in segment_list]
            )

            self.last_metrics = {
                "whisper_sec": t_total_dur,
                "preprocessing_sec": t_prep_dur,
                "inference_sec": t_inf_dur,
                "postprocessing_sec": t_post_dur,
                "gating_sec": t_gate_dur,
                "confidence": confidence,
                "status": status.value,
                "transcript": final_text,
                "raw_text": raw_text,
                "audio_len_sec": audio_dur,
                "avg_logprob": avg_logprob,
                "speech_prob": speech_prob,
                "rtf": rtf,
                "rejection_reason": rejection_reason,
            }

            logger.info(
                f"[STT_STAGE_METRICS] audio_duration={audio_dur:.2f}s "
                f"preprocessing={t_prep_dur*1000:.1f}ms inference={t_inf_dur*1000:.1f}ms "
                f"postprocessing={t_post_dur*1000:.1f}ms gating={t_gate_dur*1000:.1f}ms "
                f"total_latency={t_total_dur:.2f}s rtf={rtf:.2f} "
                f"speech_probability={speech_prob:.2f} avg_logprob={avg_logprob:.2f} "
                f"status={status.value} reason={rejection_reason or 'ACCEPTED'}"
            )

            if status == TranscriptionStatus.VALID_TRANSCRIPT:
                logger.info(
                    f"[STT] VALID_TRANSCRIPT transcript='{final_text}' confidence={confidence} "
                    f"latency={t_total_dur:.2f}s audio={audio_dur:.2f}s logprob={avg_logprob:.2f} "
                    f"speech_prob={speech_prob:.2f} rtf={rtf:.2f}"
                )
            else:
                logger.info(
                    f"[STT_SEGMENT_REJECTED] reason={rejection_reason} status={status.value} "
                    f"speech_probability={speech_prob:.2f} avg_logprob={avg_logprob:.2f} "
                    f"duration_ms={audio_dur*1000:.1f} raw_text='{raw_text}'"
                )

            return res

        except Exception as exc:
            logger.error(f"[FasterWhisperSTT] Transcription error: {exc}", exc_info=True)
            return TranscriptionResult(
                text="",
                confidence="LOW",
                status=TranscriptionStatus.LOW_CONFIDENCE,
                rejection_reason=f"EXCEPTION_{exc}"
            )

    def health_check(self) -> Dict[str, Any]:
        return {
            "provider": "faster_whisper",
            "model": self.model_size,
            "device": self.device,
            "compute_type": self.compute_type,
            "beam_size": self.beam_size,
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

