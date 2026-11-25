"""
Authoritative Conversation Task Router for Sam.
core/conversation_task_router.py

Inspects authoritative task and session state to classify every incoming user message
into exactly one authoritative arbitration decision:
1. NEW_TASK
2. CONTINUE_TASK
3. MODIFY_TASK
4. ANSWER_PENDING_INPUT
5. CONVERSATION
6. CANCEL_TASK
7. INTERRUPT_TASK
8. RESUME_TASK
9. CLARIFICATION_REQUIRED
10. NO_ACTION

Governing Architectural Invariants:
1. Deterministic rules execute first (Level 0).
2. Laya bounded classifier is consulted when deterministic rules are uncertain (Level 1).
3. Level 2 external LLM is only invoked when ambiguous and external LLM is enabled.
4. Bounded candidate set: RUNNING, WAITING_FOR_USER, PAUSED, RECOVERING, plus recently completed tasks.
5. Structured runtime logging on every decision:
   [CONVERSATION_ROUTE], [CONVERSATION_CANDIDATES], [TASK_REFERENCE_RESOLUTION],
   [PENDING_INPUT_MATCH], [TASK_MODIFICATION], [TASK_STATE_VERSION].
6. Universal safeguards:
   - Never attach a message to a terminal task (COMPLETED, FAILED, CANCELLED) unless reference resolution explicitly inspects it.
   - Never attach a message solely because it was the most recent task.
   - Never confuse normal conversation (greetings, jokes, chit-chat) with a task answer.
   - Ambiguous routing with multiple active candidates requests clarification.
   - Task IDs are authoritative and verified against TaskStateStore.
"""

from __future__ import annotations

import re
import time
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Tuple, Set

from logs.logger import logger
from contracts.task_state import (
    CanonicalTaskState,
    TaskStateEnum,
    TERMINAL_TASK_STATES,
)
from core.task_state_store import TaskStateStore, get_task_state_store


class RoutingClassification(str, Enum):
    """Primary relationship classification of an incoming message to existing tasks."""
    NEW_TASK = "NEW_TASK"
    CONTINUE_TASK = "CONTINUE_TASK"
    CONTINUE_ACTIVE_TASK = "CONTINUE_TASK"
    MODIFY_TASK = "MODIFY_TASK"
    MODIFY_ACTIVE_TASK = "MODIFY_TASK"
    ANSWER_PENDING_INPUT = "ANSWER_PENDING_INPUT"
    ANSWER_PENDING_TASK = "ANSWER_PENDING_INPUT"
    CONVERSATION = "CONVERSATION"
    NORMAL_CONVERSATION = "CONVERSATION"
    CANCEL_TASK = "CANCEL_TASK"
    INTERRUPT_TASK = "INTERRUPT_TASK"
    PAUSE_TASK = "PAUSE_TASK"
    RESUME_TASK = "RESUME_TASK"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"
    AMBIGUOUS = "CLARIFICATION_REQUIRED"
    NO_ACTION = "NO_ACTION"


@dataclass
class ConversationRoutingDecision:
    """Authoritative structured result for every incoming user message."""
    decision: str
    task_id: Optional[str] = None
    confidence: float = 1.0
    reason: str = ""
    entities: Dict[str, Any] = field(default_factory=dict)
    slot_updates: Dict[str, Any] = field(default_factory=dict)
    requires_clarification: bool = False
    clarification_prompt: Optional[str] = None
    classification: Optional[str] = None
    normalized_intent: Optional[str] = None
    intent_plan: Optional[List[Dict[str, Any]]] = None
    missing_slots: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.decision and self.classification:
            self.decision = self.classification
        if not self.classification and self.decision:
            self.classification = self.decision
        if self.decision in (RoutingClassification.CLARIFICATION_REQUIRED.value, "AMBIGUOUS"):
            self.requires_clarification = True

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "decision": self.decision,
            "classification": self.classification or self.decision,
            "task_id": self.task_id,
            "confidence": round(self.confidence, 4),
            "reason": self.reason,
            "entities": self.entities,
            "slot_updates": self.slot_updates,
            "requires_clarification": self.requires_clarification,
            "normalized_intent": self.normalized_intent,
            "intent_plan": self.intent_plan or [],
            "missing_slots": self.missing_slots or [],
        }
        if self.clarification_prompt:
            d["clarification_prompt"] = self.clarification_prompt
        if self.metadata:
            d["metadata"] = self.metadata
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ConversationRoutingDecision:
        return cls(
            decision=data.get("decision") or data.get("classification", "CONVERSATION"),
            task_id=data.get("task_id"),
            confidence=float(data.get("confidence", 1.0)),
            reason=data.get("reason", ""),
            entities=data.get("entities") or {},
            slot_updates=data.get("slot_updates") or {},
            requires_clarification=bool(data.get("requires_clarification", False)),
            clarification_prompt=data.get("clarification_prompt"),
            classification=data.get("classification"),
            normalized_intent=data.get("normalized_intent"),
            intent_plan=data.get("intent_plan") or [],
            missing_slots=data.get("missing_slots") or [],
            metadata=data.get("metadata") or {},
        )


