"""
Scoped Context contracts for Sam V2.

Strictly separates:
1. Global Conversation Context
2. Turn Context
3. Task-Specific Context
4. Agent Reasoning Context
"""

import time
from dataclasses import dataclass, field
from typing import Dict, Any, List, Optional
from contracts.execution_identity import generate_session_id, generate_turn_id, generate_task_id


@dataclass
class SessionContext:
    """
    Global long-lived conversation context.
    Persists across multiple turns and active task graphs.
    """
    session_id: str = field(default_factory=generate_session_id)
    user_name: str = "User"
    user_id: Optional[str] = None
    active_project: str = "global"
    started_at: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)
    active_task_ids: List[str] = field(default_factory=list)
    active_graph_ids: List[str] = field(default_factory=list)
    pending_confirmations: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    recent_entities: Dict[str, Any] = field(default_factory=dict)
    recent_tool_results: List[Dict[str, Any]] = field(default_factory=list)
    turns: List["TurnContext"] = field(default_factory=list)

    def __post_init__(self):
        if self.user_id and self.user_name == "User":
            self.user_name = self.user_id

    @property
    def recent_turns(self) -> List["TurnContext"]:
        return self.turns

    def add_turn(self, turn: "TurnContext") -> None:
        self.turns.append(turn)

    def create_turn(self, user_input: str, correlation_id: Optional[str] = None) -> "TurnContext":
        turn = TurnContext(
            session_id=self.session_id,
            raw_user_input=user_input,
            user_raw_input=user_input,
            correlation_id=correlation_id or "",
        )
        self.add_turn(turn)
        return turn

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


@dataclass
class TurnContext:
    """
    Scoped context for a single user turn.
    """
    turn_id: str = field(default_factory=generate_turn_id)
    session_id: str = "default_session"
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
    response_text: Optional[str] = None
    completed: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        input_text = self.user_input or self.raw_user_input or self.user_raw_input or ""
        self.raw_user_input = input_text
        self.user_raw_input = input_text
        self.user_input = input_text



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
