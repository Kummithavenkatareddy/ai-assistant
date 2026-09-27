"""
Speaker-Specific Wake Verifier for Sam.

Provides Stage-2 verification: evaluates custom voice embedding features against
a user-trained OpenWakeWord speaker verifier model (.pkl).
Only runs when the base wake-word detector produces a candidate activation >= wake threshold.
"""

import os
import pickle
import threading
from typing import Optional, Tuple, Dict, Any
import numpy as np

from logs.logger import logger


class SpeakerWakeVerifier:
    """
    Stage-2 Speaker Verifier for personalized wake detection.

    Invariants:
    - Never runs continuously on raw audio frames.
    - Only invoked when base wake detector produces a score >= wake threshold.
    - If verifier rejects, the assistant remains PASSIVE.
    - Speaker verification is an acoustic filter, NOT security authorization.
    """

    def __init__(
        self,
        verifier_path: Optional[str] = None,
        threshold: float = 0.5,
        model: Optional[Any] = None,
    ):
        self.verifier_path = verifier_path
        self.threshold = float(threshold)
        self._model = model
        self._is_loaded = model is not None
        self._lock = threading.RLock()

        # Telemetry metrics
        self._verify_count = 0
        self._accept_count = 0
        self._reject_count = 0

        if self._model is None and self.verifier_path:
            self.load(self.verifier_path)

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._is_loaded and self._model is not None

    def load(self, path: Optional[str] = None) -> bool:
        """
        Loads the speaker verifier model (.pkl) from disk.
        Fails safely without crashing if artifact is missing or corrupted.
        """
        target_path = path or self.verifier_path
        with self._lock:
            if not target_path or not os.path.exists(target_path):
                logger.warning(f"[SpeakerWakeVerifier] Model artifact missing: '{target_path}'")
                self._is_loaded = False
                self._model = None
                return False

            try:
                with open(target_path, "rb") as f:
                    loaded = pickle.load(f)

                self._model = loaded
                self.verifier_path = target_path
                self._is_loaded = True
                logger.info(f"[SpeakerWakeVerifier] Loaded speaker verifier model: {target_path}")
                return True
            except Exception as exc:
                logger.error(f"[SpeakerWakeVerifier] Failed to load '{target_path}': {exc}")
                self._is_loaded = False
                self._model = None
                return False

    def verify(self, features: np.ndarray) -> Tuple[bool, float]:
        """
        Verifies whether the given extracted audio features match the enrolled speaker.

        Args:
            features: Extracted openWakeWord embedding features (e.g. shape (1, 16, 96)).

        Returns:
            (is_verified, confidence_score)
        """
        with self._lock:
            if not self.is_loaded or self._model is None:
                logger.warning("[SpeakerWakeVerifier] Verification requested but model is not loaded.")
                return False, 0.0

            self._verify_count += 1
            try:
                score = 0.0
                if hasattr(self._model, "predict_proba"):
                    probs = self._model.predict_proba(features)
                    # Binary classifier prob for class 1
                    score = float(probs[0][-1])
                elif hasattr(self._model, "predict"):
                    preds = self._model.predict(features)
                    score = float(preds[0])
                elif callable(self._model):
                    res = self._model(features)
                    score = float(res)
                else:
                    logger.warning("[SpeakerWakeVerifier] Model object does not support predict/predict_proba.")
                    return False, 0.0

                is_verified = bool(score >= self.threshold)
                if is_verified:
                    self._accept_count += 1
                    logger.info(
                        f"[SPEAKER_VERIFIER] ACCEPTED score={score:.3f} "
                        f"threshold={self.threshold:.3f}"
                    )
                else:
                    self._reject_count += 1
                    logger.info(
                        f"[SPEAKER_VERIFIER] REJECTED score={score:.3f} "
                        f"threshold={self.threshold:.3f} reason=below_threshold"
                    )

                return is_verified, score

            except Exception as exc:
                logger.error(f"[SpeakerWakeVerifier] Verification exception: {exc}")
                self._reject_count += 1
                return False, 0.0

    def health_check(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "component": "SpeakerWakeVerifier",
                "loaded": self.is_loaded,
                "path": self.verifier_path,
                "threshold": self.threshold,
                "verify_count": self._verify_count,
                "accept_count": self._accept_count,
                "reject_count": self._reject_count,
            }
