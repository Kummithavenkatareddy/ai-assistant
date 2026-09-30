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
        from core.orchestrator import get_orchestrator
        orchestrator = get_orchestrator()
        is_cmd, cmd_reason, _ = orchestrator.is_new_command(clean)

        if is_cmd:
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
                elif (
                    "confirmation" in missing_slots
                    or waiting_for in ("confirmation", "user_confirmation")
                    or cand_state in ("WAITING_CONFIRMATION", "WAITING_FOR_USER", "PAUSED")
                    or "confirm" in question.lower()
                    or "send" in question.lower()
                ):
                    filled_slots["confirmed"] = True
                    matched_slot = "confirmation"
                    matched_type = "CONFIRMATION"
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
                    is_valid, norm_val, type_name = SlotValidator.validate_and_normalize(
                        clean, exp_type, base_date=base_date
                    )
                    if is_valid:
                        # Extra guard for contact/text confusion
                        if exp_type in (SlotType.TEXT, SlotType.MESSAGE_TEXT, "TEXT", "MESSAGE_TEXT") and "contact" in missing_slots and not known_entities.get("contact"):
                            # Don't absorb arbitrary text into message if contact is missing first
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