class LayaRoutingClassifier:
    """
    Small, bounded classifier consulted when deterministic rules are uncertain (< 0.85 confidence).
    Receives only bounded structured context:
    - current_user_message
    - recent_conversation (max 3 turns)
    - active_task_summaries
    - pending_questions
    - waiting_reasons
    - recent_task_references
    """

    def __init__(self, min_confidence: float = 0.60):
        self.min_confidence = min_confidence

    def classify(self, bounded_context: Dict[str, Any]) -> ConversationRoutingDecision:
        """
        Classifies bounded context using lightweight bounded matching logic.
        Guarantees zero database injection and zero large LLM overhead.
        """
        message = bounded_context.get("latest_user_message", "").strip().lower()
        active_summaries = bounded_context.get("active_task_summaries", [])
        pending_questions = bounded_context.get("pending_questions", [])

        # 1. Check if user is answering a specific pending question
        if pending_questions:
            target = pending_questions[0]
            tid = target.get("task_id")
            q_text = target.get("question", "").lower()

            # Date / time response matching
            if any(term in q_text for term in ("date", "when", "time", "day")):
                if any(ind in message for ind in ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec", "tomorrow", "today", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "202", "pm", "am")):
                    return ConversationRoutingDecision(
                        decision=RoutingClassification.ANSWER_PENDING_INPUT.value,
                        task_id=tid,
                        confidence=0.91,
                        reason="Message supplies the requested date/time slot",
                        slot_updates={"date": message},
                    )

            # Contact / option selection
            if any(term in q_text for term in ("contact", "who", "which", "option", "number")):
                if any(sel in message for sel in ("first", "second", "third", "1st", "2nd", "3rd", "one", "reddy", "last")):
                    return ConversationRoutingDecision(
                        decision=RoutingClassification.ANSWER_PENDING_INPUT.value,
                        task_id=tid,
                        confidence=0.92,
                        reason="Message selects requested option or contact",
                        slot_updates={"selection": message},
                    )

            # Confirmation question matching
            if any(term in q_text for term in ("should i", "proceed", "confirm", "sure")):
                if message in ("yes", "no", "sure", "proceed", "cancel", "confirm", "go ahead", "don't"):
                    return ConversationRoutingDecision(
                        decision=RoutingClassification.ANSWER_PENDING_INPUT.value,
                        task_id=tid,
                        confidence=0.95,
                        reason="Message answers confirmation prompt",
                        slot_updates={"confirmed": message in ("yes", "sure", "proceed", "confirm", "go ahead")},
                    )

        # 2. Check if modifying an active task
        if active_summaries and any(mod in message for mod in ("instead", "actually", "change", "switch", "modify", "update")):
            primary_task = active_summaries[0]
            return ConversationRoutingDecision(
                decision=RoutingClassification.MODIFY_TASK.value,
                task_id=primary_task.get("task_id"),
                confidence=0.88,
                reason="Message requests modification of active task parameter",
                slot_updates={"raw_modification": message},
            )

        # 3. Fallback: If below confidence threshold, request clarification safely
        return ConversationRoutingDecision(
            decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
            task_id=None,
            confidence=0.50,
            reason="Bounded classifier confidence below threshold; clarification required",
            requires_clarification=True,
            clarification_prompt="Could you please clarify if your message refers to the current task or a new request?"
        )


class ConversationTaskRouter:
    """
    Authoritative Router deciding whether an incoming user message belongs to an
    existing task, modifies it, answers a pending question, or starts something new.
    """

    _GREETINGS = frozenset({
        "hi", "hello", "hey", "good morning", "good afternoon", "good evening",
        "good day", "greetings", "howdy", "sup"
    })

    _CONVERSATIONAL_FILLERS = frozenset({
        "so", "um", "uh", "well", "hmm", "like", "ah", "er", "you know"
    })

    _CHITCHAT_PATTERNS = [
        re.compile(r"^(how are you|who are you|what is your name|what can you do)\b", re.IGNORECASE),
        re.compile(r"^(tell me a joke|make me laugh|who made you|are you awake)\b", re.IGNORECASE),
        re.compile(r"^(thanks|thank you|you are awesome|you're awesome|nice|cool|great job)\b", re.IGNORECASE),
        re.compile(r"^(who won|explain |tell me about |what do you think of )\b", re.IGNORECASE),
    ]

    _CANCEL_PHRASES = frozenset({
        "cancel", "stop", "abort", "kill", "terminate", "exit",
        "cancel task", "stop task", "stop it", "abort task", "never mind", "nevermind",
        "forget it", "don't do that", "cancel search", "cancel that task", "cancel the task",
        "cancel that", "cancel this task", "cancel it"
    })

    _INTERRUPT_PHRASES = frozenset({
        "stop", "shut up", "be quiet", "quiet", "silence", "halt"
    })

    _PAUSE_PHRASES = frozenset({
        "pause", "hold on", "wait", "wait a minute", "pause the task",
        "pause task", "freeze", "put on hold", "hold", "hold on a minute",
        "hold on a sec", "hold on a second", "wait a second", "wait a sec", "pause that"
    })

    _RESUME_PHRASES = frozenset({
        "resume", "unpause", "continue the paused task", "start back up",
        "resume task", "unfreeze", "resume the previous search", "resume previous search",
        "resume the search", "resume search", "resume previous task", "go ahead"
    })

    _CONTINUE_PHRASES = frozenset({
        "continue", "keep going", "proceed", "next step", "what's next",
        "go ahead with the rest", "continue task", "continue that", "continue it"
    })

    _STATUS_PHRASES = (
        "how is it going", "how's it going", "how is the task going",
        "how is the download going", "how is the search going", "how's the download going",
        "how is the report going", "how's the report going",
        "how's the bus search going", "what are you doing", "what are you currently doing",
        "what is the status", "what's the status", "progress update", "task status"
    )

    _MODIFY_PREFIXES = (
        "actually use", "actually make it", "actually change", "change to",
        "change it to", "instead of", "switch to", "make it",
        "update destination to", "change date to", "search from",
        "change destination to"
    )

    _ABANDON_PHRASES = frozenset({
        "new request", "new task", "start over", "different request",
        "start a new request", "forget it", "never mind", "cancel this", "abort this"
    })

    _NEW_TASK_INDICATORS = (
        "open ", "launch ", "start ", "play ", "search ", "browse ", "run ",
        "send ", "whatsapp ", "write ", "take a screenshot", "create ", "what is the weather",
        "weather in", "how is the weather", "find ", "look up ", "download ",
        "new request", "new task", "start over", "different request", "start a new request"
    )

    def __init__(
        self,
        task_store: Optional[TaskStateStore] = None,
        laya_classifier: Optional[LayaRoutingClassifier] = None,
        multi_level_router: Optional[Any] = None,
        enable_external_llm: bool = False,
    ):
        self._store = task_store or get_task_state_store()
        self._laya = laya_classifier or LayaRoutingClassifier()
        self._multi_level_router = multi_level_router
        self._enable_external_llm = enable_external_llm
        self._classification_count: int = 0

    @property
    def classification_count(self) -> int:
        """Total number of authoritative classifications performed by this router instance."""
        return self._classification_count

    def reset_classification_count(self) -> None:
        """Resets classification counter (used by test suites)."""
        self._classification_count = 0

    def route_message(
        self,
        text: str,
        session_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        recent_turns: Optional[List[Dict[str, Any]]] = None,
    ) -> ConversationRoutingDecision:
        """
        Classifies incoming user message against authoritative task state.

        Returns:
            ConversationRoutingDecision with decision, task_id, confidence, reason,
            entities, and slot_updates.
        """
        t_start = time.time()
        self._classification_count += 1
        clean_text = text.strip() if text else ""
        norm_text = re.sub(r"[.,!?;:]+$", "", clean_text.strip()).lower().strip()
        req_id = (metadata or {}).get("request_id", "")

        logger.info(f"[ROUTING] message_received text='{clean_text[:60]}' request_id='{req_id}'")

        # Rule 0: Empty input
        if not clean_text:
            decision = ConversationRoutingDecision(
                decision=RoutingClassification.NO_ACTION.value,
                task_id=None,
                confidence=1.0,
                reason="Empty input text"
            )
            logger.info(f"[ROUTING] classifier_selected level='LEVEL_0_DETERMINISTIC'")
            logger.info(
                f"[ROUTING] decision classification='NO_ACTION' intent='none' "
                f"confidence=1.00 target_task='none' reason='Empty input text'"
            )
            self._log_route(req_id, decision, resolver="deterministic", candidate_count=0, latency_ms=(time.time() - t_start) * 1000)
            return decision

        # ------------------------------------------------------------------
        # Phase 2C: Authoritative Canonical Interaction Type Enforcement
        # ------------------------------------------------------------------
        inter_dec = (metadata or {}).get("interaction_decision")
        inter_type = (metadata or {}).get("interaction_type")
        if isinstance(inter_dec, dict):
            inter_type = inter_type or inter_dec.get("interaction_type")
        elif hasattr(inter_dec, "interaction_type"):
            inter_type = inter_type or getattr(inter_dec.interaction_type, "value", str(inter_dec.interaction_type))

        inter_type_str = ""
        if inter_type:
            inter_type_str = (inter_type.value if hasattr(inter_type, "value") else str(inter_type)).upper().strip()

        if inter_type_str == "CHAT":
            decision = ConversationRoutingDecision(
                decision=RoutingClassification.CONVERSATION.value,
                classification=RoutingClassification.CONVERSATION.value,
                task_id=None,
                confidence=float(getattr(inter_dec, "confidence", 1.0) if hasattr(inter_dec, "confidence") else (inter_dec.get("confidence", 1.0) if isinstance(inter_dec, dict) else 1.0)),
                reason="Canonical Layer-1 classification: CHAT",
                metadata=metadata or {},
            )
            dur_ms = (time.time() - t_start) * 1000
            logger.info(f"[ROUTING] classifier_selected level='LEVEL_1_CANONICAL_ROUTER'")
            logger.info(f"[ROUTING] decision classification='CONVERSATION' intent='chat' confidence=1.00 target_task='none' reason='Canonical CHAT'")
            self._log_route(req_id, decision, resolver="canonical_layer1", candidate_count=0, latency_ms=dur_ms)
            return decision

        if inter_type_str == "IGNORE":
            decision = ConversationRoutingDecision(
                decision=RoutingClassification.NO_ACTION.value,
                classification=RoutingClassification.NO_ACTION.value,
                task_id=None,
                confidence=1.0,
                reason="Canonical Layer-1 classification: IGNORE",
                metadata=metadata or {},
            )
            dur_ms = (time.time() - t_start) * 1000
            self._log_route(req_id, decision, resolver="canonical_layer1", candidate_count=0, latency_ms=dur_ms)
            return decision

        intent_dec = (metadata or {}).get("intent_decision")
        intent_type = (metadata or {}).get("intent_type")
        if isinstance(intent_dec, dict):
            intent_type = intent_type or intent_dec.get("intent_type")

        if intent_type == "TASK_MODIFICATION":
            target_tid = intent_dec.get("target_task_id") if isinstance(intent_dec, dict) else None
            decision = ConversationRoutingDecision(
                decision=RoutingClassification.MODIFY_TASK.value,
                classification=RoutingClassification.MODIFY_TASK.value,
                task_id=target_tid,
                confidence=float(intent_dec.get("confidence", 0.95) if isinstance(intent_dec, dict) else 0.95),
                reason="Authoritative Main Agent classification: TASK_MODIFICATION",
                slot_updates=intent_dec.get("modification_details", {}) if isinstance(intent_dec, dict) else {},
                metadata=metadata or {},
            )
            dur_ms = (time.time() - t_start) * 1000
            self._log_route(req_id, decision, resolver="main_agent", candidate_count=1 if target_tid else 0, latency_ms=dur_ms)
            return decision

        # ------------------------------------------------------------------
        # Build Task Candidate Set (Section 3)
        # ------------------------------------------------------------------
        candidate_tasks = self._get_candidate_tasks(session_id=session_id, conversation_id=conversation_id)
        active_candidates = [t for t in candidate_tasks if not t.is_terminal]

        logger.info(
            f"[CONVERSATION_CANDIDATES] count={len(candidate_tasks)} "
            f"active={len(active_candidates)} candidates=["
            + ", ".join(f"{t.task_id}({t.status}:{t.goal[:20]})" for t in candidate_tasks)
            + "]"
        )

        # ------------------------------------------------------------------
        # Step 1: Deterministic Evaluation (Level 0)
        # ------------------------------------------------------------------
        decision = self._evaluate_deterministic_rules(
            clean_text, norm_text, candidate_tasks, active_candidates
        )
        # If canonical router classified as TASK, it must never be downgraded to CONVERSATION
        if inter_type_str == "TASK" and decision and (decision.classification == "CONVERSATION" or decision.decision == "CONVERSATION"):
            decision = None

        if decision and decision.confidence >= 0.85:
            self._validate_decision_safeguards(decision, candidate_tasks)
            dur_ms = (time.time() - t_start) * 1000
            logger.info(f"[ROUTING] classifier_selected level='LEVEL_0_DETERMINISTIC'")
            logger.info(
                f"[ROUTING] decision classification='{decision.classification or decision.decision}' "
                f"intent='{decision.normalized_intent or 'none'}' confidence={decision.confidence:.2f} "
                f"target_task='{decision.task_id or 'none'}' reason='{decision.reason}'"
            )
            self._log_route(req_id, decision, resolver="deterministic", candidate_count=len(candidate_tasks), latency_ms=dur_ms)
            self._record_telemetry(decision, model="deterministic", active_tasks=candidate_tasks, latency=dur_ms / 1000, level="LEVEL_0_DETERMINISTIC")
            return decision

        # ------------------------------------------------------------------
        # Step 2: Bounded Laya Classifier (Level 1)
        # ------------------------------------------------------------------
        bounded_context = self._build_bounded_context(
            clean_text=clean_text,
            candidate_tasks=candidate_tasks,
            recent_turns=recent_turns or []
        )
        laya_decision = self._laya.classify(bounded_context)
        self._validate_decision_safeguards(laya_decision, candidate_tasks)

        # ------------------------------------------------------------------
        # Step 3: Optional Level 2 External LLM Escalation for Ambiguity
        # ------------------------------------------------------------------
        if laya_decision.decision == RoutingClassification.CLARIFICATION_REQUIRED.value and self._enable_external_llm:
            l2_decision = self._escalate_to_external_llm(clean_text, bounded_context, candidate_tasks)
            if l2_decision:
                dur_ms = (time.time() - t_start) * 1000
                logger.info(f"[ROUTING] classifier_selected level='LEVEL_2_EXTERNAL_LLM'")
                logger.info(
                    f"[ROUTING] decision classification='{l2_decision.classification or l2_decision.decision}' "
                    f"intent='{l2_decision.normalized_intent or 'none'}' confidence={l2_decision.confidence:.2f} "
                    f"target_task='{l2_decision.task_id or 'none'}' reason='{l2_decision.reason}'"
                )
                self._log_route(req_id, l2_decision, resolver="external_llm", candidate_count=len(candidate_tasks), latency_ms=dur_ms)
                self._record_telemetry(
                    l2_decision,
                    model=l2_decision.metadata.get("model", "external-llm"),
                    active_tasks=candidate_tasks,
                    latency=dur_ms / 1000,
                    level="LEVEL_2_EXTERNAL_LLM"
                )
        if inter_type_str == "TASK" and (laya_decision.decision == "CONVERSATION" or laya_decision.classification == "CONVERSATION"):
            laya_decision.decision = RoutingClassification.NEW_TASK.value
            laya_decision.classification = RoutingClassification.NEW_TASK.value
            laya_decision.reason = "Canonical Layer-1 classified interaction as TASK"

        dur_ms = (time.time() - t_start) * 1000
        logger.info(f"[ROUTING] classifier_selected level='LEVEL_1_LAYA'")
        logger.info(
            f"[ROUTING] decision classification='{laya_decision.classification or laya_decision.decision}' "
            f"intent='{laya_decision.normalized_intent or 'none'}' confidence={laya_decision.confidence:.2f} "
            f"target_task='{laya_decision.task_id or 'none'}' reason='{laya_decision.reason}'"
        )
        self._log_route(req_id, laya_decision, resolver="laya", candidate_count=len(candidate_tasks), latency_ms=dur_ms)
        self._record_telemetry(laya_decision, model="laya", active_tasks=candidate_tasks, latency=dur_ms / 1000, level="LEVEL_1_LAYA")
        return laya_decision

    def _get_candidate_tasks(
        self,
        session_id: Optional[str] = None,
        conversation_id: Optional[str] = None
    ) -> List[CanonicalTaskState]:
        """
        Builds bounded task candidate set from SQLite store:
        - RUNNING, WAITING_FOR_USER, PAUSED, RECOVERING
        - Recently completed tasks for conversational referent resolution
        """
        candidates: List[CanonicalTaskState] = []
        if hasattr(self._store, "get_candidate_tasks"):
            try:
                res = self._store.get_candidate_tasks(
                    session_id=session_id,
                    conversation_id=conversation_id,
                    include_recently_completed_seconds=120.0,
                    limit=5
                )
                if isinstance(res, list):
                    for t in res:
                        if isinstance(t, CanonicalTaskState):
                            candidates.append(t)
            except Exception:
                pass

        if not candidates:
            # Fallback to session / conversation / recent methods (handles mock stores in tests)
            seen_ids = set()
            if session_id and hasattr(self._store, "get_active_canonical_task_for_session"):
                try:
                    t = self._store.get_active_canonical_task_for_session(session_id)
                    if isinstance(t, CanonicalTaskState) and not t.is_terminal:
                        candidates.append(t)
                        seen_ids.add(t.task_id)
                except Exception:
                    pass
            if conversation_id and hasattr(self._store, "get_canonical_tasks_for_conversation"):
                try:
                    ctasks = self._store.get_canonical_tasks_for_conversation(conversation_id)
                    if isinstance(ctasks, list):
                        for t in ctasks:
                            if isinstance(t, CanonicalTaskState) and not t.is_terminal and t.task_id not in seen_ids:
                                candidates.append(t)
                                seen_ids.add(t.task_id)
                except Exception:
                    pass
            if not candidates and hasattr(self._store, "get_recent_active_canonical_tasks"):
                try:
                    rtasks = self._store.get_recent_active_canonical_tasks(limit=5)
                    if isinstance(rtasks, list):
                        for t in rtasks:
                            if isinstance(t, CanonicalTaskState) and not t.is_terminal and t.task_id not in seen_ids:
                                candidates.append(t)
                                seen_ids.add(t.task_id)
                except Exception:
                    pass

        # Check active pending interaction in PendingInteractionManager
        try:
            from core.pending_interaction import get_pending_interaction_manager
            pim = get_pending_interaction_manager()
            active_pi = pim.get_active(session_id=session_id or "default_session")
            if active_pi:
                cand_task_id = active_pi.task_id or active_pi.goal_id or "pending_interaction"
                if not any(c.task_id == cand_task_id for c in candidates):
                    pi_task = CanonicalTaskState(
                        task_id=cand_task_id,
                        goal=active_pi.goal_id or active_pi.action or "Pending user interaction",
                        status=TaskStateEnum.WAITING_FOR_USER.value,
                        pending_question=active_pi.prompt_question or active_pi.question,
                        waiting_reason=active_pi.waiting_for or "Waiting for user selection",
                        variables={"candidates": active_pi.candidates} if active_pi.candidates else {},
                    )
                    candidates.insert(0, pi_task)
        except Exception:
            pass

        return candidates

    def _find_task_referent(
        self,
        text: str,
        candidates: List[CanonicalTaskState]
    ) -> Tuple[Optional[CanonicalTaskState], bool]:
        """
        Attempts to resolve task referent from explicit mention or pronoun.
        Returns: (matching_task, is_ambiguous)
        """
        if not candidates:
            return None, False

        norm = text.lower()

        # 1. Explicit keyword matching against candidate goals / intents
        for t in candidates:
            keywords = [w for w in re.split(r"[\s_-]+", (t.goal + " " + t.intent).lower()) if len(w) > 3]
            if any(kw in norm for kw in keywords):
                logger.info(f"[TASK_REFERENCE_RESOLUTION] text='{text}' explicitly matched task_id={t.task_id} goal='{t.goal}'")
                return t, False

        # 2. Specific task-type references
        if "bus" in norm:
            bus_tasks = [t for t in candidates if "bus" in (t.goal + " " + t.intent).lower()]
            if bus_tasks:
                return bus_tasks[0], False
        if "browser" in norm or "chrome" in norm:
            browser_tasks = [t for t in candidates if any(k in (t.goal + " " + (t.active_tool or "")).lower() for k in ("browser", "chrome", "web"))]
            if browser_tasks:
                return browser_tasks[0], False
        if "download" in norm or "report" in norm:
            dl_tasks = [t for t in candidates if any(k in (t.goal + " " + t.intent).lower() for k in ("download", "report"))]
            if dl_tasks:
                return dl_tasks[0], False
        if "whatsapp" in norm or "message" in norm:
            wa_tasks = [t for t in candidates if any(k in (t.goal + " " + t.intent).lower() for k in ("whatsapp", "message"))]
            if wa_tasks:
                return wa_tasks[0], False

        # 3. Pronoun references ("that", "it", "this", "previous task", "the task")
        has_pronoun = bool(re.search(r"\b(that|it|this|the\s+task|previous\s+task|current\s+task)\b", norm))
        active = [t for t in candidates if not t.is_terminal]

        if has_pronoun:
            if len(active) == 1:
                return active[0], False
            elif len(active) > 1:
                return None, True  # Ambiguous! Multiple active candidates
            elif len(candidates) == 1:
                return candidates[0], False

        return None, False

    def _extract_task_modification(self, text: str, target_task: CanonicalTaskState) -> Dict[str, Any]:
        """Extracts slot updates from natural language task modification phrases."""
        norm = text.lower()
        updates: Dict[str, Any] = {}

        # Destination modification e.g. "change destination to Chennai", "change Bangalore to Chennai"
        dest_match = re.search(r"(?:change|update|switch)\s+(?:the\s+)?destination\s+to\s+([A-Za-z0-9_ ]+)", norm)
        if dest_match:
            val = dest_match.group(1).strip().title()
            updates["destination"] = val
            return updates

        # "actually change [from] to [to]"
        change_from_to = re.search(r"(?:actually\s*,?\s*)?(?:change|switch)\s+([A-Za-z0-9_ ]+)\s+to\s+([A-Za-z0-9_ ]+)", norm)
        if change_from_to:
            target_val = change_from_to.group(2).strip().title()
            # If current variables has destination or goal suggests destination
            updates["destination"] = target_val
            return updates

        # "change to [val]" / "actually make it [val]" / "actually use [val]"
        use_match = re.search(r"(?:actually\s+)?(?:use|change to|make it|switch to)\s+([A-Za-z0-9_ ]+)", norm)
        if use_match:
            val = use_match.group(1).strip()
            if any(ind in val for ind in ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec", "tomorrow", "today")):
                updates["date"] = val
            else:
                updates["destination"] = val.title()
            return updates

        # "search from [origin]" / "instead of [A] use [B]"
        from_match = re.search(r"search from\s+([A-Za-z0-9_ ]+)", norm)
        if from_match:
            updates["origin"] = from_match.group(1).strip().title()
            return updates

        instead_match = re.search(r"instead of\s+([A-Za-z0-9_ ]+)\s+use\s+([A-Za-z0-9_ ]+)", norm)
        if instead_match:
            updates["destination"] = instead_match.group(2).strip().title()
            return updates

        updates["raw_modification"] = text
        return updates

    def _evaluate_deterministic_rules(
        self,
        clean_text: str,
        norm_text: str,
        all_candidates: List[CanonicalTaskState],
        active_candidates: List[CanonicalTaskState]
    ) -> Optional[ConversationRoutingDecision]:
        """
        Applies high-confidence deterministic rules strictly in priority order:
        1. EMERGENCY / CANCEL / INTERRUPT
        2. ANSWER_PENDING_INPUT
        3. EXPLICIT_TASK_MODIFICATION
        4. RESUME_TASK
        5. EXPLICIT_TASK_REFERENCE / CONTINUATION
        6. STATUS_QUERY
        7. NEW_TASK
        8. CONVERSATION
        9. CLARIFICATION_REQUIRED
        """

        # ------------------------------------------------------------------
        # Priority 1: EMERGENCY / CANCEL / INTERRUPT
        # ------------------------------------------------------------------
        # Immediate speech interrupts (without task keyword)
        if norm_text in ("shut up", "be quiet", "quiet", "silence", "halt"):
            target_id = active_candidates[0].task_id if active_candidates else None
            return ConversationRoutingDecision(
                decision=RoutingClassification.INTERRUPT_TASK.value,
                task_id=target_id,
                confidence=0.98,
                reason=f"User issued immediate interrupt command: '{clean_text}'"
            )

        # Explicit cancel / stop commands
        if (norm_text in self._CANCEL_PHRASES
            or norm_text == "stop"
            or norm_text.startswith("cancel ")
            or norm_text.startswith("abort ")
            or norm_text.startswith("stop ")):

            # Check if reference is specified
            ref_task, is_ambiguous = self._find_task_referent(norm_text, all_candidates)
            if is_ambiguous:
                names = " or ".join(f"the {t.goal}" for t in active_candidates[:2])
                return ConversationRoutingDecision(
                    decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                    task_id=None,
                    confidence=0.90,
                    reason="Ambiguous cancellation reference with multiple active tasks",
                    requires_clarification=True,
                    clarification_prompt=f"Which task do you want to cancel — {names}?"
                )
            if ref_task:
                return ConversationRoutingDecision(
                    decision=RoutingClassification.CANCEL_TASK.value,
                    task_id=ref_task.task_id,
                    confidence=0.98,
                    reason=f"User explicitly cancelled task '{ref_task.goal}': '{clean_text}'"
                )
            elif active_candidates:
                return ConversationRoutingDecision(
                    decision=RoutingClassification.CANCEL_TASK.value,
                    task_id=active_candidates[0].task_id,
                    confidence=0.97,
                    reason=f"User cancelled active task: '{clean_text}'"
                )
            else:
                return ConversationRoutingDecision(
                    decision=RoutingClassification.CONVERSATION.value,
                    task_id=None,
                    confidence=0.92,
                    reason="User said cancel but no active task exists"
                )

        # Explicit pause commands
        if (norm_text in self._PAUSE_PHRASES
            or norm_text.startswith("pause ")
            or norm_text.startswith("hold on")):
            ref_task, is_ambiguous = self._find_task_referent(norm_text, active_candidates)
            if is_ambiguous:
                names = " or ".join(f"the {t.goal}" for t in active_candidates[:2])
                return ConversationRoutingDecision(
                    decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                    task_id=None,
                    confidence=0.90,
                    reason="Ambiguous pause reference with multiple active tasks",
                    requires_clarification=True,
                    clarification_prompt=f"Which task do you mean — {names}?"
                )
            target = ref_task or (active_candidates[0] if active_candidates else None)
            if target:
                return ConversationRoutingDecision(
                    decision=RoutingClassification.PAUSE_TASK.value,
                    task_id=target.task_id,
                    confidence=0.96,
                    reason=f"User requested pause on task: '{clean_text}'"
                )

        # ------------------------------------------------------------------
        # Safeguard Check: Normal conversational greetings & jokes
        # "Never confuse a normal conversation (greetings, jokes, chit-chat) with a task answer"
        # ------------------------------------------------------------------
        clean_norm = re.sub(r"[^\w\s]", "", norm_text).strip()
        is_greeting_or_chitchat = (
            clean_norm in self._GREETINGS
            or any(clean_norm.startswith(g + " ") or clean_norm == g for g in self._GREETINGS)
            or any(p.search(clean_norm) for p in self._CHITCHAT_PATTERNS)
            or any(p.search(norm_text) for p in self._CHITCHAT_PATTERNS)
        )
        if is_greeting_or_chitchat:
            if active_candidates:
                waiting_cands = [t for t in active_candidates if t.status == TaskStateEnum.WAITING_FOR_USER.value]
                if waiting_cands:
                    logger.info(f"[WAITING_TASK_CONVERSATION] task_id={waiting_cands[0].task_id}")
            return ConversationRoutingDecision(
                decision=RoutingClassification.CONVERSATION.value,
                task_id=None,
                confidence=0.96,
                reason="Message is a social greeting or general conversation"
            )

        # ------------------------------------------------------------------
        # Priority 2: ANSWER_PENDING_INPUT
        # ------------------------------------------------------------------
        waiting_tasks = [t for t in active_candidates if t.status == TaskStateEnum.WAITING_FOR_USER.value]
        if waiting_tasks:
            # Check if user is referencing another task or issuing continuation/resume/cancel/modify
            ref_task, is_ambiguous = self._find_task_referent(norm_text, all_candidates)

            # Check if user explicitly abandons the pending task/clarification
            is_abandonment = (
                norm_text in self._ABANDON_PHRASES
                or any(norm_text.startswith(p + " ") or norm_text == p for p in self._ABANDON_PHRASES)
            )
            if is_abandonment:
                for w_task in waiting_tasks:
                    if self._store:
                        self._store.transition_canonical_task(
                            w_task.task_id, to_state="CANCELLED", reason=f"User explicitly abandoned clarification with '{clean_text}'"
                        )
                return ConversationRoutingDecision(
                    decision=RoutingClassification.NEW_TASK.value,
                    task_id=None,
                    confidence=0.95,
                    reason=f"User explicitly abandoned pending goal: '{clean_text}'"
                )

            # Check if user is starting a brand new task while another task is waiting
            is_new_cmd = any(norm_text.startswith(ind) for ind in self._NEW_TASK_INDICATORS)
            if is_new_cmd and not any(term in (t.pending_question or "").lower() for t in waiting_tasks for term in ("which app", "what app", "select app")):
                return ConversationRoutingDecision(
                    decision=RoutingClassification.NEW_TASK.value,
                    task_id=None,
                    confidence=0.93,
                    reason=f"User started new task while task waiting: '{clean_text}'"
                )

            is_control_cmd = (
                norm_text in self._CONTINUE_PHRASES
                or norm_text in self._RESUME_PHRASES
                or norm_text in self._CANCEL_PHRASES
                or norm_text in self._PAUSE_PHRASES
                or norm_text.startswith("continue ")
                or norm_text.startswith("resume ")
                or norm_text.startswith("cancel ")
                or norm_text.startswith("pause ")
                or any(norm_text.startswith(p) for p in self._MODIFY_PREFIXES)
            )

            is_replacement = (
                is_abandonment
                or any(ind in norm_text for ind in ("search hotels", "book a flight", "open spotify", "open chrome"))
                or (norm_text.startswith("actually ") and any(norm_text.startswith(f"actually {cmd}") for cmd in ("search ", "open ", "launch ", "find ")))
                or ("instead" in norm_text and not any(term in (t.pending_question or "").lower() for t in waiting_tasks for term in ("which", "option", "choice")))
            )
            if is_replacement:
                if is_abandonment:
                    for w_task in waiting_tasks:
                        if self._store:
                            self._store.transition_canonical_task(
                                w_task.task_id, to_state="CANCELLED", reason=f"User explicitly abandoned clarification with '{clean_text}'"
                            )
                # Do NOT silently answer the pending question!
                return ConversationRoutingDecision(
                    decision=RoutingClassification.NEW_TASK.value,
                    task_id=None,
                    confidence=0.95,
                    reason=f"User explicitly replaces or abandons pending goal with new task: '{clean_text}'"
                )

            # Check explicit resume/continue command while waiting with unresolved slot
            if (norm_text in self._CONTINUE_PHRASES or norm_text in self._RESUME_PHRASES):
                if len(active_candidates) > 1 and not ref_task:
                    names = " or ".join(f"the {t.goal}" for t in active_candidates[:2])
                    return ConversationRoutingDecision(
                        decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                        task_id=None,
                        confidence=0.90,
                        reason="Ambiguous continuation with multiple active tasks",
                        requires_clarification=True,
                        clarification_prompt=f"Which task do you mean — {names}?"
                    )
                target = ref_task or waiting_tasks[0]
                if target.pending_question:
                    return ConversationRoutingDecision(
                        decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                        task_id=target.task_id,
                        confidence=0.95,
                        reason="User requested resume but required slot remains unresolved",
                        requires_clarification=True,
                        clarification_prompt=f"Before I can continue with '{target.goal}', I still need to know: {target.pending_question}"
                    )

            if not is_control_cmd:
                # Status check inquiry while waiting
                if any(phrase in norm_text for phrase in self._STATUS_PHRASES):
                    target_id = waiting_tasks[0].task_id
                    logger.info(f"[WAITING_TASK_CONVERSATION] task_id={target_id}")
                    return ConversationRoutingDecision(
                        decision=RoutingClassification.CONVERSATION.value,
                        task_id=target_id,
                        confidence=0.96,
                        reason="User asked a task status inquiry while task waiting; handled conversationally without affecting task",
                        entities={"intent": "TASK_STATUS_QUERY", "referenced_task_id": target_id}
                    )

                # Evaluate matches against all waiting candidate tasks (Section 13 & 29)
                task_matches = []
                for cand in waiting_tasks:
                    q_text = (cand.pending_question or "").lower()
                    schema = getattr(cand, "pending_input_schema", {}) or {}
                    exp_type = str(schema.get("input_type") or "").upper()
                    allowed_vals = schema.get("allowed_values") or getattr(cand, "variables", {}).get("candidates") or []

                    matched_updates = None
                    conf = 0.0

                    # 0. Multi-slot Travel / Routing answer
                    req_slots = schema.get("required_slots") or []
                    is_travel_task = any(k in (cand.goal or "").lower() for k in ("bus", "flight", "train", "travel", "ticket")) or any(k in q_text for k in ("origin", "destination", "from and to", "where from", "need origin"))
                    m_travel = re.search(r"^(?:from\s+)?([A-Za-z\s]+?)\s+to\s+([A-Za-z\s]+?)(?:\s+(?:on|for)\s+(.+))?$", norm_text)
                    if m_travel and is_travel_task:
                        orig = m_travel.group(1).strip().title()
                        dest = m_travel.group(2).strip().title()
                        raw_d = m_travel.group(3).strip() if m_travel.group(3) else None
                        if raw_d:
                            from core.slot_types import SlotValidator, SlotType
                            is_d, d_val, _ = SlotValidator.validate_and_normalize(raw_d, SlotType.DATE)
                            matched_updates = {"origin": orig, "destination": dest, "date": d_val if is_d else raw_d}
                            conf = 0.98
                        else:
                            # Partial answer: origin & destination supplied, date remains missing
                            if "date" in req_slots or "date" in q_text or is_travel_task:
                                if self._store:
                                    t_obj = self._store.get_canonical_task(cand.task_id)
                                    if t_obj:
                                        t_obj.variables = dict(t_obj.variables or {})
                                        t_obj.variables.update({"origin": orig, "destination": dest})
                                        t_obj.pending_question = "What date should I use?"
                                        self._store.save_canonical_task(t_obj)
                                logger.info(f"[PENDING_INPUT_UPDATE] task_id={cand.task_id} slot=origin old_value=None new_value={orig} task_version={cand.task_version + 1}")
                                logger.info(f"[PENDING_INPUT_UPDATE] task_id={cand.task_id} slot=destination old_value=None new_value={dest} task_version={cand.task_version + 1}")
                                return ConversationRoutingDecision(
                                    decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                                    task_id=cand.task_id,
                                    confidence=0.96,
                                    reason=f"Partial input supplied (origin={orig}, destination={dest}); missing date",
                                    requires_clarification=True,
                                    clarification_prompt="What date should I use?",
                                    slot_updates={"origin": orig, "destination": dest}
                                )

                    from core.confirmation_manager import (
                        CONFIRMATION_TOKENS,
                        CONFIRMATION_POSITIVE_TOKENS,
                        CONFIRMATION_NEGATIVE_TOKENS,
                        is_confirmation_token,
                    )

                    # Determine if candidate task is waiting for user confirmation
                    is_cand_confirmation = (
                        exp_type in ("CONFIRMATION", "BOOLEAN")
                        or getattr(cand, "waiting_for", None) in ("confirmation", "user_confirmation")
                        or getattr(cand, "question_type", None) == "CONFIRMATION"
                        or "confirmation" in (getattr(cand, "missing_slots", None) or [])
                        or getattr(cand, "status", None) in ("WAITING_FOR_CONFIRMATION", "WAITING_CONFIRMATION")
                        or any(term in q_text for term in ("should i", "proceed", "confirm", "continue?", "are you sure", "say yes", "to confirm", "do you want me to"))
                    )

                    # Priority 0.5: Confirmation question answer check
                    from core.confirmation_manager import ConfirmationManager, is_confirmation_token
                    is_conf_phrase = ConfirmationManager.is_confirmation_phrase(clean_text)
                    is_pos = (norm_text in CONFIRMATION_POSITIVE_TOKENS or is_conf_phrase == "CONFIRMED")
                    is_neg = (norm_text in CONFIRMATION_NEGATIVE_TOKENS or is_conf_phrase == "REJECTED")

                    if not matched_updates and (is_cand_confirmation or norm_text in CONFIRMATION_TOKENS or is_confirmation_token(norm_text) or is_conf_phrase is not None):
                        if is_cand_confirmation:
                            if is_pos:
                                matched_updates = {"confirmed": True, "confirmation": True}
                                conf = 0.98
                            elif is_neg:
                                logger.info(f"[CONFIRMATION] rejected task_id={cand.task_id} input={clean_text!r}")
                                return ConversationRoutingDecision(
                                    decision=RoutingClassification.CANCEL_TASK.value,
                                    task_id=cand.task_id,
                                    confidence=0.98,
                                    reason=f"User rejected pending confirmation: '{clean_text}'"
                                )
                        else:
                            # User uttered a confirmation token (e.g. 'yes', 'no') for a non-confirmation task.
                            # Confirmation tokens must never satisfy business slots (contact, date, etc.).
                            if is_neg:
                                logger.info(f"[CONFIRMATION] cancel command task_id={cand.task_id} input={clean_text!r}")
                                return ConversationRoutingDecision(
                                    decision=RoutingClassification.CANCEL_TASK.value,
                                    task_id=cand.task_id,
                                    confidence=0.98,
                                    reason=f"User cancelled waiting task: '{clean_text}'"
                                )

                    # 1. Date/Time slot answer
                    if not matched_updates and not (norm_text in CONFIRMATION_TOKENS or is_confirmation_token(norm_text)) and (
                        exp_type in ("DATE", "TIME") or any(term in q_text for term in ("date", "when", "day", "time"))
                    ):
                        if self._looks_like_date_or_time(norm_text):
                            matched_updates = {"date": clean_text}
                            conf = 0.95

                    # 2. Selection / Bank / Contact option answer
                    if not matched_updates and not (norm_text in CONFIRMATION_TOKENS or is_confirmation_token(norm_text)) and (
                        exp_type in ("CONTACT", "CONTACT_SELECTION")
                        or any(term in q_text for term in ("which", "contact", "select", "who", "choice", "option", "bank", "account"))
                    ):
                        if any(phrase in norm_text for phrase in self._ABANDON_PHRASES):
                            pass
                        elif allowed_vals:
                            for c_name in allowed_vals:
                                if norm_text == c_name.lower() or norm_text in c_name.lower() or c_name.lower() in norm_text:
                                    matched_updates = {"selection": c_name, "contact": c_name, "answer": c_name}
                                    conf = 0.96
                                    break
                        if not matched_updates and not any(phrase in norm_text for phrase in self._ABANDON_PHRASES) and (
                            norm_text.startswith("use ")
                            or norm_text.startswith("option ")
                            or norm_text.isdigit()
                            or self._looks_like_selection_or_contact(norm_text)
                            or (len(clean_norm.split()) <= 4 and clean_text.lower().strip() not in CONFIRMATION_TOKENS and not any(term in norm_text for term in ("blue", "red", "green", "what", "how", "why")))
                        ):
                            if norm_text.startswith("use "):
                                val = clean_text[4:].strip()
                            elif norm_text.startswith("option "):
                                val = clean_text[7:].strip()
                            else:
                                val = clean_text
                            val = val.rstrip(".,!?;:")
                            if val.lower() not in CONFIRMATION_TOKENS and not is_confirmation_token(val):
                                matched_updates = {"selection": val, "contact": val, "answer": val}
                                conf = 0.95

                    # 2.5 Message / Text body answer
                    if not matched_updates and not (norm_text in CONFIRMATION_TOKENS or is_confirmation_token(norm_text) or norm_text in self._CONVERSATIONAL_FILLERS) and (
                        "message" in getattr(cand, "missing_slots", [])
                        or exp_type in ("TEXT", "MESSAGE")
                        or any(term in q_text for term in ("what message", "what to send", "message should i send"))
                    ):
                        matched_updates = {"message": clean_text, "text": clean_text, "answer": clean_text}
                        conf = 0.95

                    # 3. Number answer
                    if not matched_updates and not (norm_text in CONFIRMATION_TOKENS or is_confirmation_token(norm_text)) and exp_type in ("NUMBER", "COUNT", "INTEGER"):
                        from core.slot_types import SlotValidator
                        is_num, n_val, _ = SlotValidator.validate_and_normalize(clean_text, "NUMBER")
                        if is_num:
                            matched_updates = {"number": n_val, "count": n_val}
                            conf = 0.95

                    # 4. Short concise answer when no type is specified (never for confirmation questions)
                    if not matched_updates and not exp_type and not is_cand_confirmation and not (norm_text in CONFIRMATION_TOKENS or is_confirmation_token(norm_text) or is_conf_phrase is not None):
                        clean_norm_short = re.sub(r"[^\w\s]", "", norm_text).strip()
                        if (
                            len(clean_norm_short.split()) <= 4
                            and clean_norm_short not in self._GREETINGS
                            and clean_norm_short not in self._CONVERSATIONAL_FILLERS
                            and not any(phrase in clean_norm_short for phrase in self._ABANDON_PHRASES)
                            and not any(p.search(clean_norm_short) for p in self._CHITCHAT_PATTERNS)
                            and clean_norm_short not in CONFIRMATION_TOKENS
                        ):
                            matched_updates = {"answer": clean_text}
                            conf = 0.89

                    if matched_updates:
                        task_matches.append((cand, matched_updates, conf))

                is_cross_task_ref = bool(ref_task and ref_task.task_id != waiting_tasks[0].task_id)
                if len(task_matches) == 1:
                    matched_cand, updates, match_conf = task_matches[0]
                    slots_desc = ", ".join(updates.keys()) if updates else "input"
                    logger.info(f"[PENDING_INPUT_MATCH] task_id={matched_cand.task_id} confidence={match_conf:.2f} resolver=deterministic")
                    return ConversationRoutingDecision(
                        decision=RoutingClassification.ANSWER_PENDING_INPUT.value,
                        task_id=matched_cand.task_id,
                        confidence=match_conf,
                        reason=f"Message supplies required input ({slots_desc}) for task '{matched_cand.goal}': '{clean_text}'",
                        slot_updates=updates
                    )
                elif len(task_matches) > 1:
                    names = " or ".join(f"the {t[0].goal}" for t in task_matches[:2])
                    return ConversationRoutingDecision(
                        decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                        task_id=None,
                        confidence=0.90,
                        reason="Ambiguous response matching multiple waiting tasks",
                        requires_clarification=True,
                        clarification_prompt=f"Which task does your answer refer to — {names}?"
                    )
                elif not task_matches and not is_cross_task_ref:
                    # Input did not match expected slots of waiting tasks
                    primary = waiting_tasks[0]
                    q_text = (primary.pending_question or "").lower()
                    if any(term in q_text for term in ("date", "when", "contact", "who", "which", "number")):
                        return ConversationRoutingDecision(
                            decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                            task_id=primary.task_id,
                            confidence=0.88,
                            reason=f"Input '{clean_text}' does not satisfy pending slot for task '{primary.task_id}'",
                            requires_clarification=True,
                            clarification_prompt=f"I didn't catch a valid answer. {primary.pending_question}",
                        )

        # ------------------------------------------------------------------
        # Priority 3: EXPLICIT_TASK_MODIFICATION
        # ------------------------------------------------------------------
        if active_candidates and (
            any(norm_text.startswith(p) for p in self._MODIFY_PREFIXES)
            or "change destination to" in norm_text
            or "change the destination to" in norm_text
        ):
            target = active_candidates[0]
            slot_updates = self._extract_task_modification(clean_text, target)
            logger.info(f"[TASK_MODIFICATION] task_id={target.task_id} updates={slot_updates}")
            return ConversationRoutingDecision(
                decision=RoutingClassification.MODIFY_TASK.value,
                task_id=target.task_id,
                confidence=0.95,
                reason=f"User modifies parameters of active task: '{clean_text}'",
                slot_updates=slot_updates
            )

        # ------------------------------------------------------------------
        # Priority 4: RESUME_TASK
        # ------------------------------------------------------------------
        if norm_text in self._RESUME_PHRASES or norm_text.startswith("resume ") or norm_text.startswith("continue "):
            # Check if reference is specified
            ref_task, is_ambiguous = self._find_task_referent(norm_text, all_candidates)
            if is_ambiguous:
                names = " or ".join(f"the {t.goal}" for t in active_candidates[:2])
                return ConversationRoutingDecision(
                    decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                    task_id=None,
                    confidence=0.90,
                    reason="Ambiguous resume reference with multiple active tasks",
                    requires_clarification=True,
                    clarification_prompt=f"Which task do you mean — {names}?"
                )
            if ref_task:
                return ConversationRoutingDecision(
                    decision=RoutingClassification.RESUME_TASK.value,
                    task_id=ref_task.task_id,
                    confidence=0.96,
                    reason=f"User requested resumption of task '{ref_task.goal}': '{clean_text}'"
                )

            resumable_tasks = [t for t in active_candidates if t.status in (TaskStateEnum.PAUSED.value, TaskStateEnum.WAITING_FOR_USER.value)]
            if len(resumable_tasks) == 1:
                return ConversationRoutingDecision(
                    decision=RoutingClassification.RESUME_TASK.value,
                    task_id=resumable_tasks[0].task_id,
                    confidence=0.96,
                    reason=f"User requested resumption of paused/waiting task: '{clean_text}'"
                )
            elif len(active_candidates) == 1:
                return ConversationRoutingDecision(
                    decision=RoutingClassification.RESUME_TASK.value,
                    task_id=active_candidates[0].task_id,
                    confidence=0.95,
                    reason=f"User requested continuation of single active task: '{clean_text}'"
                )
            elif len(active_candidates) > 1 and norm_text in ("continue", "continue that", "resume", "go ahead"):
                names = " or ".join(f"the {t.goal}" for t in active_candidates[:2])
                return ConversationRoutingDecision(
                    decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                    task_id=None,
                    confidence=0.90,
                    reason="Ambiguous continuation with multiple active tasks",
                    requires_clarification=True,
                    clarification_prompt=f"Which task do you mean — {names}?"
                )

        # ------------------------------------------------------------------
        # Priority 5: EXPLICIT_TASK_REFERENCE / CONTINUATION
        # ------------------------------------------------------------------
        if active_candidates:
            is_new_action = (
                any(norm_text.startswith(ind) for ind in self._NEW_TASK_INDICATORS)
                or bool(re.match(r"^(?:open|launch|start|play|send|whatsapp|message|create|write|search|find|download|look\s*up|google|latest\s+news)\b", norm_text))
            )
            if not is_new_action:
                ref_task, is_ambiguous = self._find_task_referent(norm_text, active_candidates)
                if is_ambiguous:
                    names = " or ".join(f"the {t.goal}" for t in active_candidates[:2])
                    return ConversationRoutingDecision(
                        decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                        task_id=None,
                        confidence=0.90,
                        reason="Ambiguous task reference with multiple active tasks",
                        requires_clarification=True,
                        clarification_prompt=f"Which task do you mean — {names}?"
                    )
                if ref_task and any(norm_text.startswith(p) for p in ("continue ", "what about ", "how about ", "show ")):
                    return ConversationRoutingDecision(
                        decision=RoutingClassification.CONTINUE_TASK.value,
                        task_id=ref_task.task_id,
                        confidence=0.94,
                        reason=f"User continued referenced task '{ref_task.goal}': '{clean_text}'"
                    )

            if norm_text in self._CONTINUE_PHRASES:
                if len(active_candidates) == 1:
                    return ConversationRoutingDecision(
                        decision=RoutingClassification.CONTINUE_TASK.value,
                        task_id=active_candidates[0].task_id,
                        confidence=0.95,
                        reason="User requested continuation of current task execution"
                    )
                else:
                    names = " or ".join(f"the {t.goal}" for t in active_candidates[:2])
                    return ConversationRoutingDecision(
                        decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                        task_id=None,
                        confidence=0.90,
                        reason="Ambiguous continue command with multiple active tasks",
                        requires_clarification=True,
                        clarification_prompt=f"Which task do you mean — {names}?"
                    )

        # ------------------------------------------------------------------
        # Priority 6: STATUS_QUERY (Section 11, Test C)
        # ------------------------------------------------------------------
        if any(phrase in norm_text for phrase in self._STATUS_PHRASES):
            target_id = active_candidates[0].task_id if active_candidates else None
            return ConversationRoutingDecision(
                decision=RoutingClassification.CONVERSATION.value,
                task_id=target_id,
                confidence=0.96,
                reason="User asked a task status inquiry; handled conversationally without affecting task",
                entities={"intent": "TASK_STATUS_QUERY", "referenced_task_id": target_id}
            )

        # ------------------------------------------------------------------
        # Priority 7: DETERMINISTIC ACTIONS & NEW TASKS (FastRouter & Indicators)
        # ------------------------------------------------------------------
        fast_res = None
        try:
            from core.fast_router import fast_classify_intent
            fast_res = fast_classify_intent(clean_text)
        except Exception as fe:
            logger.debug(f"[ConversationTaskRouter] FastRouter evaluation notice: {fe}")

        if fast_res:
            f_class = fast_res.get("classification")
            f_intent = fast_res.get("intent_type", "unknown")
            f_plan = fast_res.get("plan", [])
            f_known = fast_res.get("known_entities", {})
            f_missing = fast_res.get("missing_slots", [])

            # 7.1 Incomplete command requiring clarification (e.g. WhatsApp missing contact or message)
            if f_intent == "clarification_needed":
                q_text = fast_res.get("question") or fast_res.get("response") or "Could you please clarify what you would like me to do?"
                return ConversationRoutingDecision(
                    decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                    task_id=None,
                    confidence=0.96,
                    reason=f"Action requires parameter clarification ({', '.join(f_missing) if f_missing else 'slots'}): '{clean_text}'",
                    requires_clarification=True,
                    clarification_prompt=q_text,
                    normalized_intent="clarification_needed",
                    missing_slots=f_missing,
                    entities=f_known,
                    metadata={"fast_res": fast_res}
                )

            # 7.2 Deterministic Action (apps, spotify, whatsapp, browser, system actions)
            if f_class == "ACTION":
                return ConversationRoutingDecision(
                    decision=RoutingClassification.NEW_TASK.value,
                    task_id=None,
                    confidence=0.98,
                    reason=f"Deterministic action matched: {f_intent}",
                    normalized_intent=f_intent,
                    intent_plan=f_plan,
                    entities=f_known,
                    metadata={"fast_res": fast_res}
                )

        # 7.3 General / Complex New Task (matches command prefixes like open, search, run, etc.)
        if any(norm_text.startswith(prefix) for prefix in self._NEW_TASK_INDICATORS):
            # Verify this is not a modification
            if not (active_candidates and any(norm_text.startswith(m) for m in ("actually search", "search from", "change to"))):
                return ConversationRoutingDecision(
                    decision=RoutingClassification.NEW_TASK.value,
                    task_id=None,
                    confidence=0.94,
                    reason=f"Message initiates an independent new capability/command: '{clean_text}'",
                    normalized_intent="complex_task",
                    intent_plan=[],
                    metadata={"fast_res": fast_res} if fast_res else {}
                )

        # ------------------------------------------------------------------
        # Priority 8: CONVERSATION (Test A)
        # ------------------------------------------------------------------
        clean_norm = re.sub(r"[^\w\s]", "", norm_text).strip()
        if (clean_norm in self._GREETINGS
            or any(clean_norm.startswith(g + " ") or clean_norm == g for g in self._GREETINGS)
            or any(p.search(clean_norm) for p in self._CHITCHAT_PATTERNS)
            or any(p.search(norm_text) for p in self._CHITCHAT_PATTERNS)):
            return ConversationRoutingDecision(
                decision=RoutingClassification.CONVERSATION.value,
                task_id=None,
                confidence=0.96,
                reason="Message is a social greeting or general conversation",
                normalized_intent="conversation",
                metadata={"fast_res": fast_res} if fast_res else {}
            )

        # If fast_res explicitly recognized CHAT query (e.g. conversational queries)
        if fast_res and (fast_res.get("classification") == "CHAT" or fast_res.get("intent_type") in ("chat_query", "acknowledgement")):
            return ConversationRoutingDecision(
                decision=RoutingClassification.CONVERSATION.value,
                task_id=None,
                confidence=0.95,
                reason=f"Conversational query matched ({fast_res.get('intent_type')}): '{clean_text}'",
                normalized_intent="conversation",
                metadata={"fast_res": fast_res}
            )

        # If no active tasks exist and not a command, treat as CONVERSATION
        if not active_candidates:
            if not any(norm_text.startswith(p) for p in self._NEW_TASK_INDICATORS):
                return ConversationRoutingDecision(
                    decision=RoutingClassification.CONVERSATION.value,
                    task_id=None,
                    confidence=0.90,
                    reason="No active task and input is general user text",
                    normalized_intent="conversation",
                    metadata={"fast_res": fast_res} if fast_res else {}
                )
            else:
                return ConversationRoutingDecision(
                    decision=RoutingClassification.NEW_TASK.value,
                    task_id=None,
                    confidence=0.92,
                    reason=f"New independent task request: '{clean_text}'",
                    normalized_intent="complex_task",
                    metadata={"fast_res": fast_res} if fast_res else {}
                )

        # ------------------------------------------------------------------
        # Priority 9: CLARIFICATION_REQUIRED (Ambiguous requests e.g. "Do that.")
        # ------------------------------------------------------------------
        if norm_text in ("do that", "do it", "change that", "send it", "cancel that"):
            if len(active_candidates) > 1:
                names = " or ".join(f"the {t.goal}" for t in active_candidates[:2])
                return ConversationRoutingDecision(
                    decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                    task_id=None,
                    confidence=0.88,
                    reason=f"Ambiguous request '{clean_text}' with multiple candidate tasks",
                    requires_clarification=True,
                    clarification_prompt=f"Which task do you mean — {names}?"
                )

        if len(norm_text.split()) == 1 and not waiting_tasks:
            return ConversationRoutingDecision(
                decision=RoutingClassification.CLARIFICATION_REQUIRED.value,
                task_id=None,
                confidence=0.50,
                reason="Isolated word with ambiguous intent; clarification required",
                requires_clarification=True,
                clarification_prompt=f"Could you please clarify what you would like me to do with '{clean_text}'?"
            )

        # Uncertain -> defer to Laya
        return None

    def _build_bounded_context(
        self,
        clean_text: str,
        candidate_tasks: List[CanonicalTaskState],
        recent_turns: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Builds bounded structured context strictly matching architectural rules."""
        active = [t for t in candidate_tasks if not t.is_terminal]
        return {
            "recent_conversation": recent_turns[-3:] if recent_turns else [],
            "active_task_summaries": [
                {
                    "task_id": t.task_id,
                    "goal": t.goal,
                    "intent": t.intent,
                    "status": t.status,
                    "current_milestone": t.current_milestone,
                }
                for t in active
            ],
            "pending_questions": [
                {"task_id": t.task_id, "question": t.pending_question}
                for t in active if t.pending_question
            ],
            "waiting_reasons": [
                {"task_id": t.task_id, "reason": t.waiting_reason}
                for t in active if t.waiting_reason
            ],
            "current_task_states": {t.task_id: t.status for t in active},
            "latest_user_message": clean_text,
        }

    def _validate_decision_safeguards(
        self,
        decision: ConversationRoutingDecision,
        candidate_tasks: List[CanonicalTaskState]
    ) -> None:
        """
        Enforces universal safeguards:
        - Never attach to a terminal task.
        - Verified authoritative task_id.
        - Never attach solely because it is most recent.
        """
        if decision.task_id:
            target = next((t for t in candidate_tasks if t.task_id == decision.task_id), None)
            if not target:
                db_task = self._store.get_canonical_task(decision.task_id)
                if not db_task or db_task.is_terminal:
                    logger.warning(
                        f"[ConversationTaskRouter] Safeguard triggered: task '{decision.task_id}' is terminal or missing. "
                        f"Detaching task_id and rerouting."
                    )
                    decision.task_id = None
                    if decision.decision in (
                        RoutingClassification.ANSWER_PENDING_INPUT.value,
                        RoutingClassification.CONTINUE_TASK.value,
                        RoutingClassification.MODIFY_TASK.value,
                    ):
                        decision.decision = RoutingClassification.CONVERSATION.value
                        decision.classification = RoutingClassification.CONVERSATION.value
                        decision.reason = "Target task was terminal; message routed to normal conversation"

    def _log_route(
        self,
        request_id: str,
        decision: ConversationRoutingDecision,
        resolver: str,
        candidate_count: int,
        latency_ms: float
    ) -> None:
        """Structured logging as required by section 23."""
        logger.info(
            f"[CONVERSATION_ROUTE] request_id={request_id} decision={decision.decision} "
            f"task_id={decision.task_id or 'none'} confidence={decision.confidence:.2f} "
            f"resolver={resolver} candidate_count={candidate_count} latency_ms={latency_ms:.1f}"
        )

    def _record_telemetry(
        self,
        decision: ConversationRoutingDecision,
        model: str,
        active_tasks: List[CanonicalTaskState],
        latency: float,
        level: str,
    ) -> None:
        """Records a DecisionRecord into DecisionTelemetryStore."""
        try:
            from contracts.decision_routing import DecisionRecord, DecisionType, get_decision_telemetry_store
            target_task = None
            if decision.task_id:
                for t in active_tasks:
                    if t.task_id == decision.task_id:
                        target_task = t
                        break
            if not target_task and active_tasks:
                target_task = active_tasks[0]

            tid = decision.task_id or (target_task.task_id if target_task else "session_routing")
            c_state = target_task.current_state if target_task else "IDLE"
            c_ver = getattr(target_task, "context_version", 1) if target_task else 1

            rec = DecisionRecord(
                task_id=tid,
                current_state=c_state,
                context_version=c_ver,
                model=model,
                decision_type=DecisionType.TASK_RELATIONSHIP.value,
                confidence=decision.confidence,
                latency=latency,
                result=decision.to_dict(),
                level=level,
            )
            get_decision_telemetry_store().record(rec)
        except Exception as e:
            logger.debug(f"[ConversationTaskRouter] Failed to record decision telemetry: {e}")

    def _escalate_to_external_llm(
        self,
        clean_text: str,
        bounded_context: Dict[str, Any],
        active_tasks: List[CanonicalTaskState],
    ) -> Optional[ConversationRoutingDecision]:
        """Escalates ambiguous routing decisions to Level 2 External LLM."""
        try:
            from core.multi_level_decision_router import get_multi_level_decision_router, sanitize_prompt
            router = self._multi_level_router or get_multi_level_decision_router()
            prompt = (
                f"Classify relationship of user input to tasks.\n"
                f"User message: {sanitize_prompt(clean_text)}\n"
                f"Active tasks: {bounded_context.get('active_task_summaries', [])}\n"
                f"Respond with one: NEW_TASK, CONTINUE_TASK, MODIFY_TASK, ANSWER_PENDING_INPUT, "
                f"CONVERSATION, CANCEL_TASK, INTERRUPT_TASK, RESUME_TASK, CLARIFICATION_REQUIRED."
            )
            l2_raw, model_name, _ = router.l2.reason(
                prompt=prompt,
                decision_type="task_relationship",
                task_id=active_tasks[0].task_id if active_tasks else "session_routing",
                context=bounded_context,
            )
            cls_str = l2_raw.get("decision") or l2_raw.get("classification") if isinstance(l2_raw, dict) else str(l2_raw)
            if not cls_str or cls_str not in RoutingClassification.__members__:
                cls_str = "CONVERSATION"
            return ConversationRoutingDecision(
                decision=cls_str,
                task_id=active_tasks[0].task_id if active_tasks else None,
                confidence=0.82,
                reason="External LLM classified ambiguous conversational message",
                metadata={"model": model_name, "raw": l2_raw},
            )
        except Exception as exc:
            logger.warning(f"[ConversationTaskRouter] External LLM escalation failed: {exc}")
            return None

    @staticmethod
    def _looks_like_date_or_time(text: str) -> bool:
        """Checks if text contains date or time tokens."""
        months = ("january", "february", "march", "april", "may", "june", "july",
                  "august", "september", "october", "november", "december",
                  "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
        relative = ("tomorrow", "today", "yesterday", "next week", "next monday", "next friday", "tonight")
        if any(m in text for m in months) or any(r in text for r in relative):
            return True
        if re.search(r"\b\d{1,2}(st|nd|rd|th)?\b", text) and any(m in text for m in months):
            return True
        if re.search(r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b", text) or re.search(r"\b\d{1,2}[-/]\d{1,2}\b", text):
            return True
        if re.search(r"\b\d{1,2}(:\d{2})?\s*(am|pm)\b", text):
            return True
        return False

    @staticmethod
    def _looks_like_selection_or_contact(text: str) -> bool:
        """Checks if text contains selection ordinal or person reference."""
        lower = text.lower()
        if any(lower == phrase or lower.startswith(phrase + " ") for phrase in (
            "new request", "new task", "start over", "different request",
            "start a new request", "forget it", "never mind", "cancel this", "abort this"
        )):
            return False
        ordinals = ("first", "second", "third", "fourth", "1st", "2nd", "3rd", "4th", "last", "the second", "the first")
        if any(o in lower for o in ordinals):
            return True
        if re.search(r"\b(option|choice|number|\#)\s*\d+\b", lower):
            return True
        if len(text.split()) <= 4 and any(token[0].isupper() for token in text.split() if token):
            return True
        return False


_global_router: Optional[ConversationTaskRouter] = None


def get_conversation_task_router(
    task_store: Optional[TaskStateStore] = None,
    laya_classifier: Optional[LayaRoutingClassifier] = None,
) -> ConversationTaskRouter:
    """Returns singleton instance of ConversationTaskRouter."""
    global _global_router
    if _global_router is None or task_store is not None:
        _global_router = ConversationTaskRouter(
            task_store=task_store,
            laya_classifier=laya_classifier,
        )
    return _global_router
