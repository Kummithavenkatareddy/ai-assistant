"""
OpenWakeWord Base Wake Detector for Sam.

Implements Stage-1 lightweight wake detection:
- Processes 16kHz mono audio frames.
- Loads custom 'hey_sam.onnx' model via openWakeWord ONNX runtime.
- Produces WAKE_CANDIDATE when activation score >= wake threshold.
- Routes candidate to Stage-2 SpeakerWakeVerifier.
- Never directly executes commands, never invokes UnifiedInputPipeline.
"""

import os
import time
import threading
from typing import Optional, Dict, Any, List
import numpy as np

from logs.logger import logger
from providers.wakeword.base import WakeDetector
from services.wakeword.speaker_verifier import SpeakerWakeVerifier


class OpenWakeWordDetector(WakeDetector):
    """
    OpenWakeWord Stage-1 wake detector with integrated Stage-2 speaker verification handoff.
    """

    SAMPLE_RATE = 16000
    CHUNK_SIZE = 1280  # 80ms at 16kHz

    def __init__(
        self,
        model_path: str,
        wake_threshold: float = 0.5,
        verifier: Optional[SpeakerWakeVerifier] = None,
        oww_model: Optional[Any] = None,
    ):
        self.model_path = model_path
        self.wake_threshold = float(wake_threshold)
        self.verifier = verifier
        self._oww_model = oww_model

        self._running = False
        self._lock = threading.RLock()
        self._model_name = ""
        self._model_input_size = 16

        # Metrics
        self._total_frames = 0
        self._candidate_count = 0
        self._confirmed_count = 0
        self._last_score_log_time = 0.0

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def start(self) -> bool:
        """Loads ONNX model and initializes openWakeWord session."""
        with self._lock:
            if self._running:
                return True

            if self._oww_model is not None:
                self._running = True
                self._model_name = getattr(self._oww_model, "models", {}).keys()
                self._model_name = list(self._model_name)[0] if self._model_name else "hey_sam"
                logger.info(f"[OpenWakeWordDetector] Started with injected model '{self._model_name}'.")
                return True

            if not self.model_path or not os.path.exists(self.model_path):
                logger.warning(f"[OpenWakeWordDetector] Base model artifact missing: '{self.model_path}'")
                self._running = False
                return False

            try:
                from openwakeword.model import Model as OWWModel
                self._oww_model = OWWModel(
                    wakeword_models=[self.model_path],
                    inference_framework="onnx",
                )
                model_keys = list(self._oww_model.models.keys())
                self._model_name = model_keys[0] if model_keys else "hey_sam"
                self._model_input_size = self._oww_model.model_inputs.get(self._model_name, 16)
                self._running = True
                logger.info(
                    f"[OpenWakeWordDetector] Loaded custom base model: '{self.model_path}' "
                    f"(model_name='{self._model_name}', input_size={self._model_input_size})"
                )
                return True
            except Exception as exc:
                logger.error(f"[OpenWakeWordDetector] Failed to initialize model '{self.model_path}': {exc}")
                self._running = False
                self._oww_model = None
                return False

    def stop(self) -> None:
        """Stops detector session."""
        with self._lock:
            self._running = False
            self._oww_model = None
            logger.info("[OpenWakeWordDetector] Stopped cleanly.")

    def reset(self) -> None:
        """Resets internal prediction and preprocessor buffers."""
        with self._lock:
            if self._oww_model is not None and hasattr(self._oww_model, "reset"):
                try:
                    self._oww_model.reset()
                except Exception:
                    pass

    def feed_audio(self, audio: np.ndarray) -> Optional[Dict[str, Any]]:
        """
        Feeds a chunk of 16kHz mono audio into the detector.

        Flow:
        audio -> OpenWakeWord -> score >= wake_threshold -> WAKE_CANDIDATE
              -> SpeakerWakeVerifier -> verifier_score >= verifier_threshold -> WAKE_CONFIRMED.
        If rejected -> returns None (system remains PASSIVE).
        """
        with self._lock:
            if not self._running or self._oww_model is None:
                return None

            self._total_frames += 1

            # Ensure audio is 1D int16 array
            if audio.dtype == np.float32 or audio.dtype == np.float64:
                audio_int16 = np.clip(audio * 32768.0, -32768, 32767).astype(np.int16)
            else:
                audio_int16 = audio.astype(np.int16)

            # Predict base wake-word activation
            try:
                predictions = self._oww_model.predict(audio_int16)
            except Exception as exc:
                logger.debug(f"[OpenWakeWordDetector] Prediction exception: {exc}")
                return None

            # Get score for target model
            score = 0.0
            if isinstance(predictions, dict):
                score = float(predictions.get(self._model_name, 0.0))
                if score == 0.0 and len(predictions) == 1:
                    score = float(list(predictions.values())[0])

            now = time.time()
            if (now - self._last_score_log_time >= 2.0) or score > 0.15:
                logger.debug(f"[WakeWord] model={self._model_name} score={score:.3f}")
                self._last_score_log_time = now

            if score < self.wake_threshold:
                return None

            # Stage 1 satisfied: WAKE_CANDIDATE
            self._candidate_count += 1
            logger.info(f"[WakeWord] model={self._model_name} score={score:.3f}")
            logger.info(f"[WakeWord] HEY SAM DETECTED score={score:.3f}")
            logger.info(
                f"[WAKE] CANDIDATE_DETECTED phrase=\"hey sam\" "
                f"score={score:.3f} threshold={self.wake_threshold:.3f}"
            )

            candidate_payload = {
                "phrase": "hey sam",
                "score": score,
                "threshold": self.wake_threshold,
                "status": "WAKE_CANDIDATE",
                "verified": False,
            }

            # Stage 2: Speaker-specific verification (if verifier is configured)
            if self.verifier is not None:
                # Extract features from openWakeWord preprocessor
                features = None
                if hasattr(self._oww_model, "preprocessor") and hasattr(self._oww_model.preprocessor, "get_features"):
                    try:
                        features = self._oww_model.preprocessor.get_features(self._model_input_size)
                    except Exception as exc:
                        logger.warning(f"[OpenWakeWordDetector] Feature extraction warning: {exc}")

                if features is None:
                    # Fallback feature representation for testing/mocks
                    features = np.zeros((1, self._model_input_size, 96), dtype=np.float32)

                is_verified, verifier_score = self.verifier.verify(features)
                candidate_payload["verifier_score"] = verifier_score

                if is_verified:
                    self._confirmed_count += 1
                    candidate_payload["status"] = "WAKE_CONFIRMED"
                    candidate_payload["verified"] = True
                    logger.info(
                        f"[WAKE] CONFIRMED phrase=\"hey sam\" "
                        f"base_score={score:.3f} verifier_score={verifier_score:.3f}"
                    )
                    return candidate_payload
                else:
                    logger.info(
                        f"[WAKE] CANDIDATE_DISCARDED phrase=\"hey sam\" "
                        f"reason=speaker_verification_failed verifier_score={verifier_score:.3f}"
                    )
                    return None

            # If no verifier configured, candidate promotes to confirmed
            self._confirmed_count += 1
            candidate_payload["status"] = "WAKE_CONFIRMED"
            candidate_payload["verified"] = True
            logger.info(f"[WAKE] CONFIRMED phrase=\"hey sam\" score={score:.3f}")
            return candidate_payload

    def health_check(self) -> Dict[str, Any]:
        with self._lock:
            verifier_health = self.verifier.health_check() if self.verifier else None
            return {
                "component": "OpenWakeWordDetector",
                "running": self._running,
                "model_path": self.model_path,
                "model_name": self._model_name,
                "wake_threshold": self.wake_threshold,
                "total_frames": self._total_frames,
                "candidate_count": self._candidate_count,
                "confirmed_count": self._confirmed_count,
                "verifier": verifier_health,
            }
