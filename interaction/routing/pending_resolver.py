"""
Pending Interaction Resolver for Sam / Buddy.
core/interaction/pending_interaction_resolver.py

Authoritative resolver for active multi-turn interactions (confirmations and clarifications)
prior to ordinary semantic classification.

Guarantees:
1. Pending confirmation ("Yes" / "No") is consumed deterministically:
   - "Yes" -> CONFIRMED -> CLARIFICATION (never CHAT, never new task).
   - "No"  -> REJECTED -> TASK_CONTROL (cancels operation, never sends message).
2. Explicit abandonment ("New request", "Start over", "Never mind"):
   - Clears active pending interaction and linkages via canonical lifecycle.
   - Emits PENDING_INTERACTION_ABANDONED.
   - Prevents stale slots (e.g., "New request" as WhatsApp contact).
3. One pending confirmation resolves at most once.
"""

from __future__ import annotations

import re
import threading
from typing import Optional, Dict, Any

from logs.logger import logger
from events.state import emit_event
from contracts.decision_routing import InteractionType, InteractionDecision


_ABANDON_PATTERNS = [
    re.compile(r"^\b(new\s+request|new\s+task|different\s+request|start\s+over|start\s+a\s+new\s+request|do\s+something\s+else)\b", re.IGNORECASE),
    re.compile(r"^\b(forget\s+it|never\s*mind|cancel\s+(?:that|this|the\s+request)?|abandon)\b", re.IGNORECASE),
]


