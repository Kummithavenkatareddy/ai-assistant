"""
Authoritative Task Ownership Resolver for Sam.

Implements the formal semantic task-context resolution layer:
1. Level 1: Strong explicit new command detection (deterministic override).
2. Level 2: Structured slot matching with typed validators (DATE, TIME, LOCATION, CONTACT, etc.).
3. Level 3: Semantic relationship & compact task-context matching (vector / semantic similarity).
4. Level 4: Multi-task candidate arbitration and clarification policy.
5. Observability: Structured logging for all ownership decisions.
"""

import re
import time
from enum import Enum
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, List, Dict, Any, Tuple, Union

from logs.logger import logger
from core.slot_types import SlotType, SlotValidator
from core.task_context_index import get_task_context_index


class OwnershipDecision(str, Enum):
    CONTINUE_TASK = "CONTINUE_TASK"
    NEW_TASK = "NEW_TASK"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"
    CANCEL_TASK = "CANCEL_TASK"
    TASK_CONTROL = "TASK_CONTROL"
    NO_MATCH = "NO_MATCH"


@dataclass
class OwnershipResolutionResult:
    """Structured outcome of a task ownership evaluation."""
    decision: OwnershipDecision
    target_task_id: Optional[str] = None
    target_goal_id: Optional[str] = None
    filled_slots: Dict[str, Any] = field(default_factory=dict)
    matched_slot: Optional[str] = None
    slot_type: Optional[str] = None
    extracted_value: Any = None
    confidence: float = 0.0
    evidence_score: float = 0.0
    candidate_task_ids: List[str] = field(default_factory=list)
    reason: str = ""
    clarification_question: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision": self.decision.value,
            "target_task_id": self.target_task_id,
            "target_goal_id": self.target_goal_id,
            "filled_slots": dict(self.filled_slots),
            "matched_slot": self.matched_slot,
            "slot_type": self.slot_type,
            "extracted_value": self.extracted_value,
            "confidence": self.confidence,
            "evidence_score": self.evidence_score,
            "candidate_task_ids": list(self.candidate_task_ids),
            "reason": self.reason,
            "clarification_question": self.clarification_question,
        }


