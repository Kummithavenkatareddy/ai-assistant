"""
Laya System 1 Intent Decision Engine.
core/interaction/laya_classifier.py

Provides fast, structured System 1 decision-making for routing user utterances
into canonical InteractionType categories:
- CHAT
- TASK
- TASK_CONTROL
- CLARIFICATION
- IGNORE

Uses the verified Laya runtime (laya.Agent) with the choice decision primitive.
Resident singleton with single initialization, thread safety, and graceful fallback.
"""

from __future__ import annotations

import os
import time
import threading
from dataclasses import dataclass, field
from typing import Optional, Dict, Any

from logs.logger import logger
from events.state import emit_event
from contracts.decision_routing import InteractionType


# Default criteria tuned for SAM / Buddy voice interaction
DEFAULT_LAYA_CRITERIA: Dict[str, str] = {
    "CHAT": "Conversational talk, greetings, chit-chat, knowledge questions, definitions, explanations, or general informational statements.",
    "TASK": "Action request or command for the assistant to do something on the computer: open an app, search online, play music, or send messages.",
    "TASK_CONTROL": "Commands to stop, cancel, halt, terminate, pause, or interrupt current actions.",
    "CLARIFICATION": "Answers to an explicit question asked by the assistant, selecting an option, or providing requested details.",
    "IGNORE": "Unintelligible words, background noise, or accidental speech.",
}

DEFAULT_LAYA_INSTRUCTIONS: str = "Classify the user utterance into exactly one interaction category:"


@dataclass
class LayaDecisionResult:
    """Structured decision output produced by LayaIntentClassifier."""
    interaction_type: InteractionType
    confidence: float
    probabilities: Dict[str, float] = field(default_factory=dict)
    latency_ms: float = 0.0
    reason: str = ""
    model_name: str = ""
    device: str = "cpu"
    fallback_used: bool = False
    raw_output: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "interaction_type": self.interaction_type.value,
            "confidence": self.confidence,
            "probabilities": dict(self.probabilities),
            "latency_ms": self.latency_ms,
            "reason": self.reason,
            "model_name": self.model_name,
            "device": self.device,
            "fallback_used": self.fallback_used,
        }