class PendingInteractionResolver:
    """
    Deterministic resolver for active pending confirmations and clarifications.
    Enforces Priority 3 before ordinary Laya semantic classification.
    """

    def __init__(
        self,
        confirmation_manager: Optional[Any] = None,
        pending_manager: Optional[Any] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._conf_mgr = confirmation_manager
        self._pending_mgr = pending_manager

    def is_abandonment_phrase(self, text: str) -> bool:
        """Checks if text explicitly abandons the active interaction."""
        if not text:
            return False
        clean = text.strip().lower()
        return any(pat.search(clean) for pat in _ABANDON_PATTERNS)

    def resolve(
        self,
        text: str,
        session_id: str = "default_session",
        turn_id: str = "default_turn",
        session_context: Optional[Any] = None,
        active_task_id: Optional[str] = None,
        pending_interaction: Optional[Dict[str, Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[InteractionDecision]:
        """
        Attempts to resolve user utterance against active confirmation or pending interaction.
        Returns canonical InteractionDecision if resolved/handled, or None to proceed to Laya.
        """
        with self._lock:
            clean_text = (text or "").strip()
            if not clean_text:
                return None
            lower_clean = clean_text.lower()
            if (not session_id or session_id == "default_session") and session_context is not None:
                ctx_sid = getattr(session_context, "session_id", None)
                if ctx_sid:
                    session_id = ctx_sid

            # --------------------------------------------------------------
            # 1. Authoritative Pending Confirmation Check (ConfirmationManager)
            # --------------------------------------------------------------
            try:
                conf_mgr = self._conf_mgr
                if conf_mgr is None:
                    from interaction.pending.confirmation_manager import get_confirmation_manager
                    conf_mgr = get_confirmation_manager()
                pending_conf = conf_mgr.get_pending()

                if pending_conf and not pending_conf.resolved and not pending_conf.is_expired:
                    conf_id = pending_conf.confirmation_id
                    goal_id = pending_conf.goal_id
                    action_name = pending_conf.action_name

                    # Check for explicit abandonment of the pending confirmation
                    if self.is_abandonment_phrase(clean_text):
                        logger.info(
                            f"[PendingInteractionResolver] Abandoning confirmation id={conf_id} "
                            f"action={action_name} due to '{clean_text}'"
                        )
                        conf_mgr.resolve_with_answer("cancel")
                        emit_event("PENDING_INTERACTION_ABANDONED", {
                            "session_id": session_id,
                            "turn_id": turn_id,
                            "confirmation_id": conf_id,
                            "goal_id": goal_id,
                            "action": action_name,
                            "reason": "user_abandoned_confirmation",
                        })
                        if session_context:
                            session_context.pending_interaction = None
                        return None  # Let user utterance proceed freshly

                    # Check for affirmative or negative confirmation response
                    outcome = conf_mgr.is_confirmation_phrase(clean_text)
                    if outcome == "CONFIRMED":
                        # Phase V3-A.1 / V3-B Voice Approval Reliability:
                        # 1. Reject TTS echo or untrusted non-user sources (webpage/tool/assistant text!)
                        md = dict(metadata or {})
                        src_up = str(md.get("source") or "").upper().strip()
                        if md.get("is_tts_echo") is True or src_up in ("TTS", "TTS_ECHO"):
                            logger.warning("[PendingInteractionResolver] Blocked TTS echo from approving pending request.")
                            return InteractionDecision(
                                interaction_type=InteractionType.CLARIFICATION,
                                confidence=0.0,
                                normalized_text=clean_text,
                                original_text=text,
                                reason="tts_echo_cannot_approve",
                                session_id=session_id,
                                turn_id=turn_id,
                                active_task_id=active_task_id or goal_id,
                                metadata={"left_pending": True, **md},
                            )
                        if src_up in ("TOOL", "TOOL_OUTPUT", "WEB", "WEB_CONTENT", "DOCUMENT", "ASSISTANT", "UNTRUSTED", "SYSTEM"):
                            logger.warning(f"[PendingInteractionResolver] Blocked untrusted confirmation source={src_up!r}.")
                            return InteractionDecision(
                                interaction_type=InteractionType.CLARIFICATION,
                                confidence=0.0,
                                normalized_text=clean_text,
                                original_text=text,
                                reason="untrusted_source_cannot_approve",
                                session_id=session_id,
                                turn_id=turn_id,
                                active_task_id=active_task_id or goal_id,
                                metadata={"left_pending": True, "blocked_source": src_up, **md},
                            )

                        # 2. Reject missing OR low STT confidence on VOICE approvals (fail closed!)
                        stt_conf = md.get("stt_confidence")
                        if src_up == "VOICE" and stt_conf is None:
                            logger.warning("[PendingInteractionResolver] Missing STT confidence on VOICE confirmation; leaving pending.")
                            return InteractionDecision(
                                interaction_type=InteractionType.CLARIFICATION,
                                confidence=0.0,
                                normalized_text=clean_text,
                                original_text=text,
                                reason="missing_stt_confidence_voice_approval_left_pending",
                                session_id=session_id,
                                turn_id=turn_id,
                                active_task_id=active_task_id or goal_id,
                                metadata={"left_pending": True, "confirmation_id": conf_id, **md},
                            )
                        if stt_conf is not None:
                            try:
                                if float(stt_conf) < 0.70:
                                    logger.warning(
                                        f"[PendingInteractionResolver] Low STT confidence ({stt_conf}) on confirmation; leaving pending."
                                    )
                                    return InteractionDecision(
                                        interaction_type=InteractionType.CLARIFICATION,
                                        confidence=0.40,
                                        normalized_text=clean_text,
                                        original_text=text,
                                        reason="low_confidence_voice_approval_left_pending",
                                        session_id=session_id,
                                        turn_id=turn_id,
                                        active_task_id=active_task_id or goal_id,
                                        metadata={"left_pending": True, "confirmation_id": conf_id, **md},
                                    )
                            except (TypeError, ValueError):
                                return InteractionDecision(
                                    interaction_type=InteractionType.CLARIFICATION,
                                    confidence=0.0,
                                    normalized_text=clean_text,
                                    original_text=text,
                                    reason="invalid_stt_confidence_voice_approval_left_pending",
                                    session_id=session_id,
                                    turn_id=turn_id,
                                    active_task_id=active_task_id or goal_id,
                                    metadata={"left_pending": True, "confirmation_id": conf_id, **md},
                                )

                        # 2b. Reject stale confirmation revision mismatch
                        exp_rev = md.get("expected_revision")
                        cur_rev = int(getattr(pending_conf, "revision", 1) or 1)
                        if exp_rev is not None and int(exp_rev) != cur_rev:
                            return InteractionDecision(
                                interaction_type=InteractionType.CLARIFICATION,
                                confidence=0.0,
                                normalized_text=clean_text,
                                original_text=text,
                                reason="stale_approval_revision",
                                session_id=session_id,
                                turn_id=turn_id,
                                active_task_id=active_task_id or goal_id,
                                metadata={"left_pending": True, "expected_revision": exp_rev, "current_revision": cur_rev, **md},
                            )

                        # 3. Refuse ambiguous confirmation when MULTIPLE requests are pending across stores!
                        total_pending = 1
                        try:
                            from security.approval_manager import get_approval_manager
                            am_pend = list(get_approval_manager().list_pending_approvals(session_id=session_id) or [])
                            other_am = [
                                a for a in am_pend
                                if str(a.get("confirmation_id") or "") != str(conf_id)
                                and str(a.get("approval_id") or "") != str(getattr(pending_conf, "approval_id", "") or "")
                            ]
                            total_pending += len(other_am)
                        except Exception:
                            pass
                        try:
                            pm_inst = self._pending_mgr
                            if pm_inst is None:
                                from interaction.pending.pending_interaction import get_pending_interaction_manager
                                pm_inst = get_pending_interaction_manager()
                            active_pis = [
                                p for p in (pm_inst.get_all_active(session_id=session_id) if hasattr(pm_inst, "get_all_active") else [])
                                if not getattr(p, "resolved", False)
                                and str(getattr(p, "goal_id", "") or "") != str(goal_id)
                            ]
                            total_pending += len(active_pis)
                        except Exception:
                            pass

                        if total_pending > 1:
                            logger.info(
                                f"[PendingInteractionResolver] Ambiguous voice confirmation ('{clean_text}') with "
                                f"{total_pending} pending requests; leaving all pending."
                            )
                            return InteractionDecision(
                                interaction_type=InteractionType.CLARIFICATION,
                                confidence=0.50,
                                normalized_text=clean_text,
                                original_text=text,
                                reason="ambiguous_multiple_pending_requests",
                                session_id=session_id,
                                turn_id=turn_id,
                                active_task_id=active_task_id or goal_id,
                                metadata={
                                    "left_pending": True,
                                    "pending_count": total_pending,
                                    "clarification_message": (
                                        f"You have {total_pending} pending requests. "
                                        "Please specify which one or approve it from the floating dock."
                                    ),
                                    **md,
                                },
                            )

                        # Consume confirmation immediately (single unambiguous eligible request)
                        conf_mgr.resolve_with_answer(clean_text)
                        logger.info(
                            f"[PendingInteractionResolver] Confirmation id={conf_id} "
                            f"action={action_name} CONFIRMED by '{clean_text}'"
                        )
                        emit_event("PENDING_INTERACTION_RESOLVED", {
                            "session_id": session_id,
                            "turn_id": turn_id,
                            "confirmation_id": conf_id,
                            "goal_id": goal_id,
                            "action": action_name,
                            "status": "CONFIRMED",
                        })
                        decision = InteractionDecision(
                            interaction_type=InteractionType.CLARIFICATION,
                            confidence=0.99,
                            normalized_text=clean_text,
                            original_text=text,
                            reason="answers_active_pending_confirmation",
                            session_id=session_id,
                            turn_id=turn_id,
                            active_task_id=active_task_id or goal_id,
                            metadata={
                                "confirmation_resolved": "CONFIRMED",
                                "decision_source": "pending_interaction_resolver",
                                "action_name": action_name,
                                "goal_id": goal_id,
                                "confirmation_id": conf_id,
                                **(metadata or {}),
                            },
                        )
                        return decision

                    elif outcome == "REJECTED":
                        # Reject and cancel operation
                        conf_mgr.resolve_with_answer(clean_text)
                        logger.info(
                            f"[PendingInteractionResolver] Confirmation id={conf_id} "
                            f"action={action_name} REJECTED by '{clean_text}'"
                        )
                        emit_event("PENDING_INTERACTION_RESOLVED", {
                            "session_id": session_id,
                            "turn_id": turn_id,
                            "confirmation_id": conf_id,
                            "goal_id": goal_id,
                            "action": action_name,
                            "status": "REJECTED",
                        })
                        decision = InteractionDecision(
                            interaction_type=InteractionType.TASK_CONTROL,
                            confidence=0.99,
                            normalized_text=clean_text,
                            original_text=text,
                            reason="rejected_pending_confirmation",
                            session_id=session_id,
                            turn_id=turn_id,
                            active_task_id=active_task_id or goal_id,
                            metadata={
                                "confirmation_resolved": "REJECTED",
                                "decision_source": "pending_interaction_resolver",
                                "action_name": action_name,
                                "goal_id": goal_id,
                                "confirmation_id": conf_id,
                                **(metadata or {}),
                            },
                        )
                        return decision

            except Exception as ce:
                logger.debug(f"[PendingInteractionResolver] Confirmation check notice: {ce}")

            # --------------------------------------------------------------
            # 2. Authoritative Multi-Turn Interaction Check (PendingInteractionManager)
            # --------------------------------------------------------------
            active_pi = None
            try:
                pim = self._pending_mgr
                if pim is None:
                    from interaction.pending.pending_interaction import get_pending_interaction_manager
                    pim = get_pending_interaction_manager()
                active_pi = pim.get_active(session_id)
            except Exception:
                pass

            if not active_pi and pending_interaction:
                try:
                    from interaction.pending.pending_interaction import PendingInteraction
                    active_pi = PendingInteraction.from_dict(pending_interaction)
                except Exception:
                    pass

            if active_pi and not active_pi.is_expired and not active_pi.resolved:
                from interaction.pending.confirmation_manager import ConfirmationManager, CONFIRMATION_POSITIVE_TOKENS, CONFIRMATION_NEGATIVE_TOKENS
                is_conf_interaction = (
                    getattr(active_pi, "question_type", "") == "CONFIRMATION"
                    or getattr(active_pi, "waiting_for", "") in ("confirmation", "user_confirmation")
                    or "confirmation" in getattr(active_pi, "missing_slots", [])
                )

                # 2a. User explicitly abandons the pending clarification
                is_negative_conf = bool(
                    lower_clean in CONFIRMATION_NEGATIVE_TOKENS
                    or ConfirmationManager.is_confirmation_phrase(clean_text) == "REJECTED"
                )
                if self.is_abandonment_phrase(clean_text) or (is_conf_interaction and is_negative_conf):
                    cancel_reason = "rejected_pending_confirmation" if is_conf_interaction else "user_abandoned"
                    logger.info(
                        f"[PendingInteractionResolver] Abandoning pending interaction id={active_pi.interaction_id} "
                        f"goal_id={active_pi.goal_id} reason={cancel_reason} due to '{clean_text}'"
                    )
                    try:
                        if pim:
                            pim.cancel(
                                active_pi.goal_id,
                                session_id=session_id,
                                reason=cancel_reason,
                            )
                    except Exception:
                        pass

                    emit_event("PENDING_INTERACTION_ABANDONED", {
                        "session_id": session_id,
                        "turn_id": turn_id,
                        "interaction_id": active_pi.interaction_id,
                        "goal_id": active_pi.goal_id,
                        "task_id": active_pi.task_id,
                        "reason": cancel_reason,
                    })

                    if session_context:
                        session_context.pending_interaction = None

                    if is_conf_interaction:
                        return InteractionDecision(
                            interaction_type=InteractionType.TASK_CONTROL,
                            confidence=0.99,
                            normalized_text=clean_text,
                            original_text=text,
                            reason="rejected_pending_confirmation",
                            session_id=session_id,
                            turn_id=turn_id,
                            active_task_id=active_pi.task_id or active_task_id,
                            metadata={
                                "confirmation_resolved": "REJECTED",
                                "decision_source": "pending_interaction_resolver",
                                "action_name": getattr(active_pi, "action", "action"),
                                "goal_id": active_pi.goal_id,
                                **(metadata or {}),
                            },
                        )

                    return None  # Let user utterance proceed freshly

                # 2b. Strong new task command bypasses clarification
                if self._is_strong_new_task(lower_clean):
                    logger.info(
                        f"[PendingInteractionResolver] Strong new task '{clean_text}' overrides pending clarification"
                    )
                    return None

                _CONVERSATIONAL_FILLERS = frozenset({
                    "so", "um", "uh", "well", "hmm", "like", "ah", "er", "you know"
                })
                if lower_clean in _CONVERSATIONAL_FILLERS:
                    logger.info(
                        f"[PendingInteractionResolver] Conversational filler '{clean_text}' does not answer pending interaction id={active_pi.interaction_id}"
                    )
                    return InteractionDecision(
                        interaction_type=InteractionType.CLARIFICATION,
                        confidence=0.90,
                        normalized_text=clean_text,
                        original_text=text,
                        reason="conversational_filler_preserves_pending_interaction",
                        session_id=session_id,
                        turn_id=turn_id,
                        active_task_id=active_pi.task_id or active_task_id,
                        metadata={
                            "pending_interaction": active_pi.to_dict(),
                            "decision_source": "pending_interaction_resolver",
                            **(metadata or {}),
                        },
                    )

                # 2c. Utterance answers the pending interaction
                is_positive_conf = bool(
                    lower_clean in CONFIRMATION_POSITIVE_TOKENS
                    or ConfirmationManager.is_confirmation_phrase(clean_text) == "CONFIRMED"
                )
                res_status = "CONFIRMED" if (is_conf_interaction and is_positive_conf) else "ANSWERED"
                emit_event("PENDING_INTERACTION_RESOLVED", {
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "interaction_id": active_pi.interaction_id,
                    "goal_id": active_pi.goal_id,
                    "task_id": active_pi.task_id,
                    "status": res_status,
                })
                meta_updates = {
                    "pending_interaction": active_pi.to_dict(),
                    "decision_source": "pending_interaction_resolver",
                    **(metadata or {}),
                }
                if is_conf_interaction and is_positive_conf:
                    meta_updates["confirmation_resolved"] = "CONFIRMED"
                    meta_updates["confirmed"] = True
                    meta_updates["confirmation"] = True
                    meta_updates["action_name"] = getattr(active_pi, "action", "whatsapp_send")
                    meta_updates["goal_id"] = active_pi.goal_id

                decision = InteractionDecision(
                    interaction_type=InteractionType.CLARIFICATION,
                    confidence=0.98 if is_conf_interaction else 0.95,
                    normalized_text=clean_text,
                    original_text=text,
                    reason="answers_active_pending_confirmation" if is_conf_interaction else "answers_active_pending_interaction",
                    session_id=session_id,
                    turn_id=turn_id,
                    active_task_id=active_pi.task_id or active_task_id,
                    metadata=meta_updates,
                )
                return decision

            return None

    def _is_strong_new_task(self, text: str) -> bool:
        """Determines if text is an unambiguous command starting a brand new task."""
        from contracts.decision_routing import KNOWN_APP_NAMES
        m_app = re.match(r"^(?:open|launch|start|close)\s+([a-zA-Z0-9_\s]+)$", text)
        if m_app and m_app.group(1).strip() in KNOWN_APP_NAMES:
            return True
        if re.match(r"^(?:play|listen\s+to)\s+(?:music|spotify|song|\w+)", text):
            return True
        if re.match(r"^(?:send\s+(?:a\s+)?message|send\s+whatsapp|message\s+\w+)", text):
            return True
        return False


_pending_interaction_resolver_instance: Optional[PendingInteractionResolver] = None
_resolver_lock = threading.Lock()


def get_pending_interaction_resolver() -> PendingInteractionResolver:
    """Returns the process-wide PendingInteractionResolver singleton."""
    global _pending_interaction_resolver_instance
    with _resolver_lock:
        if _pending_interaction_resolver_instance is None:
            _pending_interaction_resolver_instance = PendingInteractionResolver()
        return _pending_interaction_resolver_instance


def reset_pending_interaction_resolver() -> None:
    """Resets the singleton instance."""
    global _pending_interaction_resolver_instance
    with _resolver_lock:
        _pending_interaction_resolver_instance = None
