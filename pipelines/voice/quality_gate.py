"""
Transcript Quality Gate for Whisper STT.
Prevents low-confidence and hallucinated noise transcripts from flowing into action planning.
"""

from __future__ import annotations

from typing import Tuple
from logs.logger import logger


class TranscriptQualityGate:
    """
    Evaluates Whisper transcript quality and filters out hallucinations,
    low-confidence noise, and no-speech artifacts.
    """

    NOISE_OR_HALLUCINATED_PHRASES = {
        "i always love you",
        "i'm going to push this",
        "i'm not sure if that's it",
        "thank you for watching",
        "thank you for watching.",
        "thanks for watching",
        "thanks for watching.",
        "please subscribe",
        "subscribe",
        "like and subscribe",
        "watching",
        "subtitles by",
        "translated by",
        "captioning by",
        "subscribe to my channel",
        "you",
        "uh",
        "um",
        "ah",
        "bye bye",
        "thank you",
        "silence",
    }

    @classmethod
    def evaluate(
        cls,
        transcript: str,
        confidence: str = "HIGH",
        no_speech_prob: float = 0.0,
        avg_logprob: float = 0.0
    ) -> Tuple[bool, str]:
        """
        Returns (is_valid, reason).
        """
        if not transcript or not transcript.strip():
            return False, "EMPTY_TRANSCRIPT"

        clean = transcript.strip().lower().rstrip(".?!")

        # 1. Check known Whisper hallucination/silence loops
        if clean in cls.NOISE_OR_HALLUCINATED_PHRASES:
            logger.warning(f"[TranscriptQualityGate] Rejected known hallucinated/noise transcript: '{transcript}'")
            return False, "KNOWN_HALLUCINATION_OR_NOISE"

        # 2. Check no_speech_prob
        if no_speech_prob > 0.6:
            logger.warning(f"[TranscriptQualityGate] Rejected high no_speech_prob ({no_speech_prob:.2f}): '{transcript}'")
            return False, "HIGH_NO_SPEECH_PROB"

        # 3. Check low confidence rating
        if isinstance(confidence, (int, float)):
            is_low = confidence < 0.6
            conf_upper = f"{confidence:.2f}"
        else:
            conf_upper = str(confidence).upper()
            is_low = (conf_upper == "LOW")

        if is_low:
            logger.warning(f"[TranscriptQualityGate] Rejected low-confidence transcript (conf={conf_upper}, logprob={avg_logprob:.2f}): '{transcript}'")
            return False, "LOW_CONFIDENCE"

        # 4. Check repeated word hallucination loops (e.g. "you you you you")
        words = clean.split()
        if len(words) >= 4 and len(set(words)) == 1:
            logger.warning(f"[TranscriptQualityGate] Rejected repetitive word loop: '{transcript}'")
            return False, "REPETITIVE_LOOP"

        return True, "VALID_TRANSCRIPT"

    @classmethod
    def is_rejected(
        cls,
        transcript: str,
        confidence: str = "HIGH",
        no_speech_prob: float = 0.0,
        avg_logprob: float = 0.0
    ) -> bool:
        """Returns True if the transcript should be rejected."""
        valid, _ = cls.evaluate(
            transcript=transcript,
            confidence=confidence,
            no_speech_prob=no_speech_prob,
            avg_logprob=avg_logprob
        )
        return not valid