class LayaIntentClassifier:
    """
    Resident System 1 Classifier wrapping the verified Laya Agent.
    Guarantees:
    - Single model load kept resident across turns.
    - Thread-safe inference serialization.
    - Full structured observability events.
    - Graceful degradation if model is unavailable or inference fails.
    """

    def __init__(
        self,
        model_id_or_path: Optional[str] = None,
        criteria: Optional[Dict[str, str]] = None,
        instructions: Optional[str] = None,
        timeout_sec: float = 3.0,
        min_confidence: float = 0.20,
        device: str = "cpu",
        resident: bool = True,
    ) -> None:
        self._lock = threading.Lock()
        self._model_path = model_id_or_path or os.environ.get(
            "LAYA_MODEL_PATH",
            "convaiinnovations/laya"
        )
        self._criteria = dict(criteria or DEFAULT_LAYA_CRITERIA)
        self._instructions = instructions or DEFAULT_LAYA_INSTRUCTIONS
        self._timeout_sec = timeout_sec
        self._min_confidence = min_confidence
        self._resident = resident

        self._agent = None
        self._is_loaded = False
        self._load_error: Optional[str] = None
        self._load_time_sec: float = 0.0
        self._device: str = device
        self._classification_count: int = 0

    @property
    def is_available(self) -> bool:
        with self._lock:
            return self._is_loaded and self._agent is not None

    @property
    def load_time_sec(self) -> float:
        return self._load_time_sec

    @property
    def active_device(self) -> str:
        return self._device

    @property
    def device(self) -> str:
        return self._device

    def initialize(self, force_reload: bool = False) -> bool:
        """Loads the verified Laya checkpoint once into memory."""
        with self._lock:
            if self._is_loaded and not force_reload:
                return True

            t0 = time.time()
            emit_event("LAYA_MODEL_LOAD_STARTED", {
                "model_path": self._model_path,
                "timestamp": t0,
            })
            logger.info(f"[LayaClassifier] Loading Laya model from '{self._model_path}'...")

            try:
                import laya

                # Detect hardware availability
                target_device = "cpu"
                try:
                    import torch
                    if torch.cuda.is_available():
                        target_device = "cuda"
                    elif hasattr(torch, "xpu") and torch.xpu.is_available():
                        target_device = "xpu"
                except Exception:
                    pass

                # Attempt loading with preferred device, fallback to CPU on error
                try:
                    agent = laya.load(self._model_path, device=target_device)
                    self._device = target_device
                except Exception as dev_exc:
                    if target_device != "cpu":
                        logger.warning(
                            f"[LayaClassifier] Failed to load on {target_device} ({dev_exc}), falling back to CPU."
                        )
                        agent = laya.load(self._model_path, device="cpu")
                        self._device = "cpu"
                    else:
                        raise dev_exc

                # Warmup run to compile/cache shapes & detect dtype/device mismatches
                try:
                    warm_questions = {
                        "intent": {
                            "type": "choice",
                            "instructions": self._instructions,
                            "criteria": self._criteria,
                        }
                    }
                    agent.predict(state="hello", questions=warm_questions)
                except Exception as warm_exc:
                    err_msg = str(warm_exc)
                    logger.warning(f"[LayaClassifier] Warmup run exception: {warm_exc}")
                    repaired = False
                    if "BFloat16" in err_msg or "Float" in err_msg or "dtype" in err_msg.lower():
                        try:
                            import torch
                            model_obj = getattr(agent, "model", getattr(agent, "_model", None))
                            if model_obj and hasattr(model_obj, "to"):
                                logger.info("[LayaClassifier] Harmonizing model parameters to torch.float32...")
                                model_obj.to(dtype=torch.float32)
                                agent.predict(state="hello", questions=warm_questions)
                                repaired = True
                                logger.info("[LayaClassifier] Model dtype harmonization succeeded.")
                        except Exception as repair_exc:
                            logger.warning(f"[LayaClassifier] Dtype harmonization failed: {repair_exc}")

                    if not repaired and target_device != "cpu":
                        logger.warning(f"[LayaClassifier] Falling back to CPU with float32 due to warmup failure: {warm_exc}")
                        try:
                            agent = laya.load(self._model_path, device="cpu")
                            self._device = "cpu"
                            import torch
                            model_obj = getattr(agent, "model", getattr(agent, "_model", None))
                            if model_obj and hasattr(model_obj, "to"):
                                model_obj.to(dtype=torch.float32)
                            agent.predict(state="hello", questions=warm_questions)
                        except Exception as cpu_exc:
                            logger.error(f"[LayaClassifier] CPU fallback after warmup failure failed: {cpu_exc}")

                self._agent = agent
                self._is_loaded = True
                self._load_error = None
                self._load_time_sec = time.time() - t0

                emit_event("LAYA_MODEL_LOAD_COMPLETED", {
                    "model_path": self._model_path,
                    "device": self._device,
                    "load_time_sec": self._load_time_sec,
                })
                logger.info(
                    f"[LayaClassifier] Laya initialized successfully on device='{self._device}' "
                    f"in {self._load_time_sec:.2f}s."
                )
                return True

            except Exception as e:
                self._load_error = str(e)
                self._is_loaded = False
                self._agent = None
                logger.error(f"[LayaClassifier] Failed to load Laya model: {e}")
                emit_event("LAYA_MODEL_LOAD_FAILED", {
                    "model_path": self._model_path,
                    "error": str(e),
                })
                return False

    def classify(
        self,
        text: str,
        session_id: str = "default_session",
        turn_id: str = "default_turn",
    ) -> LayaDecisionResult:
        """
        Classifies an utterance into an InteractionType using Laya's choice primitive.
        Returns a structured LayaDecisionResult.
        """
        if not self._is_loaded:
            self.initialize()

        with self._lock:
            self._classification_count += 1
            cur_count = self._classification_count

        t_start = time.time()
        emit_event("LAYA_CLASSIFICATION_STARTED", {
            "session_id": session_id,
            "turn_id": turn_id,
            "count": cur_count,
        })

        if not self.is_available:
            dur_ms = (time.time() - t_start) * 1000
            emit_event("LAYA_CLASSIFICATION_FALLBACK", {
                "session_id": session_id,
                "turn_id": turn_id,
                "reason": "model_unavailable",
                "error": self._load_error,
            })
            return LayaDecisionResult(
                interaction_type=InteractionType.CHAT,
                confidence=0.50,
                probabilities={},
                latency_ms=dur_ms,
                reason="laya_unavailable_fallback",
                device=self._device,
                fallback_used=True,
            )

        questions = {
            "intent": {
                "type": "choice",
                "instructions": self._instructions,
                "criteria": self._criteria,
            }
        }

        try:
            with self._lock:
                raw_res = self._agent.predict(state=text, questions=questions)
            dur_ms = (time.time() - t_start) * 1000

            answers = raw_res.get("answers", {})
            intent_ans = answers.get("intent", {})

            choice_str = intent_ans.get("choice", "").strip().upper()
            probs = intent_ans.get("probabilities", {})
            # Use answer_confidence if present, fallback to max probability or confidence
            conf = float(
                intent_ans.get("answer_confidence")
                or probs.get(choice_str)
                or intent_ans.get("confidence")
                or 0.50
            )

            # Map raw string to canonical InteractionType
            try:
                mapped_type = InteractionType(choice_str)
            except ValueError:
                logger.warning(
                    f"[LayaClassifier] Unknown choice '{choice_str}' from Laya; defaulting to CHAT."
                )
                mapped_type = InteractionType.CHAT

            emit_event("LAYA_CLASSIFICATION_COMPLETED", {
                "session_id": session_id,
                "turn_id": turn_id,
                "choice": mapped_type.value,
                "confidence": conf,
                "latency_ms": dur_ms,
            })

            return LayaDecisionResult(
                interaction_type=mapped_type,
                confidence=conf,
                probabilities=probs,
                latency_ms=dur_ms,
                reason="laya_system1_decision",
                model_name=raw_res.get("model", "laya-rl-agent"),
                device=self._device,
                fallback_used=False,
                raw_output=raw_res,
            )

        except Exception as inf_exc:
            dur_ms = (time.time() - t_start) * 1000
            err_msg = str(inf_exc)
            if ("BFloat16" in err_msg or "Float" in err_msg) and not getattr(self, "_dtype_repaired", False):
                self._dtype_repaired = True
                try:
                    import torch
                    model_obj = getattr(self._agent, "model", getattr(self._agent, "_model", None))
                    if model_obj and hasattr(model_obj, "to"):
                        logger.info("[LayaClassifier] Dynamic repair on inference error: converting model to torch.float32")
                        model_obj.to(dtype=torch.float32)
                        with self._lock:
                            raw_res = self._agent.predict(state=text, questions=questions)
                        dur_ms = (time.time() - t_start) * 1000
                        answers = raw_res.get("answers", {})
                        intent_ans = answers.get("intent", {})
                        choice_str = intent_ans.get("choice", "").strip().upper()
                        probs = intent_ans.get("probabilities", {})
                        conf = float(
                            intent_ans.get("answer_confidence")
                            or probs.get(choice_str)
                            or intent_ans.get("confidence")
                            or 0.50
                        )
                        try:
                            mapped_type = InteractionType(choice_str)
                        except ValueError:
                            mapped_type = InteractionType.CHAT
                        return LayaDecisionResult(
                            interaction_type=mapped_type,
                            confidence=conf,
                            probabilities=probs,
                            latency_ms=dur_ms,
                            reason="laya_system1_decision_repaired",
                            model_name=raw_res.get("model", "laya-rl-agent"),
                            device=self._device,
                            fallback_used=False,
                            raw_output=raw_res,
                        )
                except Exception as retry_exc:
                    logger.error(f"[LayaClassifier] Dynamic dtype repair retry failed: {retry_exc}")

            logger.error(f"[LayaClassifier] Inference error: {inf_exc}")
            emit_event("LAYA_CLASSIFICATION_FAILED", {
                "session_id": session_id,
                "turn_id": turn_id,
                "error": str(inf_exc),
                "latency_ms": dur_ms,
            })
            emit_event("LAYA_CLASSIFICATION_FALLBACK", {
                "session_id": session_id,
                "turn_id": turn_id,
                "reason": "inference_error",
                "error": str(inf_exc),
            })
            return LayaDecisionResult(
                interaction_type=InteractionType.CHAT,
                confidence=0.50,
                probabilities={},
                latency_ms=dur_ms,
                reason=f"laya_error_fallback: {inf_exc}",
                device=self._device,
                fallback_used=True,
            )


# Global singleton management
_laya_classifier_instance: Optional[LayaIntentClassifier] = None
_laya_lock = threading.Lock()


def get_laya_classifier() -> LayaIntentClassifier:
    """Returns the process-wide LayaIntentClassifier singleton."""
    global _laya_classifier_instance
    with _laya_lock:
        if _laya_classifier_instance is None:
            _laya_classifier_instance = LayaIntentClassifier()
        return _laya_classifier_instance


get_laya_intent_classifier = get_laya_classifier


def reset_laya_classifier() -> None:
    """Resets the singleton instance (primarily for testing)."""
    global _laya_classifier_instance
    with _laya_lock:
        _laya_classifier_instance = None
