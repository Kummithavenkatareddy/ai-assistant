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
        wake_threshold: float = 0.38,
        verifier: Optional[SpeakerWakeVerifier] = None,
        oww_model: Optional[Any] = None,
        debounce_seconds: float = 2.5,
    ):
        self.model_path = model_path
        self.wake_threshold = float(wake_threshold)
        self.verifier = verifier
        self._oww_model = oww_model
        self._debounce_seconds = float(debounce_seconds)

        self._running = False
        self._is_fallback = False
        self._lock = threading.RLock()
        self._model_name = ""
        self._model_input_size = 16

        # Metrics and rate-limited diagnostic tracking
        self._total_frames = 0
        self._candidate_count = 0
        self._confirmed_count = 0
        self._last_score_log_time = 0.0
        self._last_diagnostic_time = 0.0
        self._last_frame_time = 0.0
        self._last_frame_mono = 0.0
        self._latest_score = 0.0
        self._last_detection_timestamp = 0.0
        self._last_signal_stats: Dict[str, Any] = {}

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def is_fallback(self) -> bool:
        with self._lock:
            return self._is_fallback

    def start(self) -> bool:
        """Loads ONNX model and initializes openWakeWord session."""
        with self._lock:
            if self._running:
                return True

            if self._oww_model is not None:
                self._running = True
                self._is_fallback = False
                self._model_name = getattr(self._oww_model, "models", {}).keys()
                self._model_name = list(self._model_name)[0] if self._model_name else "hey_sam"
                logger.info(f"[OpenWakeWordDetector] Started with injected model '{self._model_name}'.")
                return True

            if not self.model_path or not os.path.exists(self.model_path):
                logger.warning(f"[OpenWakeWordDetector] Base model artifact missing: '{self.model_path}'")
                self._running = False
                self._is_fallback = True
                return False

            try:
                from openwakeword.model import Model as OWWModel

                # Deterministically discover required auxiliary ONNX assets
                model_dir = os.path.dirname(os.path.abspath(self.model_path))
                melspec_candidate = os.path.join(model_dir, "melspectrogram.onnx")
                embedding_candidate = os.path.join(model_dir, "embedding_model.onnx")

                oww_kwargs = {
                    "wakeword_models": [self.model_path],
                    "inference_framework": "onnx",
                }
                if os.path.exists(melspec_candidate):
                    oww_kwargs["melspec_model_path"] = melspec_candidate
                if os.path.exists(embedding_candidate):
                    oww_kwargs["embedding_model_path"] = embedding_candidate

                self._oww_model = OWWModel(**oww_kwargs)
                model_keys = list(self._oww_model.models.keys())
                self._model_name = model_keys[0] if model_keys else "hey_sam"
                self._model_input_size = self._oww_model.model_inputs.get(self._model_name, 16)
                self._running = True
                self._is_fallback = False
                logger.info(
                    f"[OpenWakeWordDetector] Loaded custom base model: '{self.model_path}' "
                    f"(model_name='{self._model_name}', input_size={self._model_input_size}, threshold={self.wake_threshold:.3f})"
                )
                return True
            except Exception as exc:
                logger.error(f"[OpenWakeWordDetector] Failed to initialize model '{self.model_path}': {exc}")
                self._running = False
                self._oww_model = None
                self._is_fallback = True
                return False

    def stop(self) -> None:
        """Stops detector session."""
        with self._lock:
            self._running = False
            self._oww_model = None
            logger.info("[OpenWakeWordDetector] Stopped cleanly.")

    def reset_scores(self) -> None:
        """Clears score buffers without purging preprocessor features."""
        with self._lock:
            if self._oww_model is not None and hasattr(self._oww_model, "prediction_buffer"):
                for mdl in getattr(self._oww_model, "models", {}).keys():
                    if mdl in self._oww_model.prediction_buffer:
                        self._oww_model.prediction_buffer[mdl].clear()

    def reset(self, clear_preprocessor: bool = False) -> None:
        """Resets internal prediction buffers, optionally clearing preprocessor."""
        with self._lock:
            if clear_preprocessor:
                if self._oww_model is not None and hasattr(self._oww_model, "reset"):
                    try:
                        self._oww_model.reset()
                    except Exception:
                        pass
            else:
                self.reset_scores()

    def feed_audio(
        self,
        audio: np.ndarray,
        *,
        enqueued_mono: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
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

            now = time.time()
            now_mono = time.monotonic()
            self._total_frames += 1
            interval_ms = (now_mono - self._last_frame_mono) * 1000.0 if self._last_frame_mono > 0 else 0.0
            self._last_frame_mono = now_mono
            self._last_frame_time = now
            queue_age_ms = max(0.0, (now_mono - enqueued_mono) * 1000.0) if enqueued_mono is not None else 0.0
            frame_age_ms = queue_age_ms if enqueued_mono is not None else interval_ms

            # Ensure audio is 1D int16 array without double-scaling
            if audio.dtype == np.float32 or audio.dtype == np.float64:
                audio_int16 = np.clip(audio * 32768.0, -32768, 32767).astype(np.int16)
            else:
                audio_int16 = np.asarray(audio, dtype=np.int16).reshape(-1)

            try:
                from services.audio.audio_utils import compute_pcm_signal_stats
                self._last_signal_stats = compute_pcm_signal_stats(
                    audio_int16,
                    sample_rate=self.SAMPLE_RATE,
                    channels=1,
                )
            except Exception:
                self._last_signal_stats = {}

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

            self._latest_score = score
            cooldown_active = (now - self._last_detection_timestamp) < self._debounce_seconds
            decision = "BELOW_THRESHOLD"
            if score >= self.wake_threshold:
                decision = "DEBOUNCE_COOLDOWN" if cooldown_active else "WAKE_ACCEPTED"

            # Rate-limited periodic diagnostics (0.5s when score rises >0.05, 2.0s idle)
            diag_interval = 0.5 if score > 0.05 else 2.0
            if (now - self._last_diagnostic_time >= diag_interval):
                self._last_diagnostic_time = now
                sig = self._last_signal_stats or {}
                logger.info(
                    f"[WAKE_DIAGNOSTIC] frames={self._total_frames} interval_ms={interval_ms:.1f} age={frame_age_ms:.1f}ms "
                    f"input={self.SAMPLE_RATE}Hz/1ch/{audio_int16.dtype} chunk_len={len(audio_int16)} "
                    f"rms={sig.get('rms', 0.0):.5f} peak={sig.get('peak', 0.0):.5f} nz={sig.get('nonzero_ratio', 0.0):.3f} "
                    f"expected_shape=[1,{self._model_input_size},96] score={score:.4f} "
                    f"threshold={self.wake_threshold:.3f} decision={decision} "
                    f"candidates={self._candidate_count} confirmed={self._confirmed_count} "
                    f"cooldown={'ACTIVE' if cooldown_active else 'READY'}"
                )
                try:
                    diag_data = {
                        "best_model": self._model_name,
                        "best_score": round(score, 4),
                        "latest_score": round(score, 4),
                        "threshold": round(self.wake_threshold, 4),
                        "activated": score >= self.wake_threshold and not cooldown_active,
                        "total_frames": self._total_frames,
                        "last_frame_age_ms": round(frame_age_ms, 2),
                        "sample_rate": self.SAMPLE_RATE,
                        "channels": 1,
                        "dtype": str(audio_int16.dtype),
                        "frame_length": len(audio_int16),
                        "expected_model_input_size": self._model_input_size,
                        "expected_model_shape": [1, self._model_input_size, 96],
                        "decision": decision,
                        "candidate_count": self._candidate_count,
                        "confirmed_count": self._confirmed_count,
                        "cooldown_active": cooldown_active,
                    }
                    from events.bus import get_event_bus
                    get_event_bus().publish("WAKE_FRAME_DIAGNOSTIC", diag_data)
                except Exception:
                    pass

            if (now - self._last_score_log_time >= 2.0) or score > 0.15:
                logger.debug(f"[WakeWord] model={self._model_name} score={score:.3f}")
                self._last_score_log_time = now

            if score < self.wake_threshold:
                return None

            if cooldown_active:
                logger.info(
                    f"[WAKE] DEBOUNCE_SUPPRESSED phrase=\"hey sam\" "
                    f"score={score:.3f} threshold={self.wake_threshold:.3f} "
                    f"cooldown_remaining={self._debounce_seconds - (now - self._last_detection_timestamp):.2f}s"
                )
                return None

            self._last_detection_timestamp = now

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