class TaskOwnershipResolver:
    """
    Evaluates incoming user utterances against active task contexts
    to authoritatively determine task ownership.
    """

    def __init__(self) -> None:
        self.index = get_task_context_index()

    @staticmethod
    def _is_explicit_continue_phrase(text: str) -> bool:
        """Detects explicit continuation directives like 'keep going', 'continue', 'next step'."""
        clean = (text or "").strip().lower().rstrip(".,!?…")
        return bool(
            re.fullmatch(
                r"(?:keep\s+going|go\s+on|carry\s+on|next\s+step|continue(?:\s+(?:that|this|the)\s+task|\s+to\s+the\s+next\s+step)?|proceed(?:\s+to\s+the\s+next\s+step)?|resume(?:\s+(?:that|this|the)\s+task)?)",
                clean,
            )
        )

    @staticmethod
    def _is_continuation_fragment(text: str) -> bool:
        """
        Determines whether the input is a discourse continuation fragment without a standalone command.
        Examples: 'and', 'then', 'also', 'and then', 'and also', 'plus', 'next', 'after that', 'and uh'.
        Does NOT match actionable sentences like 'and play music' or 'then open Chrome'.
        """
        clean = text.strip().lower().rstrip(".,!?…")
        if not clean:
            return False

        connectives = {
            "and", "then", "and then", "also", "and also", "plus",
            "next", "after that", "as well", "and uh", "and um",
            "then uh", "then um", "also uh", "also um", "so", "so uh"
        }
        if clean in connectives:
            return True

        # Connective followed only by articles / fillers (e.g., "and the", "and a", "and uh...")
        if re.match(r"^(?:and|then|also|plus|so)\s+(?:the|a|an|uh|um|er|well)$", clean):
            return True

        return False

    def resolve_ownership(
        self,
        input_text: str,
        active_candidates: List[Any],
        session_id: str = "default_session",
        base_date: Optional[datetime] = None,
        metadata: Optional[Dict[str, Any]] = None
    ) -> OwnershipResolutionResult:
        """
        Authoritative entry point for resolving task ownership.
        
        Args:
            input_text: Raw or clean user utterance.
            active_candidates: List of active TaskContext, PendingInteraction, or Goal objects.
            session_id: Current conversation session ID.
            base_date: Optional reference datetime for date resolution (default datetime.now()).
            metadata: Additional turn metadata.
            
        Returns:
            OwnershipResolutionResult
        """
        if not input_text or not input_text.strip():
            return OwnershipResolutionResult(
                decision=OwnershipDecision.NO_MATCH,
                reason="EMPTY_INPUT"
            )

        clean = input_text.strip()
        lower = clean.lower().rstrip(".!?")

        # ------------------------------------------------------------------
        # HARD SAFETY OVERRIDE 1: Immediate Cancellation Check
        # ------------------------------------------------------------------
        if lower in ("cancel", "abort", "never mind", "stop", "forget it", "no", "exit", "quit", "cancel that"):
            target_gid = None
            target_tid = None
            if active_candidates:
                target_gid = getattr(active_candidates[0], "goal_id", None)
                target_tid = getattr(active_candidates[0], "task_id", None)
            logger.info(f"[TaskOwnership] input={clean!r} decision=CANCEL_TASK (reason=USER_EXPLICIT_CANCEL)")
            return OwnershipResolutionResult(
                decision=OwnershipDecision.CANCEL_TASK,
                target_goal_id=target_gid,
                target_task_id=target_tid,
                reason="USER_EXPLICIT_CANCEL"
            )

        # ------------------------------------------------------------------
        # LEVEL 1: Explicit Strong New Command Check
        # ------------------------------------------------------------------
        # Strong executable commands (e.g. "Open Spotify", "Launch Chrome", "Send Rahul a message")
        # must NEVER be absorbed into an active task by vector similarity.
        from orchestration.orchestrator import get_orchestrator
        orchestrator = get_orchestrator()
        is_cmd, cmd_reason, _ = orchestrator.is_new_command(clean)

        if is_cmd:
            is_generic_chat = (cmd_reason == "FAST_ROUTER_CHAT_QUERY")
            has_pending_input = any(
                getattr(c, "status", "") == "WAITING_FOR_USER"
                or getattr(c, "waiting_for", None)
                or getattr(c, "missing_slots", None)
                for c in active_candidates
            )
            if not (is_generic_chat and has_pending_input):
                cand_ids = [getattr(c, "task_id", getattr(c, "goal_id", "unknown")) for c in active_candidates]
                logger.info(
                    f"[TaskOwnership] input={clean!r} candidates={cand_ids} explicit_new_command=True "
                    f"reason={cmd_reason} decision=NEW_TASK"
                )
                return OwnershipResolutionResult(
                    decision=OwnershipDecision.NEW_TASK,
                    candidate_task_ids=cand_ids,
                    confidence=1.0,
                    reason=f"EXPLICIT_NEW_COMMAND_{cmd_reason}"
                )

        # Filter active candidates: must not be expired, resolved, or in terminal state
        valid_candidates = []
        for cand in active_candidates:
            if getattr(cand, "is_expired", False) or getattr(cand, "resolved", False):
                continue
            status = getattr(cand, "status", "") or getattr(cand, "current_state", "")
            if status in ("RESOLVED", "CANCELLED", "COMPLETED", "SUCCEEDED", "FAILED", "SESSION_ENDED", "EXPIRED"):
                continue
            cand_session = getattr(cand, "session_id", "default_session")
            if session_id and cand_session and cand_session != session_id:
                continue
            valid_candidates.append(cand)

        if not valid_candidates:
            logger.info(f"[TaskOwnership] input={clean!r} no active valid candidates. decision=NO_MATCH")
            return OwnershipResolutionResult(
                decision=OwnershipDecision.NO_MATCH,
                reason="NO_ACTIVE_VALID_CANDIDATES"
            )

        if self._is_explicit_continue_phrase(clean):
            # Never treat a bare continuation phrase ("Continue.") as supplying a
            # missing slot answer or bypassing a confirmation/approval gate.
            def _is_waiting_candidate(cand: Any) -> bool:
                c_status = (getattr(cand, "status", "") or getattr(cand, "current_state", "") or "").upper()
                return bool(
                    getattr(cand, "waiting_for", None)
                    or getattr(cand, "missing_slots", None)
                    or c_status in (
                        "WAITING_FOR_USER",
                        "WAITING_FOR_CONTACT_SELECTION",
                        "WAITING_FOR_CONFIRMATION",
                        "WAITING_FOR_APPROVAL",
                    )
                )

            non_waiting = [c for c in valid_candidates if not _is_waiting_candidate(c)]
            if non_waiting:
                if len(non_waiting) > 1:
                    amb_ids = [
                        getattr(c, "task_id", "") or getattr(c, "goal_id", "")
                        for c in non_waiting
                    ]
                    return OwnershipResolutionResult(
                        decision=OwnershipDecision.CLARIFICATION_REQUIRED,
                        candidate_task_ids=amb_ids,
                        confidence=0.5,
                        reason="AMBIGUOUS_CONTINUATION_MULTIPLE_ACTIVE_TASKS",
                        clarification_question="Multiple tasks are active. Which task would you like to continue?",
                    )
                only_cand = non_waiting[0]
                cand_tid = getattr(only_cand, "task_id", "") or f"task_{getattr(only_cand, 'goal_id', 'unknown')[:8]}"
                cand_gid = getattr(only_cand, "goal_id", "") or cand_tid
                return OwnershipResolutionResult(
                    decision=OwnershipDecision.CONTINUE_TASK,
                    target_task_id=cand_tid,
                    target_goal_id=cand_gid,
                    filled_slots={"continuation_command": clean},
                    matched_slot="continuation",
                    slot_type="CONTINUATION_COMMAND",
                    extracted_value=clean,
                    confidence=0.95,
                    evidence_score=0.95,
                    candidate_task_ids=[cand_tid],
                    reason="EXPLICIT_SEMANTIC_CONTINUATION",
                )

        # Check if the input is a discourse continuation fragment (e.g. "and", "then", "also", "and then")
        # When an active task/goal is in flight, continuation fragments should remain associated with the
        # active goal and NOT spawn an independent complex/LLM task.
        if self._is_continuation_fragment(clean):
            best_cand = valid_candidates[0]
            cand_tid = getattr(best_cand, "task_id", "") or f"task_{getattr(best_cand, 'goal_id', 'unknown')[:8]}"
            cand_gid = getattr(best_cand, "goal_id", "") or cand_tid
            logger.info(
                f"[TaskOwnership] input={clean!r} matched active candidate {cand_tid} as CONTINUATION_FRAGMENT. "
                f"decision=CONTINUE_TASK"
            )
            return OwnershipResolutionResult(
                decision=OwnershipDecision.CONTINUE_TASK,
                target_task_id=cand_tid,
                target_goal_id=cand_gid,
                filled_slots={"continuation_fragment": clean},
                matched_slot="continuation",
                slot_type="FRAGMENT",
                extracted_value=clean,
                confidence=0.90,
                evidence_score=0.90,
                candidate_task_ids=[cand_tid],
                reason="ACTIVE_GOAL_CONTINUATION_FRAGMENT"
            )

        # ------------------------------------------------------------------
        # LEVEL 1.5: AMBIGUOUS_CONTACT fast-path (deterministic, no LLM)
        # ------------------------------------------------------------------
        # When there is exactly one active pending interaction of type
        # AMBIGUOUS_CONTACT (or question_type AMBIGUOUS_CONTACT), resolve
        # the user's ordinal or name choice without semantic scoring.
        # This handles: "2", "second", "Suhas Naik", "the first one", etc.
        from interaction.pending.pending_interaction import QUESTION_TYPE_AMBIGUOUS_CONTACT
        ambiguous_pend = None
        for cand in valid_candidates:
            qt = getattr(cand, "question_type", "") or ""
            wf = getattr(cand, "waiting_for", "") or ""
            st = getattr(cand, "current_state", "") or getattr(cand, "status", "")
            if (
                qt == QUESTION_TYPE_AMBIGUOUS_CONTACT
                or wf in ("contact_selection", "CONTACT_SELECTION")
                or st == "WAITING_FOR_CONTACT_SELECTION"
            ):
                c_list = (
                    getattr(cand, "candidates", None)
                    or getattr(cand, "waiting_candidates", None)
                    or (getattr(cand, "known_entities", {}).get("candidates") if hasattr(cand, "known_entities") else None)
                )
                if c_list:
                    ambiguous_pend = cand
                    break
                if ambiguous_pend is None:
                    ambiguous_pend = cand

        if ambiguous_pend:
            ac_candidates = list(
                getattr(ambiguous_pend, "candidates", None)
                or getattr(ambiguous_pend, "waiting_candidates", None)
                or (getattr(ambiguous_pend, "known_entities", {}).get("candidates") if hasattr(ambiguous_pend, "known_entities") else None)
                or []
            )
            ac_gid = getattr(ambiguous_pend, "goal_id", "")
            ac_tid = getattr(ambiguous_pend, "task_id", "") or f"task_{ac_gid[:8]}"

            ordinal_map = {
                "1": 0, "1st": 0, "first": 0, "one": 0, "the first": 0, "the first one": 0, "first one": 0,
                "2": 1, "2nd": 1, "second": 1, "two": 1, "the second": 1, "the second one": 1, "second one": 1,
                "3": 2, "3rd": 2, "third": 2, "three": 2, "the third": 2, "the third one": 2, "third one": 2,
                "4": 3, "4th": 3, "fourth": 3, "four": 3, "the fourth": 3, "the fourth one": 3, "fourth one": 3,
                "5": 4, "5th": 4, "fifth": 4, "five": 4, "the fifth": 4, "the fifth one": 4, "fifth one": 4,
                "option 1": 0, "option 2": 1, "option 3": 2, "option 4": 3, "option 5": 4,
                "choice 1": 0, "choice 2": 1, "choice 3": 2,
                "number 1": 0, "number 2": 1, "number 3": 2,
            }

            chosen_contact: Optional[str] = None
            match_reason = ""

            # 1. Numeric/ordinal
            if lower in ordinal_map and ordinal_map[lower] < len(ac_candidates):
                chosen_contact = ac_candidates[ordinal_map[lower]]
                match_reason = "ORDINAL"
            elif lower.strip().isdigit():
                idx = int(lower.strip()) - 1
                if 0 <= idx < len(ac_candidates):
                    chosen_contact = ac_candidates[idx]
                    match_reason = "NUMERIC_INDEX"
            else:
                m_opt = re.match(r"^(?:option|choice|number)\s+(\d+)$", lower)
                if m_opt:
                    idx = int(m_opt.group(1)) - 1
                    if 0 <= idx < len(ac_candidates):
                        chosen_contact = ac_candidates[idx]
                        match_reason = "OPTION_NUMBER"

            # 2. Exact or token match on candidate name
            if not chosen_contact and ac_candidates:
                input_tokens = [t for t in re.split(r'[\s\-_]+', lower) if t]
                for cand_name in ac_candidates:
                    cand_norm = cand_name.lower()
                    if lower == cand_norm:
                        chosen_contact = cand_name
                        match_reason = "EXACT_NAME"
                        break
                    cand_tokens = [t for t in re.split(r'[\s\-_]+', cand_norm) if t]
                    if input_tokens and all(
                        any(it == ct or ct.startswith(it) for ct in cand_tokens)
                        for it in input_tokens
                    ):
                        chosen_contact = cand_name
                        match_reason = "TOKEN_NAME"
                        break
                    if lower in cand_norm or cand_norm in lower:
                        chosen_contact = cand_name
                        match_reason = "SUBSTRING_NAME"
                        # Don't break — prefer exact/token match above

            if chosen_contact:
                ac_iid = getattr(ambiguous_pend, "interaction_id", "")
                logger.info(
                    f"[PENDING] response_received\n"
                    f"interaction_id={ac_iid}\n"
                    f"raw_response={clean!r}\n\n"
                    f"[PENDING] candidate_selected\n"
                    f"selected={chosen_contact!r}\n\n"
                    f"[PENDING] task_resuming\n"
                    f"goal_id={ac_gid}\n"
                    f"task_id={ac_tid}"
                )
                logger.info(
                    f"[TaskOwnership] AMBIGUOUS_CONTACT fast-path: "
                    f"input={clean!r} resolved='{chosen_contact}' reason={match_reason} "
                    f"goal_id={ac_gid} decision=CONTINUE_TASK"
                )
                return OwnershipResolutionResult(
                    decision=OwnershipDecision.CONTINUE_TASK,
                    target_task_id=ac_tid,
                    target_goal_id=ac_gid,
                    filled_slots={"selected_contact": chosen_contact, "contact": chosen_contact},
                    matched_slot="selected_contact",
                    slot_type="CONTACT_SELECTION",
                    extracted_value=chosen_contact,
                    confidence=1.0,
                    evidence_score=1.0,
                    candidate_task_ids=[ac_tid],
                    reason=f"AMBIGUOUS_CONTACT_RESOLVED_{match_reason}"
                )

            # Could not deterministically resolve — fall through to generic scoring.
            logger.info(
                f"[TaskOwnership] AMBIGUOUS_CONTACT fast-path: "
                f"input={clean!r} no match in candidates={ac_candidates}. "
                f"Falling through to generic scoring."
            )

        # ------------------------------------------------------------------
        # LEVEL 2 & 3: Structured Slot Matching & Semantic Evidence Evaluation
        # ------------------------------------------------------------------
        candidate_evaluations: List[Dict[str, Any]] = []

        for cand in valid_candidates:
            cand_tid = getattr(cand, "task_id", "") or f"task_{getattr(cand, 'goal_id', 'unknown')[:8]}"
            cand_gid = getattr(cand, "goal_id", "") or cand_tid
            cand_state = getattr(cand, "current_state", "WAITING_FOR_USER") or getattr(cand, "status", "WAITING_FOR_USER")
            missing_slots = list(getattr(cand, "missing_inputs", []) or getattr(cand, "missing_slots", []))
            known_entities = dict(getattr(cand, "resolved_inputs", {}) or getattr(cand, "known_entities", {}))
            expected_types = dict(getattr(cand, "expected_input_types", {}))
            waiting_for = getattr(cand, "next_expected_input", None) or getattr(cand, "waiting_for", None)
            question = getattr(cand, "prompt_question", "") or getattr(cand, "question", "")
            action = getattr(cand, "action", "") or getattr(cand, "workflow_type", "")

            filled_slots: Dict[str, Any] = {}
            matched_slot: Optional[str] = None
            matched_type: Optional[str] = None
            slot_match_score: float = 0.0

            # 2a. Affirmative Confirmation / Acknowledgement Check
            affirmative_phrases = (
                "yes", "yeah", "yep", "sure", "correct", "right", "confirm",
                "send it", "ok", "okay", "do it", "okay fine", "ok fine",
                "fine", "alright", "all right", "i'll do it", "ill do it",
                "go ahead", "proceed", "yes please", "sure thing", "sounds good",
                "please do", "looks good"
            )
            if lower in affirmative_phrases:
                from interaction.pending.pending_interaction import QUESTION_TYPE_CONFIRMATION
                is_confirm = (
                    "confirmation" in missing_slots
                    or waiting_for in ("confirmation", "user_confirmation")
                    or cand_state in ("WAITING_CONFIRMATION", "WAITING_FOR_USER", "PAUSED")
                    or getattr(cand, "question_type", "") == QUESTION_TYPE_CONFIRMATION
                    or "confirm" in question.lower()
                    or "send" in question.lower()
                )
                if is_confirm:
                    filled_slots["confirmed"] = True
                    filled_slots["confirmation"] = True
                    matched_slot = "confirmation"
                    matched_type = "CONFIRMATION"
                    slot_match_score = 1.0
                else:
                    suggested = known_entities.get("suggested_contact")
                    if not suggested and question:
                        m_mean = re.search(r"Did you mean\s+([A-Za-z0-9_\s\.]+?)\??$", question, re.IGNORECASE)
                        if m_mean:
                            suggested = m_mean.group(1).strip()
                    if suggested:
                        filled_slots["contact"] = suggested
                        matched_slot = "contact"
                        matched_type = "CONTACT"
                        slot_match_score = 1.0

            # 2a.2 Retry Check
            if not filled_slots and lower in ("retry", "try again", "retry that", "retry action", "please retry", "retry it"):
                # If active candidate task is waiting for retry or in recoverable failure state
                is_failed = cand_state in ("FAILED", "WAITING_FOR_USER", "ACTION_NEEDS_RETRY")
                can_retry = getattr(cand, "retry_allowed", True) or getattr(cand, "can_resume", True)
                if is_failed and can_retry:
                    filled_slots["retry"] = True
                    matched_slot = "retry"
                    matched_type = "RETRY"
                    slot_match_score = 1.0

            # 2b. Typed Structured Slot Validation
            if not filled_slots:
                # Prioritize waiting_for slot first if defined
                target_slots = []
                if waiting_for and waiting_for in missing_slots:
                    target_slots.append(waiting_for)
                for s in missing_slots:
                    if s not in target_slots:
                        target_slots.append(s)

                for slot_name in target_slots:
                    # Determine expected type
                    exp_type = expected_types.get(slot_name) or SlotValidator.infer_slot_type(slot_name)
                    exp_type_str = exp_type.value if hasattr(exp_type, "value") else str(exp_type).upper()

                    # RULE: When expected slot is CONTACT, strictly evaluate as CONTACT first
                    if exp_type_str in ("CONTACT", "RECIPIENT", "PERSON") or slot_name in ("contact", "recipient", "person"):
                        from core.slot_types import parse_contact
                        c_res = parse_contact(clean)
                        if c_res:
                            norm_name, raw_seg = c_res
                            # Check ambiguity in ContactsDB
                            try:
                                from capabilities.whatsapp.contacts_db import get_db
                                db = get_db()
                                cands = db.find_candidates(norm_name)
                                if len(cands) > 1 and norm_name.lower() not in [c.name.lower() for c in cands]:
                                    cand_names = [c.name for c in cands]
                                    filled_slots["candidates"] = cand_names
                                    filled_slots["ambiguous_contact"] = norm_name
                                    matched_slot = slot_name
                                    matched_type = "AMBIGUOUS_CONTACT"
                                    slot_match_score = 1.0
                                    logger.info(f"[TaskOwnership] Contact ambiguity for '{norm_name}': candidates={cand_names}")
                                    break
                            except Exception:
                                pass

                            filled_slots[slot_name] = norm_name
                            matched_slot = slot_name
                            matched_type = "CONTACT"
                            slot_match_score = 1.0
                            logger.info(
                                f"[SLOT_FILLED]\n"
                                f"workflow={getattr(cand, 'workflow_type', 'GENERIC')}\n"
                                f"goal_id={cand_gid}\n"
                                f"task_id={cand_tid}\n"
                                f"slot={slot_name}\n"
                                f"slot_type=CONTACT\n"
                                f"value='{norm_name}'"
                            )
                            break
                        else:
                            # Contact expected but could not be parsed as contact; do NOT fall through to message
                            continue

                    # RULE: When expected slot is MESSAGE_TEXT, accept response directly as message content
                    elif exp_type_str in ("MESSAGE_TEXT", "MESSAGE") or slot_name in ("message", "message_text", "msg", "body"):
                        is_valid, norm_val, type_name = SlotValidator.validate_and_normalize(
                            clean, "MESSAGE_TEXT", base_date=base_date
                        )
                        if is_valid:
                            filled_slots[slot_name] = norm_val
                            matched_slot = slot_name
                            matched_type = "MESSAGE_TEXT"
                            slot_match_score = 0.95
                            logger.info(
                                f"[SLOT_FILLED]\n"
                                f"workflow={getattr(cand, 'workflow_type', 'GENERIC')}\n"
                                f"goal_id={cand_gid}\n"
                                f"task_id={cand_tid}\n"
                                f"slot={slot_name}\n"
                                f"slot_type=MESSAGE_TEXT\n"
                                f"value='{norm_val}'"
                            )
                            break

                    else:
                        is_valid, norm_val, type_name = SlotValidator.validate_and_normalize(
                            clean, exp_type, base_date=base_date
                        )
                        if is_valid:
                            # Extra guard for contact/text confusion
                            if exp_type in (SlotType.TEXT, SlotType.MESSAGE_TEXT, "TEXT", "MESSAGE_TEXT") and "contact" in missing_slots and not known_entities.get("contact"):
                                continue
                            filled_slots[slot_name] = norm_val
                            matched_slot = slot_name
                            matched_type = type_name
                            slot_match_score = 0.95
                            cand_wf = getattr(cand, "workflow_type", "GENERIC")
                            logger.info(
                                f"[SLOT_FILLED]\n"
                                f"workflow={cand_wf}\n"
                                f"goal_id={cand_gid}\n"
                                f"task_id={cand_tid}\n"
                                f"slot={slot_name}\n"
                                f"slot_type={type_name}"
                            )
                            break

            # 2c. Direct Task Feedback / Query Revision for active search/browser workflows
            if not filled_slots:
                # Check if user says e.g. "I didn't see any buses available" or "no results found" or "try another date"
                fb_patterns = [
                    r"\b(?:didn't\s+see|no\s+buses|not\s+finding|no\s+results|none\s+available|try\s+again|search\s+again|show\s+more)\b",
                    r"\b(?:what\s+about|how\s+about|instead|change\s+date|different\s+date)\b"
                ]
                if any(re.search(pat, lower) for pat in fb_patterns):
                    # Check if candidate has bus/search/travel context
                    obj = getattr(cand, "objective", "") or getattr(cand, "original_request", "")
                    if any(kw in obj.lower() for kw in ("bus", "flight", "ticket", "hotel", "search", "movie")):
                        # Attempt to extract new date/location from feedback utterance
                        date_res = SlotValidator.validate_and_normalize(clean, SlotType.DATE, base_date=base_date)
                        if date_res[0]:
                            filled_slots["travel_date"] = date_res[1]
                            matched_slot = "travel_date"
                            matched_type = "DATE"
                            slot_match_score = 0.90
                        else:
                            filled_slots["user_feedback"] = clean
                            matched_slot = "feedback"
                            matched_type = "FEEDBACK"
                            slot_match_score = 0.85

            # 2d. Explicit Continuation prefixes (e.g. "Send it to Rahul", "I want to send this to Rahul", "What about Bangalore?")
            if not filled_slots:
                if ("contact" in missing_slots or waiting_for in ("contact", "contact_selection")) and "contact" not in filled_slots:
                    m_c = re.search(
                        r"^(?:i\s+want\s+to\s+send\s+(?:it|this)?\s+to|send\s+(?:it|this)?\s+to|send\s+to|send\s+message\s+to|send\s+it|send|to|contact)\s+([A-Za-z0-9_\s\.\-]+)$",
                        clean,
                        re.IGNORECASE
                    )
                    if m_c:
                        c_val = m_c.group(1).strip()
                        if SlotValidator.validate_and_normalize(c_val, SlotType.CONTACT)[0]:
                            filled_slots["contact"] = c_val
                            matched_slot = "contact"
                            matched_type = "CONTACT"
                            slot_match_score = 0.95

            # 3. Compute Semantic Similarity & Hybrid Evidence Score
            sem_score = self.index.compute_semantic_similarity(clean, cand)
            
            # Recency factor
            now = time.time()
            last_act = getattr(cand, "last_activity", getattr(cand, "created_at", now))
            age_sec = max(0.0, now - last_act)
            recency_score = max(0.0, 1.0 - (age_sec / 300.0))

            # State compatibility
            state_score = 1.0 if cand_state in ("WAITING_FOR_USER", "WAITING", "WAITING_CONFIRMATION", "PAUSED") else 0.5

            # Hybrid evidence formula
            # If structured slot matched, confidence is very high
            if slot_match_score > 0:
                evidence = (0.50 * slot_match_score) + (0.25 * sem_score) + (0.15 * state_score) + (0.10 * recency_score)
            else:
                evidence = (0.45 * sem_score) + (0.35 * state_score) + (0.20 * recency_score)

            candidate_evaluations.append({
                "candidate": cand,
                "task_id": cand_tid,
                "goal_id": cand_gid,
                "state": cand_state,
                "filled_slots": filled_slots,
                "matched_slot": matched_slot,
                "slot_type": matched_type,
                "slot_match_score": slot_match_score,
                "semantic_score": sem_score,
                "recency_score": recency_score,
                "evidence_score": evidence,
                "missing_slots": missing_slots,
                "waiting_for": waiting_for
            })

            logger.info(
                f"[TaskOwnership] input={clean!r} candidate={cand_tid} state={cand_state} "
                f"expected_slot={waiting_for or missing_slots} slot_type={matched_type} "
                f"slot_match={bool(filled_slots)} semantic_score={sem_score:.2f} "
                f"evidence={evidence:.2f} filled_slots={filled_slots}"
            )

        # ------------------------------------------------------------------
        # LEVEL 4: Multi-Task Arbitration & Clarification Policy
        # ------------------------------------------------------------------
        # Filter matching candidates: MUST have verified slot match and non-empty filled_slots
        matching_candidates = [e for e in candidate_evaluations if e["slot_match_score"] > 0 and e["filled_slots"]]

        if not matching_candidates:
            logger.info(f"[TaskOwnership] input={clean!r} no candidate had valid slot match. decision=NO_MATCH")
            return OwnershipResolutionResult(
                decision=OwnershipDecision.NO_MATCH,
                candidate_task_ids=[e["task_id"] for e in candidate_evaluations],
                reason="NO_SLOT_MATCH"
            )

        if len(matching_candidates) == 1:
            best = matching_candidates[0]
            logger.info(
                f"[TaskOwnership] input={clean!r} candidate={best['task_id']} "
                f"slot_match={best['matched_slot']}={best['filled_slots']} decision=CONTINUE_TASK"
            )
            return OwnershipResolutionResult(
                decision=OwnershipDecision.CONTINUE_TASK,
                target_task_id=best["task_id"],
                target_goal_id=best["goal_id"],
                filled_slots=best["filled_slots"],
                matched_slot=best["matched_slot"],
                slot_type=best["slot_type"],
                extracted_value=best["filled_slots"].get(best["matched_slot"]) if best["matched_slot"] else None,
                confidence=best["evidence_score"],
                evidence_score=best["evidence_score"],
                candidate_task_ids=[best["task_id"]],
                reason=f"CONTINUE_{best['matched_slot'] or 'TASK'}"
            )

        # Multiple candidates matched — check for ambiguity
        # Sort by evidence descending
        matching_candidates.sort(key=lambda x: x["evidence_score"], reverse=True)
        top1 = matching_candidates[0]
        top2 = matching_candidates[1]

        # If top1 has slot match while top2 does not, top1 wins unambiguously
        if top1["slot_match_score"] > 0 and top2["slot_match_score"] == 0:
            logger.info(f"[TaskOwnership] Unambiguous winner {top1['task_id']} over {top2['task_id']}. decision=CONTINUE_TASK")
            return OwnershipResolutionResult(
                decision=OwnershipDecision.CONTINUE_TASK,
                target_task_id=top1["task_id"],
                target_goal_id=top1["goal_id"],
                filled_slots=top1["filled_slots"],
                matched_slot=top1["matched_slot"],
                slot_type=top1["slot_type"],
                extracted_value=top1["filled_slots"].get(top1["matched_slot"]) if top1["matched_slot"] else None,
                confidence=top1["evidence_score"],
                evidence_score=top1["evidence_score"],
                candidate_task_ids=[top1["task_id"]],
                reason=f"UNAMBIGUOUS_MATCH_{top1['matched_slot']}"
            )

        # If difference in evidence is large (> 0.25), pick top1
        if top1["evidence_score"] - top2["evidence_score"] > 0.25:
            logger.info(f"[TaskOwnership] Clear evidence margin {top1['task_id']}. decision=CONTINUE_TASK")
            return OwnershipResolutionResult(
                decision=OwnershipDecision.CONTINUE_TASK,
                target_task_id=top1["task_id"],
                target_goal_id=top1["goal_id"],
                filled_slots=top1["filled_slots"],
                matched_slot=top1["matched_slot"],
                slot_type=top1["slot_type"],
                extracted_value=top1["filled_slots"].get(top1["matched_slot"]) if top1["matched_slot"] else None,
                confidence=top1["evidence_score"],
                evidence_score=top1["evidence_score"],
                candidate_task_ids=[top1["task_id"]],
                reason="EVIDENCE_MARGIN_WIN"
            )

        # Genuine ambiguity: DO NOT GUESS!
        ambiguous_ids = [top1["task_id"], top2["task_id"]]
        q_clarify = f"Do you mean '{clean}' for the {top1['candidate'].objective or top1['task_id']} or {top2['candidate'].objective or top2['task_id']}?"
        logger.info(
            f"[TaskOwnership] Ambiguity between candidates {ambiguous_ids}. decision=CLARIFICATION_REQUIRED"
        )
        return OwnershipResolutionResult(
            decision=OwnershipDecision.CLARIFICATION_REQUIRED,
            candidate_task_ids=ambiguous_ids,
            confidence=0.5,
            evidence_score=top1["evidence_score"],
            reason="MULTIPLE_ACTIVE_CANDIDATES_AMBIGUOUS",
            clarification_question=q_clarify
        )


_resolver_instance: Optional[TaskOwnershipResolver] = None


def get_task_ownership_resolver() -> TaskOwnershipResolver:
    global _resolver_instance
    if _resolver_instance is None:
        _resolver_instance = TaskOwnershipResolver()
    return _resolver_instance
