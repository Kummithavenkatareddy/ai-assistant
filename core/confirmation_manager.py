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
    "yes please", "yes do it", "sounds good", "please do", "looks good",
    "send it", "okay fine", "ok fine", "fine", "alright", "all right",
    "i'll do it", "ill do it", "sure thing", "yes confirm", "yeah confirm",
    "yes please confirm", "please confirm", "confirm yes", "confirm it",
    "confirm that", "yes send", "yes send it", "yes go ahead", "yes proceed",
    "yeah go ahead", "yep confirm", "sure confirm", "yes please do", "send"
)

NEGATIVE_KEYWORDS = (
    "no", "nope", "cancel", "stop", "don't", "dont",
    "reject", "never mind", "nevermind", "abort", "dismiss", "no thanks",
    "forget it", "cancel that", "cancel send", "don't send", "dont send",
    "do not send", "no cancel"
)

CONFIRMATION_POSITIVE_TOKENS = frozenset(POSITIVE_KEYWORDS)
CONFIRMATION_NEGATIVE_TOKENS = frozenset(NEGATIVE_KEYWORDS)
CONFIRMATION_TOKENS = CONFIRMATION_POSITIVE_TOKENS | CONFIRMATION_NEGATIVE_TOKENS


def is_confirmation_token(text: str) -> bool:
    """Returns True if the text is purely a confirmation or rejection keyword/token."""
    if not text:
        return False
    clean = re.sub(r'[^\w\s]', '', text).strip().lower()
    if clean in CONFIRMATION_TOKENS:
        return True
    return ConfirmationManager.is_confirmation_phrase(text) is not None


