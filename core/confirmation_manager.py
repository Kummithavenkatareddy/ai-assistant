"""
Centralized Confirmation Manager for sam.

Provides a unified, deterministic pending-confirmation mechanism.
Ensures both TEXT and VOICE confirmation responses resolve the SAME active pending confirmation,
intercepting responses BEFORE normal ConversationManager / LLM processing to prevent duplicate goal creation.
"""

import re
import time
import uuid
import threading
from typing import Optional, Dict, Any
from dataclasses import dataclass, field

from logs.logger import logger


POSITIVE_KEYWORDS = (
    "yes", "yeah", "sure", "proceed", "confirm",
    "ok", "okay", "do it", "yep", "affirmative", "correct", "go ahead",
    "yes please", "yes do it", "sounds good", "please do", "looks good"
)

NEGATIVE_KEYWORDS = (
    "no", "nope", "cancel", "stop", "don't", "dont",
    "reject", "never mind", "abort", "dismiss", "no thanks"
)


@dataclass
class PendingConfirmation:
    confirmation_id: str
    goal_id: str
    action_name: str
    prompt_text: str
    parameters: Dict[str, Any]
    created_at: float = field(default_factory=time.time)
    timeout: float = 30.0
    resolved: bool = False
    result: Optional[str] = None  # "CONFIRMED", "REJECTED", "CANCELLED", "TIMEOUT"
    event: threading.Event = field(default_factory=threading.Event)

    @property
    def is_expired(self) -> bool:
        return (time.time() - self.created_at) > self.timeout


