"""
Canonical Context Engineering Contracts for Sam.
contracts/context.py

Defines the 9 explicit bounded context representations and decision context structures:
1. GoalContext
2. TaskStateContext
3. ConversationContext
4. ObservationContext
5. RelevantMemoryContext
6. UserPreferenceContext
7. ToolCapabilityContext
8. ConstraintContext
9. RecoveryContext

Guarantees:
- Strict epistemic separation: verified facts vs observed facts vs inferred facts vs historical memory.
- Mandatory observation-scoped IDs for browser/desktop elements.
- Bounded size budgets per category.
- Separation of historical memory from current live state.
"""

from __future__ import annotations

import time
import json
from dataclasses import dataclass, field, asdict
from typing import Optional, Dict, Any, List, Set, Union


@dataclass
class GoalContext:
    """Bounded representation of the task root objective and milestones."""
    root_goal: str
    current_milestone: Optional[str] = None
    completed_milestones: List[str] = field(default_factory=list)
    pending_milestones: List[str] = field(default_factory=list)
    completion_criteria: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TaskStateContext:
    """Authoritative representation of persistent task execution state."""
    task_id: str
    session_id: str = ""
    conversation_id: str = ""
    status: str = "RUNNING"
    current_state: str = ""
    variables: Dict[str, Any] = field(default_factory=dict)
    verified_artifacts: List[Dict[str, Any]] = field(default_factory=list)
    checkpoints: List[Dict[str, Any]] = field(default_factory=list)
    active_agent: Optional[str] = None
    active_tool: Optional[str] = None
    retry_count: int = 0
    waiting_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ConversationContext:
    """Bounded recent dialog turns and pending user interactions."""
    conversation_id: str = ""
    recent_turns: List[Dict[str, str]] = field(default_factory=list)  # [{"role": "user"|"assistant", "content": "..."}]
    pending_question: Optional[str] = None
    pending_user_input: Optional[str] = None
    max_turns: int = 5

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ObservationContext:
    """
    Live grounded environmental observation.
    For browser/desktop tasks, candidate elements MUST possess observation-scoped IDs (obs_{id}_*).
    """
    observation_id: str
    observation_type: str = "browser"  # "browser", "desktop", "terminal", "system"
    url_or_target: str = ""
    title: str = ""
    page_type: str = ""
    candidate_elements: List[Dict[str, Any]] = field(default_factory=list)
    visible_summary: str = ""
    selected_values: Dict[str, Any] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    fingerprint: str = ""
    timestamp: float = field(default_factory=time.time)

    def get_element_by_id(self, element_id: str) -> Optional[Dict[str, Any]]:
        for el in self.candidate_elements:
            if el.get("id") == element_id:
                return el
        return None

    def get_valid_element_ids(self) -> Set[str]:
        return {el.get("id") for el in self.candidate_elements if el.get("id")}

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RelevantMemoryContext:
    """
    Selective domain knowledge and past episodic experiences.
    Strictly marked as HISTORICAL MEMORY - never to be confused with live state.
    """
    semantic_memories: List[Dict[str, Any]] = field(default_factory=list)
    episodic_memories: List[Dict[str, Any]] = field(default_factory=list)
    historical_disclaimer: str = (
        "HISTORICAL MEMORY ONLY: Past experiences and knowledge. "
        "NEVER treat as current browser/desktop state."
    )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class UserPreferenceContext:
    """Scoped user preferences applicable to the active domain/tool."""
    preferences: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ToolCapabilityContext:
    """Available capabilities and tools for the current decision step."""
    available_tools: List[Dict[str, Any]] = field(default_factory=list)

    def get_tool_names(self) -> Set[str]:
        names: Set[str] = set()
        for t in self.available_tools:
            if isinstance(t, dict) and "name" in t:
                names.add(t["name"])
            elif isinstance(t, str):
                names.add(t)
        return names

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ConstraintContext:
    """Safety invariants, confirmation requirements, and execution boundaries."""
    constraints: List[str] = field(default_factory=list)
    safety_rules: List[str] = field(default_factory=list)
    read_only: bool = False
    requires_confirmation_for: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RecoveryContext:
    """Active error recovery, failure diagnostics, and backoff status."""
    in_recovery: bool = False
    failure_reason: Optional[str] = None
    recovery_strategy: Optional[str] = None
    retry_count: int = 0
    max_retries: int = 3
    last_failed_action: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DecisionContext:
    """
    Authoritative bounded context composed from all 9 components for a single decision cycle.
    Provides explicit epistemic fact classification:
    - verified facts
    - observed facts
    - inferred facts
    - historical memory
    - proposed actions
    """
    goal_context: GoalContext
    task_state_context: TaskStateContext
    conversation_context: ConversationContext
    observation_context: ObservationContext
    relevant_memory_context: RelevantMemoryContext
    user_preference_context: UserPreferenceContext
    tool_capability_context: ToolCapabilityContext
    constraint_context: ConstraintContext
    recovery_context: RecoveryContext

    decision_cycle: int = 1
    assembled_at: float = field(default_factory=time.time)
    assembly_id: str = ""
    inferred_facts: List[str] = field(default_factory=list)

    def classify_epistemic_facts(self) -> Dict[str, List[str]]:
        """
        Classifies context contents into 5 strict epistemic categories:
        1. verified_facts: Authoritatively confirmed state, completed milestones, checkpoints.
        2. observed_facts: Live observation elements, live URL/title, live text summary.
        3. inferred_facts: Hypotheses, planned steps, inferred intents.
        4. historical_memory: Past episodes, semantic memory, old dialogue turns.
        5. proposed_actions: Available tools and candidate action types for the next step.
        """
        verified: List[str] = [
            f"Task Status: {self.task_state_context.status}",
            f"Current Lifecycle State: {self.task_state_context.current_state or 'INITIAL'}",
        ]
        if self.goal_context.completed_milestones:
            verified.append(f"Completed Milestones: {', '.join(self.goal_context.completed_milestones)}")
        if self.task_state_context.checkpoints:
            verified.append(f"Verified Checkpoints: {len(self.task_state_context.checkpoints)} established")
        if self.task_state_context.verified_artifacts:
            verified.append(f"Verified Artifacts: {len(self.task_state_context.verified_artifacts)} confirmed")
        if self.task_state_context.variables:
            var_items = [f"{k}={v}" for k, v in self.task_state_context.variables.items()]
            verified.append(f"Authoritative Variables Set: {', '.join(var_items)}")

        observed: List[str] = [
            f"Observation ID: {self.observation_context.observation_id}",
            f"Target/URL: {self.observation_context.url_or_target or 'N/A'}",
            f"Title: {self.observation_context.title or 'N/A'}",
            f"Page Type: {self.observation_context.page_type or 'generic'}",
            f"Interactive Elements Detected: {len(self.observation_context.candidate_elements)} elements",
        ]
        if self.observation_context.visible_summary:
            observed.append(f"Visible Content Summary: {self.observation_context.visible_summary[:200]}")
        if self.observation_context.selected_values:
            observed.append(f"Currently Selected Values: {list(self.observation_context.selected_values.keys())}")
        if self.observation_context.errors:
            observed.append(f"Active Environmental Errors: {'; '.join(self.observation_context.errors)}")

        inferred = list(self.inferred_facts)
        if self.goal_context.current_milestone:
            inferred.append(f"Targeting Milestone: {self.goal_context.current_milestone}")

        historical: List[str] = []
        for ep in self.relevant_memory_context.episodic_memories:
            summary = ep.get("summary") or ep.get("task_description") or str(ep)[:100]
            historical.append(f"Past Episode: {summary}")
        for sm in self.relevant_memory_context.semantic_memories:
            item = sm.get("fact") or sm.get("content") or str(sm)[:100]
            historical.append(f"Domain Fact: {item}")
        if not historical:
            historical.append("No relevant historical episodes retrieved.")

        proposed: List[str] = []
        for tool in self.tool_capability_context.available_tools:
            name = tool.get("name") if isinstance(tool, dict) else str(tool)
            desc = tool.get("description", "") if isinstance(tool, dict) else ""
            proposed.append(f"Tool '{name}': {desc}" if desc else f"Tool '{name}'")
        if not proposed:
            proposed.append("Standard browser actions (fill, click, select, wait, complete)")

        return {
            "verified_facts": verified,
            "observed_facts": observed,
            "inferred_facts": inferred,
            "historical_memory": historical,
            "proposed_actions": proposed,
        }

    def get_category_sizes(self) -> Dict[str, int]:
        """Calculates character sizes for each of the 9 context categories."""
        return {
            "goal_context": len(json.dumps(self.goal_context.to_dict())),
            "task_state_context": len(json.dumps(self.task_state_context.to_dict())),
            "conversation_context": len(json.dumps(self.conversation_context.to_dict())),
            "observation_context": len(json.dumps(self.observation_context.to_dict())),
            "relevant_memory_context": len(json.dumps(self.relevant_memory_context.to_dict())),
            "user_preference_context": len(json.dumps(self.user_preference_context.to_dict())),
            "tool_capability_context": len(json.dumps(self.tool_capability_context.to_dict())),
            "constraint_context": len(json.dumps(self.constraint_context.to_dict())),
            "recovery_context": len(json.dumps(self.recovery_context.to_dict())),
        }

    def estimate_tokens(self) -> Dict[str, int]:
        """Estimates token counts (~4 chars per token) per category and total."""
        sizes = self.get_category_sizes()
        tokens = {k: max(1, v // 4) for k, v in sizes.items()}
        tokens["total_est_tokens"] = sum(tokens.values())
        return tokens

    def to_dict(self) -> Dict[str, Any]:
        return {
            "assembly_id": self.assembly_id,
            "decision_cycle": self.decision_cycle,
            "assembled_at": self.assembled_at,
            "goal_context": self.goal_context.to_dict(),
            "task_state_context": self.task_state_context.to_dict(),
            "conversation_context": self.conversation_context.to_dict(),
            "observation_context": self.observation_context.to_dict(),
            "relevant_memory_context": self.relevant_memory_context.to_dict(),
            "user_preference_context": self.user_preference_context.to_dict(),
            "tool_capability_context": self.tool_capability_context.to_dict(),
            "constraint_context": self.constraint_context.to_dict(),
            "recovery_context": self.recovery_context.to_dict(),
            "inferred_facts": self.inferred_facts,
        }


@dataclass
class DecisionOutput:
    """Structured decision output produced and validated for each cycle."""
    thought: str
    action: str
    parameters: Dict[str, Any]
    expected_outcome: str = ""
    is_valid: bool = True
    rejection_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


__all__ = [
    "GoalContext",
    "TaskStateContext",
    "ConversationContext",
    "ObservationContext",
    "RelevantMemoryContext",
    "UserPreferenceContext",
    "ToolCapabilityContext",
    "ConstraintContext",
    "RecoveryContext",
    "DecisionContext",
    "DecisionOutput",
]