@dataclass
class PendingConfirmation:
    confirmation_id: str
    goal_id: str
    action_name: str
    prompt_text: str
    parameters: Dict[str, Any]
    approval_id: Optional[str] = None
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
        self._lock = threading.RLock()
        self._pending: Optional[PendingConfirmation] = None
        self._confirmed_actions: Dict[str, Dict[str, Dict[str, Any]]] = {}  # goal_id -> {action_name: approved_parameters}

    def mark_confirmed(
        self,
        goal_id: str,
        action_name: str,
        parameters: Optional[Dict[str, Any]] = None,
        approval_id: Optional[str] = None,
    ) -> None:
        """Records that an action has been explicitly confirmed by user for this goal with approved parameters."""
        if not goal_id or goal_id == "system":
            return
        with self._lock:
            if goal_id not in self._confirmed_actions:
                self._confirmed_actions[goal_id] = {}
            params_copy = dict(parameters) if isinstance(parameters, dict) else {}
            self._confirmed_actions[goal_id][action_name] = params_copy
            logger.info(f"[ConfirmationManager] Action '{action_name}' marked as CONFIRMED for goal_id={goal_id} params={params_copy}")

            # Authoritative ApprovalManager bridge: ensure persistent trusted_approvals record
            try:
                from security.approval_manager import get_approval_manager
                mgr = get_approval_manager()
                clean_params = {k: v for k, v in params_copy.items() if not str(k).startswith("_")}
                
                target_approval_id = approval_id
                if not target_approval_id and self._pending and self._pending.goal_id == goal_id and self._pending.action_name == action_name:
                    target_approval_id = self._pending.approval_id

                if target_approval_id:
                    self._confirmed_actions[goal_id][action_name]["_approval_id"] = target_approval_id
                    rec = mgr.get_approval(target_approval_id)
                    if rec and rec.get("status") == "PENDING":
                        mgr.record_human_decision(
                            approval_id=target_approval_id,
                            decision="APPROVED",
                            user_id="local_user",
                            approved_arguments=clean_params,
                        )
                else:
                    eff_op = action_name.split(".", 1)[1] if "." in action_name else action_name
                    eff_res = str(clean_params.get("path") or clean_params.get("file_path") or action_name)
                    appr_id = mgr.create_approval_request(
                        task_id=goal_id,
                        session_id="default_session",
                        turn_id="turn_0",
                        agent_identity="ConfirmationManager",
                        tool_name=action_name,
                        operation=eff_op,
                        canonical_resource_id=eff_res,
                        arguments=clean_params,
                        human_preview_text=f"Confirmed action '{action_name}' for goal '{goal_id}'",
                        ttl_seconds=300.0,
                    )
                    mgr.record_human_decision(
                        approval_id=appr_id,
                        decision="APPROVED",
                        user_id="local_user",
                        approved_arguments=clean_params,
                    )
                    self._confirmed_actions[goal_id][action_name]["_approval_id"] = appr_id
            except Exception as exc:
                logger.debug(f"[ConfirmationManager] ApprovalManager bridge on mark_confirmed: {exc}")

    def get_approval_id(self, goal_id: str, action_name: str) -> Optional[str]:
        """Returns the trusted approval_id for a confirmed action if available."""
        with self._lock:
            actions = self._confirmed_actions.get(goal_id, {})
            params = actions.get(action_name)
            if params and isinstance(params, dict):
                return params.get("_approval_id")
            return None

    def is_action_confirmed(self, goal_id: str, action_name: str, current_params: Optional[Dict[str, Any]] = None) -> bool:
        """
        Checks if an action has already been confirmed by user for this goal.
        Authoritatively verifies that a valid APPROVED record exists in ApprovalManager for the current process instance.
        If current_params is provided, verifies that business parameters (contact, message, etc.)
        have not changed from what was confirmed.
        """
        if not goal_id or goal_id == "system":
            return False
        with self._lock:
            actions = self._confirmed_actions.get(goal_id, {})
            if action_name not in actions:
                return False

            appr_id = actions[action_name].get("_approval_id")
            if not appr_id:
                logger.warning(f"[ConfirmationManager] No _approval_id bound for confirmed action '{action_name}'.")
                return False

            # Verify in ApprovalManager
            try:
                from security.approval_manager import get_approval_manager
                mgr = get_approval_manager()
                appr_rec = mgr.get_approval(appr_id)
                if not appr_rec:
                    logger.warning(f"[ConfirmationManager] Approval '{appr_id}' not found in ApprovalManager.")
                    return False
                if appr_rec.get("status") not in ("APPROVED", "CLAIMED", "CONSUMED"):
                    logger.warning(
                        f"[ConfirmationManager] Approval '{appr_id}' has non-approved status '{appr_rec.get('status')}'."
                    )
                    return False
                if appr_rec.get("process_instance_id") and appr_rec["process_instance_id"] != mgr.process_instance_id:
                    logger.warning(
                        f"[ConfirmationManager] Approval '{appr_id}' belongs to dead process instance "
                        f"'{appr_rec.get('process_instance_id')}' (current is '{mgr.process_instance_id}')."
                    )
                    return False
                if appr_rec.get("expires_at_utc", 0) < time.time() and appr_rec.get("status") == "APPROVED":
                    logger.warning(f"[ConfirmationManager] Approval '{appr_id}' has expired.")
                    return False
            except Exception as exc:
                logger.warning(f"[ConfirmationManager] Error verifying approval in ApprovalManager: {exc}")
                return False

            if current_params is not None and isinstance(current_params, dict):
                approved_params = actions[action_name]
                if approved_params:
                    # Verify contact/recipient
                    curr_c = str(current_params.get("contact") or current_params.get("contact_name") or current_params.get("recipient") or "").strip().lower()
                    appr_c = str(approved_params.get("contact") or approved_params.get("contact_name") or approved_params.get("recipient") or "").strip().lower()
                    if curr_c and appr_c and curr_c != appr_c:
                        logger.warning(
                            f"[ConfirmationManager] Recipient mismatch for '{action_name}': approved='{appr_c}', current='{curr_c}'. "
                            f"Fresh confirmation required."
                        )
                        return False
                    # Verify message
                    curr_m = str(current_params.get("message") or current_params.get("text") or "").strip()
                    appr_m = str(approved_params.get("message") or approved_params.get("text") or "").strip()
                    if curr_m and appr_m and curr_m != appr_m:
                        logger.warning(
                            f"[ConfirmationManager] Message text mismatch for '{action_name}'. "
                            f"Fresh confirmation required."
                        )
                        return False
            return True

    def consume_confirmed(self, goal_id: str, action_name: str) -> bool:
        """Consumes a confirmed action so it cannot be reused."""
        if not goal_id or goal_id == "system":
            return False
        with self._lock:
            actions = self._confirmed_actions.get(goal_id, {})
            if action_name in actions:
                del actions[action_name]
                return True
            return False

    def register_confirmation(
        self,
        goal_id: str,
        action_name: str,
        prompt_text: str,
        parameters: Dict[str, Any],
        timeout: float = 300.0,
        existing_approval_id: Optional[str] = None,
        session_id: str = "default_session",
        parent_task_id: str = "",
        step_id: str = "",
        plan_id: str = "",
        plan_version: str = "",
        attempt_id: str = "",
        risk_level: str = "CONFIRMATION_REQUIRED",
    ) -> PendingConfirmation:
        """Registers a pending confirmation for an active goal, linking an authoritative ApprovalManager record."""
        with self._lock:
            if (
                self._pending
                and not self._pending.resolved
                and not self._pending.is_expired
                and self._pending.goal_id == goal_id
                and self._pending.action_name == action_name
                and (not existing_approval_id or self._pending.approval_id == existing_approval_id)
            ):
                return self._pending

            if self._pending and not self._pending.resolved and not self._pending.is_expired:
                logger.warning(
                    f"[ConfirmationManager] Overwriting unresolved confirmation "
                    f"id={self._pending.confirmation_id} with new confirmation for goal_id={goal_id}."
                )
                self._pending.result = "CANCELLED"
                self._pending.resolved = True
                self._pending.event.set()

            # Reuse existing durable PENDING approval if provided, else create in ApprovalManager
            appr_id = existing_approval_id
            if not appr_id:
                try:
                    from security.approval_manager import get_approval_manager
                    mgr = get_approval_manager()
                    eff_op = action_name.split(".", 1)[1] if "." in action_name else action_name
                    clean_params = {k: v for k, v in parameters.items() if not str(k).startswith("_")}
                    eff_res = str(clean_params.get("path") or clean_params.get("file_path") or action_name)
                    appr_id = mgr.create_pending_approval(
                        task_id=goal_id,
                        session_id=session_id or "default_session",
                        turn_id="turn_0",
                        agent_identity="ConfirmationManager",
                        tool_name=action_name,
                        operation=eff_op,
                        canonical_resource_id=eff_res,
                        arguments=clean_params,
                        human_preview_text=prompt_text,
                        risk_level=risk_level or "CONFIRMATION_REQUIRED",
                        ttl_seconds=timeout,
                        parent_task_id=parent_task_id,
                        step_id=step_id,
                        plan_id=plan_id,
                        plan_version=plan_version,
                        attempt_id=attempt_id,
                    )
                except Exception as e:
                    logger.warning(f"[ConfirmationManager] Could not create pending approval in ApprovalManager: {e}")

            conf_id = str(uuid.uuid4())[:8]
            pending = PendingConfirmation(
                confirmation_id=conf_id,
                goal_id=goal_id,
                action_name=action_name,
                prompt_text=prompt_text,
                parameters=parameters,
                approval_id=appr_id,
                timeout=timeout
            )
            self._pending = pending
            logger.info(f"[CONFIRMATION] required action={action_name} prompt={prompt_text!r} approval_id={appr_id}")
            try:
                from core.user_event_stream import emit_user_event
                emit_user_event("CONFIRMATION_REQUIRED", prompt_text, {
                    "confirmation_id": conf_id,
                    "action": action_name,
                    "approval_id": appr_id,
                    "goal_id": goal_id,
                    "parent_task_id": parent_task_id,
                    "step_id": step_id,
                    "plan_id": plan_id,
                    "plan_version": plan_version,
                    "risk_level": risk_level,
                    "arguments": {k: v for k, v in (parameters or {}).items() if not str(k).startswith("_")},
                })
            except Exception:
                pass
            logger.debug(
                f"[ConfirmationManager] Registered pending confirmation id={conf_id} approval_id={appr_id} "
                f"for goal_id={goal_id} action={action_name} prompt={prompt_text!r}"
            )
            try:
                from core.event_bus import get_event_bus
                from core.events import emit_event
                payload = {
                    "confirmation_id": conf_id,
                    "approval_id": appr_id,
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

        # Check regex match for compound affirmations / cancellations (<= 6 words)
        words_list = clean_text.split()
        if len(words_list) <= 6:
            if re.match(r"^(?:yes|yeah|yep|sure|ok|okay|fine|alright|correct|affirmative)?\s*(?:confirm|proceed|go ahead|send it|send|do it|please)\b", clean_text):
                return "CONFIRMED"
            if re.match(r"^(?:no|nope|cancel|stop|dont|don't|abort|dismiss)\b", clean_text):
                return "REJECTED"

        # Check word-level match for short utterances (<= 4 words)
        words = set(words_list)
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
            target_appr_id = getattr(self._pending, "approval_id", None)

            if outcome == "CONFIRMED":
                self.mark_confirmed(
                    goal_id,
                    action_name,
                    getattr(self._pending, "parameters", {}),
                    approval_id=target_appr_id,
                )
            elif outcome == "REJECTED" and target_appr_id:
                try:
                    from security.approval_manager import get_approval_manager
                    get_approval_manager().record_human_decision(
                        approval_id=target_appr_id,
                        decision="REJECTED",
                        user_id="voice_user",
                    )
                except Exception:
                    pass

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

    def resolve_explicit(self, outcome: str, reason: str = "", approval_id: Optional[str] = None) -> Optional[str]:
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
            target_appr_id = approval_id or getattr(self._pending, "approval_id", None)

            if outcome == "CONFIRMED":
                self.mark_confirmed(
                    goal_id,
                    action_name,
                    getattr(self._pending, "parameters", {}),
                    approval_id=target_appr_id,
                )
            elif outcome == "REJECTED" and target_appr_id:
                try:
                    from security.approval_manager import get_approval_manager
                    get_approval_manager().record_human_decision(
                        approval_id=target_appr_id,
                        decision="REJECTED",
                        user_id="explicit_user",
                    )
                except Exception:
                    pass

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


def reset_confirmation_manager(manager: Optional[ConfirmationManager] = None) -> None:
    """Resets or replaces the process-wide ConfirmationManager singleton."""
    global _confirmation_manager_instance
    with _confirmation_manager_lock:
        _confirmation_manager_instance = manager


def resolve_confirmation(confirmed: bool, data: Optional[Dict[str, Any]] = None) -> bool:
    """
    Authoritatively resolves an active pending confirmation, unblocks ConfirmationManager,
    updates PendingInteraction, and resumes or cancels the ExecutiveAgent goal.
    """
    try:
        from core.pending_interaction import get_pending_interaction_manager
        from core.executive_agent import get_executive_agent
        from security.approval_manager import get_approval_manager

        cm = get_confirmation_manager()
        pending_conf = cm.get_pending()
        outcome = "CONFIRMED" if confirmed else "REJECTED"

        if not pending_conf:
            logger.warning("[ConfirmationManager] resolve_confirmation called with no pending confirmation.")
            return False

        target_goal_id = pending_conf.goal_id
        target_action = pending_conf.action_name
        target_appr_id = getattr(pending_conf, "approval_id", None)

        # Update ApprovalManager if approval_id is bound
        if target_appr_id:
            try:
                am = get_approval_manager()
                decision = "APPROVED" if confirmed else "REJECTED"
                am.record_human_decision(
                    approval_id=target_appr_id,
                    decision=decision,
                    user_id="local_user",
                    approved_arguments=getattr(pending_conf, "parameters", {}) if confirmed else None,
                )
            except Exception as e:
                logger.debug(f"[ConfirmationManager] record_human_decision on resolve_confirmation: {e}")

        # Resolve ConfirmationManager
        cm.resolve_explicit(outcome, reason=f"RESOLVE_{outcome}", approval_id=target_appr_id)

        # Resolve PendingInteraction and resume/cancel ExecutiveAgent goal
        pim = get_pending_interaction_manager()
        pi = pim.get_active()
        if not pi and target_goal_id:
            pi = pim.get_by_task_id(target_goal_id)

        if confirmed:
            if pi:
                pi.resolved = True
                pi.status = "CONFIRMED"
            if target_goal_id:
                pim.resolve(goal_id=target_goal_id)
            if target_goal_id:
                try:
                    agent = get_executive_agent()
                    approval_id = cm.get_approval_id(target_goal_id, target_action)
                    agent.resume_goal_with_clarification(
                        goal_id=target_goal_id,
                        filled_slots={"confirmation": "confirmed", "_approval_id": approval_id},
                        follow_up_text="yes",
                    )
                    logger.info(f"[ConfirmationManager] Resumed goal={target_goal_id} for approved action={target_action}.")
                except Exception as ea_exc:
                    logger.error(f"[ConfirmationManager] Error resuming goal on confirmation: {ea_exc}", exc_info=True)
        else:
            if pi:
                pi.resolved = True
                pi.status = "CANCELLED"
            if target_goal_id:
                pim.cancel(goal_id=target_goal_id, reason="User rejected action in confirmation")
            if target_goal_id:
                try:
                    agent = get_executive_agent()
                    if hasattr(agent, "cancel_active_goal"):
                        agent.cancel_active_goal(reason="User rejected action in confirmation")
                    elif target_goal_id in getattr(agent, "goals", {}):
                        agent.goals[target_goal_id].status = "CANCELLED"
                    logger.info(f"[ConfirmationManager] Cancelled goal={target_goal_id} on rejection.")
                except Exception as ea_exc:
                    logger.error(f"[ConfirmationManager] Error cancelling goal on rejection: {ea_exc}", exc_info=True)
        return True
    except Exception as exc:
        logger.error(f"[ConfirmationManager] Error in resolve_confirmation: {exc}", exc_info=True)
        return False
