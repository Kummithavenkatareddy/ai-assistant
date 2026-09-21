"""
Centralized Pending Interaction Manager for Sam.

Tracks and manages multi-turn conversational interactions (e.g., clarification questions,
missing slot prompts) so that user follow-ups cleanly resume the active Goal rather than
being ingested as detached, conflicting tasks.
"""

import re
import time
import threading
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Tuple

from logs.logger import logger


@dataclass
class PendingInteraction:
    goal_id: str
    task_id: Optional[str] = None
    request_id: Optional[str] = None
    original_request: str = ""
    question: str = ""
    missing_slots: List[str] = field(default_factory=list)
    known_entities: Dict[str, Any] = field(default_factory=dict)
    action: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    expires_at: float = field(default_factory=lambda: time.time() + 300.0)
    status: str = "WAITING_FOR_USER"
    resolved: bool = False

    @property
    def is_expired(self) -> bool:
        return time.time() > self.expires_at


class PendingInteractionManager:
    """Thread-safe singleton managing conversational clarification states."""

    _instance: Optional["PendingInteractionManager"] = None
    _class_lock = threading.Lock()

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: Optional[PendingInteraction] = None

    @classmethod
    def get_instance(cls) -> "PendingInteractionManager":
        with cls._class_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def register(self, interaction: PendingInteraction) -> None:
        """Registers a new pending clarification interaction."""
        with self._lock:
            self._pending = interaction
            logger.info(
                f"[PendingInteraction] Registered for goal_id={interaction.goal_id} "
                f"missing_slots={interaction.missing_slots} question={interaction.question!r}"
            )

    def get_active(self) -> Optional[PendingInteraction]:
        """Returns the active pending interaction if present and not expired."""
        with self._lock:
            if self._pending is None:
                return None
            if self._pending.is_expired or self._pending.resolved:
                logger.debug(f"[PendingInteraction] Active interaction for goal_id={self._pending.goal_id} is expired or resolved.")
                self._pending = None
                return None
            return self._pending

    def resolve(self, goal_id: str) -> None:
        """Marks the pending interaction for goal_id as resolved."""
        with self._lock:
            if self._pending and self._pending.goal_id == goal_id:
                self._pending.resolved = True
                self._pending.status = "RESOLVED"
                logger.info(f"[PendingInteraction] Resolved interaction for goal_id={goal_id}.")
                self._pending = None

    def cancel(self, goal_id: str) -> None:
        """Cancels the pending interaction for goal_id."""
        with self._lock:
            if self._pending and self._pending.goal_id == goal_id:
                self._pending.resolved = True
                self._pending.status = "CANCELLED"
                logger.info(f"[PendingInteraction] Cancelled interaction for goal_id={goal_id}.")
                self._pending = None

    def clear(self) -> None:
        """Clears any pending interaction."""
        with self._lock:
            self._pending = None

    def try_resolve_follow_up(self, input_text: str) -> Tuple[bool, Optional[PendingInteraction], Dict[str, Any]]:
        """
        Attempts to resolve an active pending interaction with the user's input.
        Returns:
            (is_follow_up, pending_interaction, filled_slots)
        """
        pending = self.get_active()
        if not pending:
            return False, None, {}

        clean = input_text.strip()
        lower = clean.lower()

        # Cancellation check: user wants to abandon the pending interaction
        if lower in ("cancel", "abort", "never mind", "stop", "forget it", "no"):
            self.cancel(pending.goal_id)
            return False, None, {}

        # Independent command heuristics:
        # If the input is clearly a standard system action, do not absorb it as clarification
        independent_prefixes = ("open ", "launch ", "start ", "run ", "search ", "browse ", "go to ")
        # But allow "open <app>" if the question asked for a platform (though normally user says "on whatsapp")
        if any(lower.startswith(p) for p in independent_prefixes):
            # Check if this could be an answer to platform slot
            if "platform" in pending.missing_slots:
                # e.g., "open whatsapp" can mean whatsapp
                pass
            else:
                logger.info(f"[PendingInteraction] Input '{clean}' matches independent command prefix. Not absorbing as clarification.")
                return False, None, {}

        # Semantic slot extraction
        filled: Dict[str, Any] = {}

        # 1. Platform slot
        if "platform" in pending.missing_slots:
            platforms = {
                "whatsapp": "whatsapp",
                "slack": "slack",
                "teams": "teams",
                "telegram": "telegram",
                "sms": "sms",
                "email": "email",
                "gmail": "email"
            }
            for kw, plat in platforms.items():
                if kw in lower:
                    filled["platform"] = plat
                    break

        # 2. Message slot
        if "message" in pending.missing_slots:
            msg = None
            # Patterns like "saying that <msg>", "saying <msg>", "tell them <msg>", "message <msg>", "text <msg>"
            patterns = [
                r"(?:saying\s+that|saying|tell\s+him|tell\s+her|tell\s+them|message|text)\s+(.+)$",
                r"(?:that|to\s+say)\s+(.+)$",
            ]
            for pat in patterns:
                m = re.search(pat, clean, re.IGNORECASE)
                if m:
                    msg = m.group(1).strip()
                    break

            if not msg:
                # If only message is missing and user provided text without keyword prefixes
                if len(pending.missing_slots) == 1 and "message" in pending.missing_slots:
                    msg = clean
                elif "platform" in filled:
                    # Strip out platform reference
                    remaining = re.sub(r"(?:on|via|through|using)\s+whatsapp", "", clean, flags=re.IGNORECASE).strip()
                    remaining = re.sub(r"^whatsapp\s*", "", remaining, flags=re.IGNORECASE).strip()
                    if remaining:
                        msg = remaining

            if msg:
                # Strip leading/trailing quotes
                msg = msg.strip("\"'").strip()
                filled["message"] = msg

        # 3. Contact slot
        if "contact" in pending.missing_slots:
            m = re.search(r"(?:to|contact)\s+([A-Za-z0-9_\s]+)", clean, re.IGNORECASE)
            if m:
                filled["contact"] = m.group(1).strip()

        # If any slot was filled or the interaction only had 1 missing slot and input is non-empty
        if filled:
            logger.info(
                f"[PendingInteraction] Successfully extracted slots for goal_id={pending.goal_id}: "
                f"filled={filled} from input={clean!r}"
            )
            return True, pending, filled

        # If user simply replied with a single word (e.g. "whatsapp" or "i'm late")
        if len(pending.missing_slots) == 1:
            slot_name = pending.missing_slots[0]
            filled[slot_name] = clean
            logger.info(
                f"[PendingInteraction] Mapped single input to missing slot '{slot_name}' for goal_id={pending.goal_id}: {clean!r}"
            )
            return True, pending, filled

        return False, None, {}


def get_pending_interaction_manager() -> PendingInteractionManager:
    return PendingInteractionManager.get_instance()