class ConfirmationManager:
    """Singleton manager tracking pending user confirmations."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: Optional[PendingConfirmation] = None
        self._confirmed_actions: Dict[str, set] = {}  # goal_id -> set of confirmed action names

    def mark_confirmed(self, goal_id: str, action_name: str) -> None:
        """Records that an action has been explicitly confirmed by user for this goal."""
        if not goal_id or goal_id == "system":
            return
        with self._lock:
            if goal_id not in self._confirmed_actions:
                self._confirmed_actions[goal_id] = set()
            self._confirmed_actions[goal_id].add(action_name)
            logger.info(f"[ConfirmationManager] Action '{action_name}' marked as CONFIRMED for goal_id={goal_id}")

    def is_action_confirmed(self, goal_id: str, action_name: str) -> bool:
        """Checks if an action has already been confirmed by user for this goal."""
        if not goal_id or goal_id == "system":
            return False
        with self._lock:
            return action_name in self._confirmed_actions.get(goal_id, set())

    def consume_confirmed(self, goal_id: str, action_name: str) -> bool:
        """Consumes a confirmed action so it cannot be reused."""
        if not goal_id or goal_id == "system":
            return False
        with self._lock:
            actions = self._confirmed_actions.get(goal_id, set())
            if action_name in actions:
                actions.remove(action_name)
                return True
            return False

    def register_confirmation(
        self,
        goal_id: str,
        action_name: str,
        prompt_text: str,
        parameters: Dict[str, Any],
        timeout: float = 30.0
    ) -> PendingConfirmation:
        """Registers a new pending confirmation for an active goal."""
        with self._lock:
            if self._pending and not self._pending.resolved and not self._pending.is_expired:
                logger.warning(
                    f"[ConfirmationManager] Overwriting unresolved confirmation "
                    f"id={self._pending.confirmation_id} with new confirmation for goal_id={goal_id}."
                )
                self._pending.result = "CANCELLED"
                self._pending.resolved = True
                self._pending.event.set()

            conf_id = str(uuid.uuid4())[:8]
            pending = PendingConfirmation(
                confirmation_id=conf_id,
                goal_id=goal_id,
                action_name=action_name,
                prompt_text=prompt_text,
                parameters=parameters,
                timeout=timeout
            )
            self._pending = pending
            logger.info(f"[CONFIRMATION] required action={action_name} prompt={prompt_text!r}")
            try:
                from core.user_event_stream import emit_user_event
                emit_user_event("CONFIRMATION_REQUIRED", prompt_text, {"confirmation_id": conf_id, "action": action_name})
            except Exception:
                pass
            logger.debug(
                f"[ConfirmationManager] Registered pending confirmation id={conf_id} "
                f"for goal_id={goal_id} action={action_name} prompt={prompt_text!r}"
            )
            try:
                from core.event_bus import get_event_bus
                from core.events import emit_event
                payload = {
                    "confirmation_id": conf_id,
                    "goal_id": goal_id,
                    "action": action_name,
                    "prompt": prompt_text,
                    "parameters": parameters,
                }
                get_event_bus().publish("confirmation_required", payload)
                emit_event("CONFIRMATION_REQUIRED", payload)
            except Exception:
                pass
            return pending

    def get_pending(self) -> Optional[PendingConfirmation]:
        """Returns current pending confirmation if active and unexpired."""
        with self._lock:
            if self._pending:
                if self._pending.is_expired and not self._pending.resolved:
                    logger.info(f"[ConfirmationManager] Pending confirmation id={self._pending.confirmation_id} expired.")
                    self._pending.result = "TIMEOUT"
                    self._pending.resolved = True
                    self._pending.event.set()
                    self._pending = None
                    return None
                if not self._pending.resolved:
                    return self._pending
            return None

    def has_pending(self) -> bool:
        return self.get_pending() is not None

    @staticmethod
    def is_confirmation_phrase(raw_input: str) -> Optional[str]:
        """
        Determines if a phrase is positive, negative, or not a confirmation phrase.
        Returns: 'CONFIRMED', 'REJECTED', or None.
        """
        raw = (raw_input or "").lower().strip()
        if not raw:
            return None

        # Clean string removing punctuation
        clean_text = re.sub(r'[^\w\s]', '', raw).strip()
        if not clean_text:
            return None

        # Direct phrase matches
        if clean_text in POSITIVE_KEYWORDS:
            return "CONFIRMED"
        if clean_text in NEGATIVE_KEYWORDS:
            return "REJECTED"

        # Check word-level match for short utterances (<= 4 words)
        words = set(clean_text.split())
        if len(words) <= 4:
            is_pos = any(kw in words or clean_text.startswith(kw + " ") or clean_text.endswith(" " + kw) for kw in POSITIVE_KEYWORDS)
            is_neg = any(kw in words or clean_text.startswith(kw + " ") or clean_text.endswith(" " + kw) for kw in NEGATIVE_KEYWORDS)
            if is_pos and not is_neg:
                return "CONFIRMED"
            elif is_neg and not is_pos:
                return "REJECTED"

        return None

    def resolve_with_answer(self, raw_input: str) -> Optional[str]:
        """
        Attempts to resolve the active pending confirmation using user input.
        Returns:
            "CONFIRMED" - if user confirmed
            "REJECTED"  - if user rejected
            None         - if input is not a recognized confirmation phrase
        """
        with self._lock:
            if not self._pending or self._pending.resolved or self._pending.is_expired:
                return None

            outcome = self.is_confirmation_phrase(raw_input)
            if not outcome:
                return None

            self._pending.result = outcome
            self._pending.resolved = True
            self._pending.event.set()
            try:
                from services.voice.listen import cancel_listening
                cancel_listening()
            except Exception:
                pass

            goal_id = self._pending.goal_id
            action_name = self._pending.action_name
            conf_id = self._pending.confirmation_id

            if outcome == "CONFIRMED":
                if goal_id and goal_id != "system":
                    if goal_id not in self._confirmed_actions:
                        self._confirmed_actions[goal_id] = set()
                    self._confirmed_actions[goal_id].add(action_name)
                    logger.debug(f"[ConfirmationManager] Action '{action_name}' marked as CONFIRMED for goal_id={goal_id}")

            logger.info(f"[CONFIRMATION] {outcome.lower()} action={action_name}")
            logger.debug(
                f"[ConfirmationManager] Pending confirmation id={conf_id} "
                f"resolved as {outcome} (input: {raw_input!r})"
            )
            resolved_outcome = outcome
            self._pending = None

            try:
                from core.event_bus import get_event_bus
                get_event_bus().publish("confirmation_resolved", {
                    "confirmation_id": conf_id,
                    "goal_id": goal_id,
                    "action": action_name,
                    "outcome": resolved_outcome
                })
            except Exception:
                pass

            return resolved_outcome

    def resolve_explicit(self, outcome: str, reason: str = "") -> Optional[str]:
        """Explicitly resolves active pending confirmation with outcome (e.g. CONFIRMED, REJECTED, CANCELLED)."""
        with self._lock:
            if not self._pending or self._pending.resolved:
                return None
            self._pending.result = outcome
            self._pending.resolved = True
            self._pending.event.set()
            try:
                from services.voice.listen import cancel_listening
                cancel_listening()
            except Exception:
                pass

            goal_id = self._pending.goal_id
            action_name = self._pending.action_name
            conf_id = self._pending.confirmation_id

            if outcome == "CONFIRMED":
                if goal_id and goal_id != "system":
                    if goal_id not in self._confirmed_actions:
                        self._confirmed_actions[goal_id] = set()
                    self._confirmed_actions[goal_id].add(action_name)
                    logger.debug(f"[ConfirmationManager] Action '{action_name}' marked as CONFIRMED for goal_id={goal_id}")

            logger.info(f"[CONFIRMATION] {outcome.lower()} action={action_name}")
            logger.debug(
                f"[ConfirmationManager] Pending confirmation id={conf_id} "
                f"explicitly resolved as {outcome}. Reason: {reason}"
            )
            self._pending = None

            try:
                from core.event_bus import get_event_bus
                get_event_bus().publish("confirmation_resolved", {
                    "confirmation_id": conf_id,
                    "goal_id": goal_id,
                    "action": action_name,
                    "outcome": outcome,
                    "reason": reason
                })
            except Exception:
                pass

            return outcome

    def clear(self, reason: str = "") -> None:
        """Clears active pending confirmation and confirmed actions cache."""
        with self._lock:
            self._confirmed_actions.clear()
            if self._pending:
                logger.info(f"[ConfirmationManager] Clearing pending confirmation id={self._pending.confirmation_id}. Reason: {reason}")
                if not self._pending.resolved:
                    self._pending.result = "CANCELLED"
                    self._pending.resolved = True
                    self._pending.event.set()
                self._pending = None


# Singleton instance
_confirmation_manager_instance: Optional[ConfirmationManager] = None
_confirmation_manager_lock = threading.Lock()


def get_confirmation_manager() -> ConfirmationManager:
    global _confirmation_manager_instance
    if _confirmation_manager_instance is None:
        with _confirmation_manager_lock:
            if _confirmation_manager_instance is None:
                _confirmation_manager_instance = ConfirmationManager()
    return _confirmation_manager_instance
