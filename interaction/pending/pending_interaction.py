"""
Centralized Pending Interaction Manager for Sam.

Tracks and manages multi-turn conversational interactions (e.g., clarification questions,
missing slot prompts) so that user follow-ups cleanly resume the active Goal rather than
being ingested as detached, conflicting tasks.
"""

import re
import time
import uuid
import threading
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, Tuple

from logs.logger import logger
from contracts.timeouts import get_default_user_response_timeout


# ---------------------------------------------------------------------------
# Question-type constants for structured pending interactions
# ---------------------------------------------------------------------------
QUESTION_TYPE_AMBIGUOUS_CONTACT = "AMBIGUOUS_CONTACT"
QUESTION_TYPE_GROUP_CONFIRMATION = "GROUP_CONFIRMATION"
QUESTION_TYPE_MISSING_PARAMETER = "MISSING_PARAMETER"
QUESTION_TYPE_CONFIRMATION = "CONFIRMATION"
QUESTION_TYPE_CLARIFICATION = "CLARIFICATION"


@dataclass
class PendingInteraction:
    goal_id: str
    task_id: Optional[str] = None
    workflow_id: Optional[str] = None
    request_id: Optional[str] = None
    session_id: str = "default_session"
    original_request: str = ""
    objective: str = ""
    question: str = ""
    prompt_question: str = ""
    missing_slots: List[str] = field(default_factory=list)
    required_slots: List[str] = field(default_factory=list)
    known_entities: Dict[str, Any] = field(default_factory=dict)
    
    # Extended typed fields
    required_inputs: List[str] = field(default_factory=list)
    resolved_inputs: Dict[str, Any] = field(default_factory=dict)
    missing_inputs: List[str] = field(default_factory=list)
    expected_input_types: Dict[str, str] = field(default_factory=dict)
    next_expected_input: Optional[str] = None
    next_expected_action: Optional[str] = None
    completion_criteria: str = ""
    ownership_state: str = "WAITING_FOR_USER"
    semantic_description: str = ""
    workflow_type: str = "GENERIC"

    action: Optional[str] = None
    current_state: str = "WAITING_FOR_USER"
    current_step: Optional[str] = None
    waiting_for: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    expires_at: float = field(default_factory=lambda: time.time() + get_default_user_response_timeout())
    status: str = "WAITING_FOR_USER"
    resolved: bool = False

    # ------------------------------------------------------------------
    # Explicit typed interaction context (new — Phase PIM hardening)
    # ------------------------------------------------------------------
    # Unique ID for this interaction (independent of goal_id / task_id)
    interaction_id: str = field(default_factory=lambda: f"pi_{uuid.uuid4().hex[:12]}")
    # Structural type of the pending question
    # One of: AMBIGUOUS_CONTACT, GROUP_CONFIRMATION, MISSING_PARAMETER, CONFIRMATION, CLARIFICATION
    question_type: str = QUESTION_TYPE_CLARIFICATION
    # For AMBIGUOUS_CONTACT: ordered list of candidate names shown to the user
    candidates: List[str] = field(default_factory=list)
    task_version: int = 1
    waiting_since: Optional[float] = None
    # Clarification continuity & record-version binding (Phase 11R-D WP4)
    user_id: str = "default_user"
    conversation_id: str = "default_conversation"
    original_operation: str = ""
    expected_record_version: Optional[int] = None
    expected_memory_id: Optional[str] = None
    expected_key: str = ""

    def __post_init__(self) -> None:
        if not self.prompt_question and self.question:
            self.prompt_question = self.question
        elif not self.question and self.prompt_question:
            self.question = self.prompt_question

        if not self.objective and self.original_request:
            self.objective = self.original_request
        elif not self.original_request and self.objective:
            self.original_request = self.objective

        if not self.required_slots and self.missing_slots:
            self.required_slots = list(self.missing_slots)

        if not self.required_inputs and self.required_slots:
            self.required_inputs = list(self.required_slots)
        elif not self.required_slots and self.required_inputs:
            self.required_slots = list(self.required_inputs)

        if not self.missing_inputs and self.missing_slots:
            self.missing_inputs = list(self.missing_slots)
        elif not self.missing_slots and self.missing_inputs:
            self.missing_slots = list(self.missing_inputs)

        if not self.resolved_inputs and self.known_entities:
            self.resolved_inputs = dict(self.known_entities)
        elif not self.known_entities and self.resolved_inputs:
            self.known_entities = dict(self.resolved_inputs)

        if not self.next_expected_input and self.waiting_for:
            self.next_expected_input = self.waiting_for
        elif not self.waiting_for and self.next_expected_input:
            self.waiting_for = self.next_expected_input

        if not self.next_expected_input and self.missing_inputs:
            self.next_expected_input = self.missing_inputs[0]

        if not self.expected_input_types and self.missing_inputs:
            from core.slot_types import SlotValidator
            for slot_name in self.missing_inputs:
                self.expected_input_types[slot_name] = SlotValidator.infer_slot_type(slot_name).value

    @property
    def is_expired(self) -> bool:
        return time.time() > self.expires_at

    def to_dict(self) -> Dict[str, Any]:
        """Serializes the PendingInteraction to a dictionary."""
        return {
            "goal_id": self.goal_id,
            "task_id": self.task_id,
            "workflow_id": self.workflow_id,
            "request_id": self.request_id,
            "session_id": self.session_id,
            "original_request": self.original_request,
            "objective": self.objective,
            "question": self.question,
            "prompt_question": self.prompt_question,
            "missing_slots": list(self.missing_slots),
            "required_slots": list(self.required_slots),
            "known_entities": dict(self.known_entities),
            "required_inputs": list(self.required_inputs),
            "resolved_inputs": dict(self.resolved_inputs),
            "missing_inputs": list(self.missing_inputs),
            "expected_input_types": dict(self.expected_input_types),
            "next_expected_input": self.next_expected_input,
            "next_expected_action": self.next_expected_action,
            "completion_criteria": self.completion_criteria,
            "ownership_state": self.ownership_state,
            "semantic_description": self.semantic_description,
            "workflow_type": self.workflow_type,
            "action": self.action,
            "current_state": self.current_state,
            "current_step": self.current_step,
            "waiting_for": self.waiting_for,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "status": self.status,
            "resolved": self.resolved,
            # Typed interaction fields
            "interaction_id": self.interaction_id,
            "question_type": self.question_type,
            "candidates": list(self.candidates),
            "task_version": self.task_version,
            "waiting_since": self.waiting_since,
            "user_id": self.user_id,
            "conversation_id": self.conversation_id,
            "original_operation": self.original_operation,
            "expected_record_version": self.expected_record_version,
            "expected_memory_id": self.expected_memory_id,
            "expected_key": self.expected_key,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PendingInteraction":
        """Deserializes a dictionary to a PendingInteraction."""
        if not data:
            return cls(goal_id="unknown")
        return cls(
            goal_id=data.get("goal_id", "unknown"),
            task_id=data.get("task_id"),
            workflow_id=data.get("workflow_id"),
            request_id=data.get("request_id"),
            session_id=data.get("session_id", "default_session"),
            original_request=data.get("original_request", ""),
            objective=data.get("objective", data.get("original_request", "")),
            question=data.get("question", ""),
            prompt_question=data.get("prompt_question", ""),
            missing_slots=list(data.get("missing_slots", [])),
            required_slots=list(data.get("required_slots", [])),
            known_entities=dict(data.get("known_entities", {})),
            required_inputs=list(data.get("required_inputs", data.get("required_slots", []))),
            resolved_inputs=dict(data.get("resolved_inputs", data.get("known_entities", {}))),
            missing_inputs=list(data.get("missing_inputs", data.get("missing_slots", []))),
            expected_input_types=dict(data.get("expected_input_types", {})),
            next_expected_input=data.get("next_expected_input", data.get("waiting_for")),
            next_expected_action=data.get("next_expected_action"),
            completion_criteria=data.get("completion_criteria", ""),
            ownership_state=data.get("ownership_state", "WAITING_FOR_USER"),
            semantic_description=data.get("semantic_description", ""),
            workflow_type=data.get("workflow_type", "GENERIC"),
            action=data.get("action"),
            current_state=data.get("current_state", "WAITING_FOR_USER"),
            current_step=data.get("current_step"),
            waiting_for=data.get("waiting_for"),
            created_at=float(data.get("created_at", time.time())),
            expires_at=float(data.get("expires_at", time.time() + get_default_user_response_timeout())),
            status=data.get("status", "WAITING_FOR_USER"),
            resolved=bool(data.get("resolved", False)),
            interaction_id=data.get("interaction_id") or f"pi_{uuid.uuid4().hex[:12]}",
            question_type=data.get("question_type", QUESTION_TYPE_CLARIFICATION),
            candidates=list(data.get("candidates", [])),
            task_version=int(data.get("task_version", 1)),
            waiting_since=float(data["waiting_since"]) if data.get("waiting_since") is not None else None,
            user_id=str(data.get("user_id") or "default_user"),
            conversation_id=str(data.get("conversation_id") or "default_conversation"),
            original_operation=str(data.get("original_operation") or ""),
            expected_record_version=(
                int(data["expected_record_version"])
                if data.get("expected_record_version") is not None
                else None
            ),
            expected_memory_id=data.get("expected_memory_id"),
            expected_key=str(data.get("expected_key") or ""),
        )

    def to_task_context(self) -> Any:
        from core.task_context import TaskContext
        return TaskContext.from_pending_interaction(self)

    @classmethod
    def from_task_context(cls, task_ctx: Any) -> "PendingInteraction":
        return task_ctx.to_pending_interaction()


class PendingInteractionManager:
    """Thread-safe singleton managing conversational clarification states per session."""

    _instance: Optional["PendingInteractionManager"] = None
    _class_lock = threading.Lock()

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending_by_session: Dict[str, PendingInteraction] = {}
        self._pending_by_task: Dict[str, PendingInteraction] = {}
        self._terminal_goal_ids: Dict[str, str] = {}

    @classmethod
    def get_instance(cls) -> "PendingInteractionManager":
        with cls._class_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @property
    def _pending(self) -> Optional[PendingInteraction]:
        """Backward-compatible property returning the most recent active pending interaction."""
        return self.get_active()

    def _expire_interaction(self, pending: PendingInteraction) -> None:
        """Helper to mark interaction expired and transition canonical task to EXPIRED."""
        pending.resolved = True
        pending.status = "EXPIRED"
        pending.current_state = "EXPIRED"
        target_id = pending.task_id or pending.goal_id
        logger.info(f"[USER_WAIT] expired task_id={target_id} interaction_id={pending.interaction_id}")
        if pending.task_id:
            try:
                from core.deadline_manager import get_deadline_manager
                from persistence.task_state_store import get_task_state_store
                store = get_task_state_store()
                ctask = store.get_canonical_task(pending.task_id)
                if ctask and ctask.status == "WAITING_FOR_USER":
                    get_deadline_manager().handle_user_response_timeout(ctask, store=store, reason="User response timeout expired")
            except Exception as e:
                logger.debug(f"[PendingInteractionManager] Expiration sync notice: {e}")

    def register(self, interaction: PendingInteraction) -> None:
        """Registers a new pending clarification interaction and indexes it semantically."""
        sid = interaction.session_id or "default_session"
        tid = interaction.task_id
        with self._lock:
            existing = self._pending_by_session.get(sid)
            if existing and not existing.is_expired and not existing.resolved:
                if (
                    existing.workflow_type in ("MEMORY_CLARIFICATION", "MEMORY_READ_CLARIFICATION")
                    and interaction.workflow_type in ("MEMORY_CLARIFICATION", "MEMORY_READ_CLARIFICATION")
                    and existing.goal_id != interaction.goal_id
                ):
                    existing.resolved = True
                    existing.status = "SUPERSEDED"
                    existing.current_state = "SUPERSEDED"
                    self._terminal_goal_ids[existing.goal_id] = "SUPERSEDED"
                    logger.info(
                        f"[PENDING] superseded interaction_id={existing.interaction_id} "
                        f"goal_id={existing.goal_id} by_goal={interaction.goal_id} session={sid}"
                    )
                elif existing.goal_id != interaction.goal_id and existing.task_id != interaction.task_id:
                    logger.info(
                        f"[PENDING] coexisting_clarification interaction_id={existing.interaction_id} "
                        f"task_id={existing.task_id} with new task_id={interaction.task_id}."
                    )
            self._pending_by_session[sid] = interaction
            if tid:
                self._pending_by_task[tid] = interaction
            pending_slot = interaction.next_expected_input or (interaction.missing_slots[0] if interaction.missing_slots else "clarification")
            logger.info(
                f"[WAITING_FOR_USER] task_id={tid or interaction.goal_id} "
                f"pending_input={pending_slot} checkpoint_id={interaction.interaction_id} "
                f"task_version={interaction.task_version}"
            )
            logger.info(
                f"[USER_WAIT] task_id={tid or interaction.goal_id} deadline={interaction.expires_at:.2f}"
            )
            logged_q = (
                "[MEMORY_CLARIFICATION_PROMPT]"
                if interaction.workflow_type in ("MEMORY_CLARIFICATION", "MEMORY_READ_CLARIFICATION")
                else interaction.question
            )
            logger.info(
                f"[PENDING] created "
                f"interaction_id={interaction.interaction_id} "
                f"goal_id={interaction.goal_id} "
                f"task_id={interaction.task_id} "
                f"question_type={interaction.question_type} "
                f"session_id={sid} "
                f"missing_slots={interaction.missing_slots} "
                f"candidates={interaction.candidates} "
                f"question={logged_q!r}"
            )
        try:
            from core.task_context_index import get_task_context_index
            get_task_context_index().index_task(interaction)
        except Exception as e:
            logger.debug(f"[PendingInteraction] Indexing error (ignored): {e}")

    def get_by_task_id(self, task_id: str) -> Optional[PendingInteraction]:
        """Returns the active pending interaction for a specific task_id if present and active."""
        if not task_id:
            return None
        with self._lock:
            pending = self._pending_by_task.get(task_id)
            if pending is None:
                # Check session-based entries as fallback
                for p in self._pending_by_session.values():
                    if p.task_id == task_id or p.goal_id == task_id:
                        pending = p
                        break
            if pending is None:
                return None
            if pending.is_expired or pending.resolved or pending.status in ("RESOLVED", "CANCELLED", "COMPLETED", "SUCCEEDED", "FAILED", "SESSION_ENDED", "EXPIRED"):
                if pending.is_expired and pending.status not in ("EXPIRED", "RESOLVED", "CANCELLED"):
                    self._expire_interaction(pending)
                self._pending_by_task.pop(task_id, None)
                return None
            return pending

    def get_all_active(self, session_id: Optional[str] = None) -> List[PendingInteraction]:
        """Returns all currently active non-expired, non-terminal pending interactions."""
        with self._lock:
            active_list: List[PendingInteraction] = []
            seen_ids = set()
            all_candidates = list(self._pending_by_task.values()) + list(self._pending_by_session.values())
            for pending in all_candidates:
                if pending.interaction_id in seen_ids:
                    continue
                seen_ids.add(pending.interaction_id)
                if session_id and pending.session_id and pending.session_id != session_id:
                    continue
                if not (pending.is_expired or pending.resolved or pending.status in ("RESOLVED", "CANCELLED", "COMPLETED", "SUCCEEDED", "FAILED", "SESSION_ENDED", "EXPIRED")):
                    active_list.append(pending)
                elif pending.is_expired and pending.status not in ("EXPIRED", "RESOLVED", "CANCELLED"):
                    self._expire_interaction(pending)
            active_list.sort(key=lambda p: p.created_at, reverse=True)
            return active_list

    def _is_active_entry(self, pending: Optional[PendingInteraction]) -> bool:
        if pending is None:
            return False
        return not (
            pending.is_expired
            or pending.resolved
            or pending.status in (
                "RESOLVED", "CANCELLED", "COMPLETED", "SUCCEEDED",
                "FAILED", "SESSION_ENDED", "EXPIRED", "ABANDONED", "SUPERSEDED",
            )
        )

    def _cleanup_if_inactive(self, sid: str, pending: Optional[PendingInteraction]) -> Optional[PendingInteraction]:
        if pending is None:
            return None
        if self._is_active_entry(pending):
            return pending
        if pending.is_expired and pending.status not in ("EXPIRED", "RESOLVED", "CANCELLED", "ABANDONED", "SUPERSEDED"):
            self._expire_interaction(pending)
        logger.debug(f"[PendingInteraction] Active interaction for goal_id={pending.goal_id} in session={sid} is terminal/expired.")
        self._pending_by_session.pop(sid, None)
        if pending.task_id:
            self._pending_by_task.pop(pending.task_id, None)
        return None

    def get_active(
        self,
        session_id: Optional[str] = None,
        *,
        linked_session_ids: Optional[List[str]] = None,
        user_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
    ) -> Optional[PendingInteraction]:
        """Returns active pending interaction for session_id or explicitly linked logical-conversation sessions."""
        with self._lock:
            if session_id:
                active_direct = self._cleanup_if_inactive(session_id, self._pending_by_session.get(session_id))
                if active_direct is not None:
                    if not user_id or not active_direct.user_id or active_direct.user_id == user_id:
                        return active_direct

                # Linked logical-conversation sessions (e.g. VOICE sess_... <-> desktop TEXT default_session)
                cand_sessions: List[str] = []
                for lsid in (linked_session_ids or []):
                    if lsid and lsid != session_id and lsid not in cand_sessions:
                        cand_sessions.append(lsid)
                if session_id != "default_session" and "default_session" not in cand_sessions:
                    cand_sessions.append("default_session")
                for csid in cand_sessions:
                    cp = self._cleanup_if_inactive(csid, self._pending_by_session.get(csid))
                    if cp is None:
                        continue
                    if user_id and cp.user_id and cp.user_id != user_id:
                        continue
                    if (
                        csid in (linked_session_ids or [])
                        or (
                            conversation_id
                            and conversation_id != "default_conversation"
                            and cp.conversation_id == conversation_id
                        )
                    ):
                        return cp
                return None
            else:
                active_list = list(self._pending_by_session.values())
                if not active_list:
                    return None
                active_list.sort(key=lambda p: p.created_at, reverse=True)
                for pending in active_list:
                    checked = self._cleanup_if_inactive(pending.session_id, pending)
                    if checked is not None:
                        return checked
                return None

    def is_goal_active(self, goal_id: str, session_id: Optional[str] = None) -> Tuple[bool, str]:
        """Checks whether a specific pending goal_id is still active (unresolved & not terminal)."""
        if not goal_id:
            return False, "MISSING_GOAL_ID"
        with self._lock:
            if goal_id in self._terminal_goal_ids:
                return False, self._terminal_goal_ids[goal_id]
            candidates = (
                [self._pending_by_session.get(session_id)]
                if session_id and session_id in self._pending_by_session
                else list(self._pending_by_session.values()) + list(self._pending_by_task.values())
            )
            for p in candidates:
                if p is not None and (p.goal_id == goal_id or p.task_id == goal_id):
                    if self._is_active_entry(p):
                        return True, p.status
                    return False, p.status
            return False, "NOT_FOUND"

    def resolve(
        self,
        goal_id: Optional[str] = None,
        session_id: Optional[str] = None,
        task_id: Optional[str] = None,
        user_response: Any = None
    ) -> bool:
        """Marks the pending interaction for goal_id or task_id as resolved. Returns True if an active entry transitioned."""
        transitioned = False
        with self._lock:
            if goal_id in self._pending_by_session and session_id is None:
                session_id = goal_id
                goal_id = None
            target_id = task_id or goal_id or ""
            if target_id and target_id in self._terminal_goal_ids:
                return False

            sessions_to_check = [session_id] if session_id and session_id in self._pending_by_session else list(self._pending_by_session.keys())
            if target_id and session_id:
                for sid in list(self._pending_by_session.keys()):
                    if sid not in sessions_to_check:
                        sessions_to_check.append(sid)
            for sid in sessions_to_check:
                pending = self._pending_by_session.get(sid)
                if pending and (
                    (target_id and (pending.goal_id == target_id or pending.task_id == target_id))
                    or (task_id and pending.task_id == task_id)
                    or (goal_id and pending.goal_id == goal_id)
                ):
                    if self._is_active_entry(pending):
                        transitioned = True
                    pending.resolved = True
                    pending.status = "RESOLVED"
                    pending.current_state = "RESOLVED"
                    if pending.goal_id:
                        self._terminal_goal_ids[pending.goal_id] = "RESOLVED"
                    logger.info(
                        f"[PENDING] resolved "
                        f"interaction_id={pending.interaction_id} "
                        f"goal_id={pending.goal_id} session={sid}"
                    )
                    self._pending_by_session.pop(sid, None)
                    if pending.task_id:
                        self._pending_by_task.pop(pending.task_id, None)
            if target_id and target_id in self._pending_by_task:
                p = self._pending_by_task.pop(target_id)
                if self._is_active_entry(p):
                    transitioned = True
                p.resolved = True
                p.status = "RESOLVED"
                p.current_state = "RESOLVED"
                if p.goal_id:
                    self._terminal_goal_ids[p.goal_id] = "RESOLVED"
            if task_id and task_id in self._pending_by_task:
                p = self._pending_by_task.pop(task_id)
                if self._is_active_entry(p):
                    transitioned = True
                p.resolved = True
                p.status = "RESOLVED"
                p.current_state = "RESOLVED"
                if p.goal_id:
                    self._terminal_goal_ids[p.goal_id] = "RESOLVED"
            if len(self._terminal_goal_ids) > 512:
                oldest = next(iter(self._terminal_goal_ids))
                self._terminal_goal_ids.pop(oldest, None)
        try:
            from core.task_context_index import get_task_context_index
            get_task_context_index().remove_task(target_id)
        except Exception:
            pass
        return transitioned

    def cancel(
        self,
        goal_id: Optional[str] = None,
        session_id: Optional[str] = None,
        task_id: Optional[str] = None,
        reason: str = ""
    ) -> None:
        """Cancels the pending interaction for goal_id or task_id."""
        with self._lock:
            if goal_id in self._pending_by_session and session_id is None:
                session_id = goal_id
                goal_id = None
            target_id = task_id or goal_id or ""

            sessions_to_check = [session_id] if session_id and session_id in self._pending_by_session else list(self._pending_by_session.keys())
            if target_id and session_id:
                for sid in list(self._pending_by_session.keys()):
                    if sid not in sessions_to_check:
                        sessions_to_check.append(sid)
            for sid in sessions_to_check:
                pending = self._pending_by_session.get(sid)
                if pending and (
                    (target_id and (pending.goal_id == target_id or pending.task_id == target_id))
                    or (task_id and pending.task_id == task_id)
                    or (goal_id and pending.goal_id == goal_id)
                ):
                    pending.resolved = True
                    pending.status = "CANCELLED"
                    pending.current_state = "CANCELLED"
                    if pending.goal_id:
                        self._terminal_goal_ids[pending.goal_id] = "CANCELLED"
                    logger.info(
                        f"[PENDING] cancelled "
                        f"interaction_id={pending.interaction_id} "
                        f"goal_id={pending.goal_id} session={sid} reason={reason}"
                    )
                    self._pending_by_session.pop(sid, None)
                    if pending.task_id:
                        self._pending_by_task.pop(pending.task_id, None)
            if target_id and target_id in self._pending_by_task:
                p = self._pending_by_task.pop(target_id)
                p.resolved = True
                p.status = "CANCELLED"
                p.current_state = "CANCELLED"
            if task_id and task_id in self._pending_by_task:
                p = self._pending_by_task.pop(task_id)
                p.resolved = True
                p.status = "CANCELLED"
                p.current_state = "CANCELLED"
            logger.info(f"[USER_WAIT] cancelled task_id={target_id} reason='{reason}'")
        try:
            from core.task_context_index import get_task_context_index
            get_task_context_index().remove_task(target_id)
        except Exception:
            pass

    def abandon(
        self,
        goal_id: Optional[str] = None,
        session_id: Optional[str] = None,
        task_id: Optional[str] = None,
        reason: str = "user_abandoned"
    ) -> None:
        """Explicitly abandons the pending interaction and clears associated state."""
        with self._lock:
            if goal_id in self._pending_by_session and session_id is None:
                session_id = goal_id
                goal_id = None
            target_id = task_id or goal_id or ""

            sessions_to_check = [session_id] if session_id and session_id in self._pending_by_session else list(self._pending_by_session.keys())
            if target_id and session_id:
                for sid in list(self._pending_by_session.keys()):
                    if sid not in sessions_to_check:
                        sessions_to_check.append(sid)
            for sid in sessions_to_check:
                pending = self._pending_by_session.get(sid)
                if pending and (
                    (target_id and (pending.goal_id == target_id or pending.task_id == target_id))
                    or (task_id and pending.task_id == task_id)
                    or (goal_id and pending.goal_id == goal_id)
                    or (not target_id)
                ):
                    pending.resolved = True
                    pending.status = "ABANDONED"
                    pending.current_state = "ABANDONED"
                    logger.info(
                        f"[PENDING] abandoned "
                        f"interaction_id={pending.interaction_id} "
                        f"goal_id={pending.goal_id} session={sid} reason={reason}"
                    )
                    self._pending_by_session.pop(sid, None)
                    if pending.task_id:
                        self._pending_by_task.pop(pending.task_id, None)
            if target_id and target_id in self._pending_by_task:
                p = self._pending_by_task.pop(target_id)
                p.resolved = True
                p.status = "ABANDONED"
                p.current_state = "ABANDONED"
            if task_id and task_id in self._pending_by_task:
                p = self._pending_by_task.pop(task_id)
                p.resolved = True
                p.status = "ABANDONED"
                p.current_state = "ABANDONED"
            logger.info(f"[USER_WAIT] abandoned task_id={target_id} reason='{reason}'")
        try:
            from core.task_context_index import get_task_context_index
            get_task_context_index().remove_task(target_id)
        except Exception:
            pass

    def on_session_end(self, session_id: Optional[str] = None) -> None:
        """Immediately releases ownership and clears active pending interactions on session termination."""
        with self._lock:
            if session_id:
                pending = self._pending_by_session.pop(session_id, None)
                if pending:
                    logger.info(f"[PendingInteraction] Session {session_id} ended. Releasing ownership for goal_id={pending.goal_id}.")
                    pending.resolved = True
                    pending.status = "SESSION_ENDED"
                    pending.current_state = "SESSION_ENDED"
                    if pending.task_id:
                        self._pending_by_task.pop(pending.task_id, None)
            else:
                for sid, pending in list(self._pending_by_session.items()):
                    pending.resolved = True
                    pending.status = "SESSION_ENDED"
                    pending.current_state = "SESSION_ENDED"
                self._pending_by_session.clear()
                self._pending_by_task.clear()

    def clear(self, session_id: Optional[str] = None) -> None:
        """Clears any pending interaction."""
        with self._lock:
            if session_id:
                p = self._pending_by_session.pop(session_id, None)
                if p and p.task_id:
                    self._pending_by_task.pop(p.task_id, None)
            else:
                self._pending_by_session.clear()
                self._pending_by_task.clear()

    def try_resolve_follow_up(self, input_text: str, session_id: Optional[str] = None) -> Tuple[bool, Optional[PendingInteraction], Dict[str, Any]]:
        """
        Attempts to resolve an active pending interaction with the user's input.
        Delegates task ownership decision directly to the central Orchestrator.

        Returns:
            (is_follow_up, pending_interaction, filled_slots)
        """
        pending = self.get_active(session_id=session_id)
        if not pending:
            return False, None, {}

        logger.info(
            f"[PENDING] awaiting_response "
            f"interaction_id={pending.interaction_id} "
            f"goal_id={pending.goal_id} "
            f"question_type={pending.question_type} "
            f"input={input_text!r}"
        )

        try:
            from orchestration.orchestrator import get_orchestrator
            orchestrator = get_orchestrator()
            belongs, filled_slots, reason = orchestrator.evaluate_task_ownership(input_text, pending)
            if reason == "CANCEL":
                logger.info(
                    f"[PENDING] cancelled "
                    f"interaction_id={pending.interaction_id} "
                    f"goal_id={pending.goal_id} reason=user_cancel"
                )
                self.cancel(pending.goal_id, session_id=session_id)
                return False, None, {}
            if belongs and filled_slots:
                logger.info(
                    f"[PENDING] response_received "
                    f"interaction_id={pending.interaction_id} "
                    f"goal_id={pending.goal_id} "
                    f"filled={filled_slots} reason={reason}"
                )
                return True, pending, filled_slots
        except Exception as e:
            logger.warning(f"[PendingInteraction] Error in orchestrator task ownership evaluation: {e}")

        return False, None, {}


def get_pending_interaction_manager() -> PendingInteractionManager:
    return PendingInteractionManager.get_instance()


def reset_pending_interaction_manager() -> None:
    """Resets the PendingInteractionManager singleton (for lifecycle/test isolation)."""
    PendingInteractionManager._instance = None
