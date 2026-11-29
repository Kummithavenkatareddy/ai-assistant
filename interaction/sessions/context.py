"""
Scoped Context contracts for Sam V2.

Strictly separates:
1. Global Conversation Context
2. Turn Context
3. Task-Specific Context
4. Agent Reasoning Context
"""

import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional, Tuple
from contracts.execution_identity import generate_session_id, generate_turn_id, generate_task_id


@dataclass
class SessionContext:
    """
    Global long-lived conversation context.
    Persists across multiple turns and active task graphs.
    Authoritative provider-independent session state container for Buddy.
    """
    session_id: str = field(default_factory=generate_session_id)
    conversation_id: str = field(default_factory=lambda: "")
    user_name: str = "User"
    user_id: Optional[str] = None
    active_project: str = "global"
    started_at: float = field(default_factory=time.time)
    created_at: float = field(default_factory=time.time)
    last_activity_at: Optional[float] = None
    turn_index: int = 0
    current_state: str = "IDLE"
    active_task_id: Optional[str] = None
    pending_interaction: Optional[Dict[str, Any]] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    active_task_ids: List[str] = field(default_factory=list)
    active_graph_ids: List[str] = field(default_factory=list)
    pending_confirmations: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    recent_entities: Dict[str, Any] = field(default_factory=dict)
    recent_tool_results: List[Dict[str, Any]] = field(default_factory=list)
    conversation_history: List[Dict[str, Any]] = field(default_factory=list)
    max_history_messages: int = 50
    turns: List["TurnContext"] = field(default_factory=list)
    active_turn_id: Optional[str] = None
    active_generation_id: Optional[str] = None
    active_cancellation_token: Optional[Any] = None

    def __post_init__(self):
        if self.user_id and self.user_name == "User":
            self.user_name = self.user_id
        if not self.conversation_id:
            self.conversation_id = f"conv_{self.session_id}" if not self.session_id.startswith("conv_") else self.session_id
        if not self.created_at:
            self.created_at = self.started_at or time.time()
        if not self.started_at:
            self.started_at = self.created_at
        if self.last_activity_at is None:
            self.last_activity_at = self.created_at
        if self.active_task_ids and not self.active_task_id:
            self.active_task_id = self.active_task_ids[-1]
        elif self.active_task_id and self.active_task_id not in self.active_task_ids:
            self.active_task_ids.append(self.active_task_id)

    @property
    def recent_turns(self) -> List["TurnContext"]:
        return self.turns

    def add_turn(self, turn: "TurnContext") -> None:
        self.turns.append(turn)

    def add_history_message(
        self,
        role: str,
        content: str,
        turn_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        timestamp: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Appends a normalized, provider-independent message to the session's rolling history.
        Role: 'user' | 'assistant' | 'task_request' | 'task_result'
        """
        norm_role = role.lower().strip()
        msg = {
            "role": norm_role,
            "content": content,
            "turn_id": turn_id or "",
            "timestamp": timestamp or time.time(),
            "metadata": metadata or {},
        }
        self.conversation_history.append(msg)
        self.last_activity_at = msg["timestamp"]
        # Enforce configurable bounded rolling history
        if len(self.conversation_history) > self.max_history_messages:
            self.conversation_history = self.conversation_history[-self.max_history_messages:]
        return msg

    def get_history(self, limit: Optional[int] = None, roles: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """Returns bounded conversation history, optionally filtered by role and limit."""
        hist = self.conversation_history
        if roles:
            norm_roles = {r.lower().strip() for r in roles}
            hist = [m for m in hist if m.get("role") in norm_roles]
        if limit is not None and limit > 0:
            return hist[-limit:]
        return list(hist)

    def clear_history(self) -> None:
        """Clears conversational history for this session."""
        self.conversation_history.clear()

    def create_turn(
        self,
        user_input: str = "",
        correlation_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        user_transcript: Optional[str] = None,
        normalized_transcript: Optional[str] = None,
        interaction_type: Optional[str] = None,
        source: str = "TEXT",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> "TurnContext":
        self.turn_index += 1
        t_id = turn_id or generate_turn_id(f"turn_{self.session_id}_{self.turn_index}")
        u_raw = user_transcript if user_transcript is not None else user_input
        u_norm = normalized_transcript if normalized_transcript is not None else u_raw
        now = time.time()
        self.last_activity_at = now
        turn = TurnContext(
            turn_id=t_id,
            session_id=self.session_id,
            turn_index=self.turn_index,
            user_transcript=u_raw,
            normalized_transcript=u_norm,
            interaction_type=interaction_type,
            raw_user_input=u_raw,
            user_raw_input=u_raw,
            user_input=u_norm,
            source=source,
            started_at=now,
            timestamp=now,
            correlation_id=correlation_id or "",
            metadata=metadata or {},
        )
        self.add_turn(turn)
        return turn

    def complete_turn(
        self,
        turn_id: str,
        response_text: str = "",
        response_status: str = "COMPLETED",
        task_id: Optional[str] = None,
        graph_id: Optional[str] = None,
        commit_to_history: bool = True,
    ) -> Optional["TurnContext"]:
        now = time.time()
        self.last_activity_at = now
        for turn in self.turns:
            if turn.turn_id == turn_id:
                turn.completed = True
                turn.completed_at = now
                if response_text:
                    turn.response_text = response_text
                if turn.response_status in ("INTERRUPTED", "CANCELLED") and response_status == "COMPLETED":
                    pass
                else:
                    turn.response_status = response_status
                if graph_id:
                    turn.graph_id = graph_id
                if task_id:
                    turn.task_id = task_id
                    self.active_task_id = task_id
                    if task_id not in self.active_task_ids:
                        self.active_task_ids.append(task_id)

                if commit_to_history:
                    user_text = turn.normalized_transcript or turn.user_transcript or turn.user_input
                    if user_text:
                        already_recorded = any(
                            m.get("turn_id") == turn_id and m.get("role") == "user"
                            for m in self.conversation_history[-4:]
                        )
                        if not already_recorded:
                            self.add_history_message(
                                role="user",
                                content=user_text,
                                turn_id=turn_id,
                                timestamp=turn.started_at,
                            )
                    if response_text:
                        already_resp = any(
                            m.get("turn_id") == turn_id and m.get("role") == "assistant"
                            for m in self.conversation_history[-4:]
                        )
                        if not already_resp:
                            self.add_history_message(
                                role="assistant",
                                content=response_text,
                                turn_id=turn_id,
                                timestamp=now,
                            )
                return turn
        return None

    def get_recent_turns(self, limit: int = 5) -> List["TurnContext"]:
        return self.turns[-limit:] if self.turns else []

    def add_pending_confirmation(
        self,
        task_id: str,
        graph_id: str,
        prompt: Optional[str] = None,
        parameters: Optional[Dict[str, Any]] = None,
        action_name: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
        confirmation_id: Optional[str] = None,
    ) -> str:
        conf_id = confirmation_id or task_id
        entry = {
            "confirmation_id": conf_id,
            "task_id": task_id,
            "graph_id": graph_id,
            "prompt": prompt or action_name or task_id,
            "action_name": action_name or prompt or task_id,
            "parameters": parameters or details or {},
            "details": details or parameters or {},
            "timestamp": time.time(),
        }
        self.pending_confirmations[conf_id] = entry
        return conf_id

    def get_active_confirmation(self, confirmation_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        if not self.pending_confirmations:
            return None
        if confirmation_id:
            return self.pending_confirmations.get(confirmation_id)
        last_k = list(self.pending_confirmations.keys())[-1]
        return self.pending_confirmations[last_k]

    def clear_pending_confirmation(self, confirmation_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        if not self.pending_confirmations:
            return None
        if confirmation_id:
            return self.pending_confirmations.pop(confirmation_id, None)
        last_k = list(self.pending_confirmations.keys())[-1]
        return self.pending_confirmations.pop(last_k, None)

    def record_tool_result(
        self,
        tool_name: str,
        output: Any,
        status: str = "success",
        task_id: str = "",
        **kwargs: Any,
    ) -> None:
        entry = {
            "task_id": task_id,
            "tool": tool_name,
            "tool_name": tool_name,
            "output": output,
            "result": output,
            "status": str(status),
            "timestamp": time.time(),
        }
        self.recent_tool_results.append(entry)
        if len(self.recent_tool_results) > 20:
            self.recent_tool_results.pop(0)

    def build_reasoning_context(
        self,
        turn_id: Optional[str] = None,
        current_turn: Optional["TurnContext"] = None,
        max_recent_turns: int = 3,
        max_turns: int = 3,
    ) -> Dict[str, Any]:
        limit = max_recent_turns or max_turns
        recent_turns_data = [
            {"turn_id": t.turn_id, "user_input": t.user_input, "response": t.response_text or t.metadata.get("response", "")}
            for t in self.get_recent_turns(limit)
        ]
        tid = current_turn.turn_id if current_turn else (turn_id or "turn_0")
        return {
            "turn_id": tid,
            "recent_turns": recent_turns_data,
            "recent_entities": dict(self.recent_entities),
            "active_tasks": list(self.active_task_ids),
            "pending_confirmations": list(self.pending_confirmations.keys()),
            "recent_tool_results": list(self.recent_tool_results[-5:]),
        }

    def create_generation(self, turn_id: str) -> Tuple[str, Any]:
        """
        Creates and tracks a new active generation lifecycle for the specified turn.
        Returns (generation_id, cancellation_token).
        """
        from core.cancellation.token import CancellationToken
        gen_id = f"gen_{turn_id}_{uuid.uuid4().hex[:6]}"
        token = CancellationToken(name=f"Cancel_{gen_id}")
        self.active_turn_id = turn_id
        self.active_generation_id = gen_id
        self.active_cancellation_token = token
        for turn in self.turns:
            if turn.turn_id == turn_id:
                turn.generation_id = gen_id
                break
        return gen_id, token

    def invalidate_generation(self, turn_id: Optional[str] = None, reason: str = "Barge-in detected") -> None:
        """
        Invalidates active generation and requests cooperative cancellation.
        Marks the active turn as INTERRUPTED.
        """
        target_tid = turn_id or self.active_turn_id
        if self.active_cancellation_token and hasattr(self.active_cancellation_token, "cancel"):
            try:
                self.active_cancellation_token.cancel(reason)
            except Exception:
                pass

        if target_tid:
            for turn in self.turns:
                if turn.turn_id == target_tid:
                    turn.response_status = "INTERRUPTED"
                    turn.completed = True
                    turn.completed_at = time.time()
                    break

        self.active_generation_id = None
        from events.state import emit_event
        emit_event("VOICE_GENERATION_CANCEL_REQUESTED", {
            "session_id": self.session_id,
            "turn_id": target_tid,
            "reason": reason,
        })
        emit_event("VOICE_TURN_INTERRUPTED", {
            "session_id": self.session_id,
            "turn_id": target_tid,
            "reason": reason,
        })

    def is_generation_valid(self, turn_id: str, generation_id: Optional[str] = None) -> bool:
        """
        Authoritatively verifies whether a generated response is still current and valid to speak.
        Returns False if the turn was cancelled, superseded, or interrupted.
        """
        if self.current_state in ("CLOSED", "TERMINATED", "ENDED"):
            return False
        if self.active_cancellation_token and getattr(self.active_cancellation_token, "is_cancelled", False):
            return False
        if generation_id and self.active_generation_id != generation_id:
            return False
        if self.active_turn_id and turn_id != self.active_turn_id:
            return False
        for turn in self.turns:
            if turn.turn_id == turn_id:
                if turn.response_status in ("INTERRUPTED", "CANCELLED"):
                    return False
                break
        return True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "conversation_id": self.conversation_id,
            "created_at": self.created_at,
            "last_activity_at": self.last_activity_at,
            "turn_index": self.turn_index,
            "current_state": self.current_state,
            "active_task_id": self.active_task_id,
            "pending_interaction": self.pending_interaction,
            "recent_tool_results": list(self.recent_tool_results[-10:]),
            "conversation_history": list(self.conversation_history),
            "metadata": self.metadata,
            "turns_count": len(self.turns),
        }


@dataclass
class TurnContext:
    """
    Scoped context for a single user turn.
    """
    turn_id: str = field(default_factory=generate_turn_id)
    session_id: str = "default_session"
    turn_index: int = 0
    user_transcript: str = ""
    normalized_transcript: str = ""
    interaction_type: Optional[str] = None
    started_at: float = field(default_factory=time.time)
    completed_at: Optional[float] = None
    response_text: Optional[str] = None
    response_status: Optional[str] = None
    task_id: Optional[str] = None
    generation_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    # Backward compatibility fields
    raw_user_input: str = ""
    user_raw_input: str = ""
    user_input: Optional[str] = None
    source: str = "TEXT"  # VOICE | TEXT | SYSTEM
    timestamp: float = field(default_factory=time.time)
    correlation_id: str = ""
    active_window: Optional[str] = None
    routing_decision: Optional[str] = None
    assigned_path: Optional[str] = None
    graph_id: Optional[str] = None
    completed: bool = False

    def __post_init__(self):
        input_text = (
            self.user_transcript
            or self.normalized_transcript
            or self.user_input
            or self.raw_user_input
            or self.user_raw_input
            or ""
        )
        if not self.user_transcript:
            self.user_transcript = input_text
        if not self.normalized_transcript:
            self.normalized_transcript = input_text
        self.raw_user_input = input_text
        self.user_raw_input = input_text
        self.user_input = input_text
        if self.started_at and not self.timestamp:
            self.timestamp = self.started_at
        elif self.timestamp and not self.started_at:
            self.started_at = self.timestamp
        if self.completed_at and not self.completed:
            self.completed = True
        elif self.completed and not self.completed_at:
            self.completed_at = time.time()
        if not self.response_status and self.completed:
            self.response_status = "COMPLETED"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "session_id": self.session_id,
            "turn_index": self.turn_index,
            "user_transcript": self.user_transcript,
            "normalized_transcript": self.normalized_transcript,
            "interaction_type": self.interaction_type,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "response_text": self.response_text,
            "response_status": self.response_status,
            "task_id": self.task_id,
            "source": self.source,
            "completed": self.completed,
            "correlation_id": self.correlation_id,
            "metadata": self.metadata,
        }



@dataclass
class TaskContext:
    """
    Isolated execution context provided to a specific task worker and its tools.
    Prevents unrelated tasks from polluting each other's execution context.

    IMPORTANT ARCHITECTURAL BOUNDARY:
    This model represents the TOOL / TASK EXECUTION context (parameters, focused window,
    prerequisite outputs, and step execution history).
    It is distinct from `core.task_context.OrchestrationTaskContext` (which manages
    multi-turn conversational slot ownership and user interaction boundaries).
    """
    task_id: str = field(default_factory=generate_task_id)
    session_id: str = "default_session"
    turn_id: str = "default_turn"
    goal: str = ""
    parameters: Dict[str, Any] = field(default_factory=dict)
    prerequisite_outputs: Dict[str, Any] = field(default_factory=dict)
    execution_history: List[Dict[str, Any]] = field(default_factory=list)
    target_application: Optional[str] = None
    focused_window: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


# Semantic alias for explicit boundary typing:
TaskExecutionContext = TaskContext


@dataclass
class AgentReasoningContext:
    """
    Ephemeral context presented to an LLM model for a single reasoning step.
    Discarded after generation to prevent prompt bloat.
    """
    system_prompt: str = ""
    task_goal: str = ""
    relevant_context: Dict[str, Any] = field(default_factory=dict)
    available_tools: List[Dict[str, Any]] = field(default_factory=list)
    recent_results: List[Dict[str, Any]] = field(default_factory=list)
