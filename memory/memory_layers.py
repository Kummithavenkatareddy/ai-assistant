"""
Authoritative Layered Memory Architecture Contracts for Sam.
memory/memory_layers.py

Defines the 5 explicit memory layers:
1. Conversation Session Memory
2. Task Working Memory
3. Episodic Memory
4. Semantic Memory
5. User Preference Memory

Guarantees:
- Clear read/write ownership per layer.
- Task Working Memory is the sole authoritative state for executing tasks.
- Conversation session memory is strictly non-authoritative for task execution.
- Selective context injection with strict prompt size budgets.
- SQLite/TaskStateStore remains authoritative (no vector DB as task store).

G8 Per-Record Bounds:
- Every format_for_prompt() method enforces an individual record character cap.
- Stored records are NEVER modified; only the prompt representation is bounded.
- Budget hierarchy: per-record cap -> category budget -> aggregate bundle budget.
"""

from __future__ import annotations

import time
import json
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List

# ---------------------------------------------------------------------------
# G8: Per-record representation limits (characters, not stored bytes).
# These constants match the category-level MemoryLayerSpec.max_prompt_size_chars
# but apply to INDIVIDUAL records before aggregation.
# Invariant: no single record can consume the entire category budget.
# ---------------------------------------------------------------------------
PER_RECORD_EPISODIC_CHARS: int = 400    # <= half of EPISODIC_SPEC.max_prompt_size_chars (800)
PER_RECORD_SEMANTIC_CHARS: int = 400    # <= half of SEMANTIC_SPEC.max_prompt_size_chars (800)
PER_RECORD_PREFERENCE_CHARS: int = 200  # <= half of USER_PREFERENCE_SPEC.max_prompt_size_chars (500)
PER_RECORD_CONVERSATION_CHARS: int = 600  # individual turn bound (matches CONVERSATION_SESSION_SPEC)
_TRUNCATION_SUFFIX: str = "...[truncated]"


class MemoryLayerType(str, Enum):
    """Explicit functional memory layers in Sam."""
    CONVERSATION_SESSION = "CONVERSATION_SESSION"
    TASK_WORKING = "TASK_WORKING"
    EPISODIC = "EPISODIC"
    SEMANTIC = "SEMANTIC"
    USER_PREFERENCE = "USER_PREFERENCE"


@dataclass
class MemoryLayerSpec:
    """Authoritative operational specification for an explicit memory layer."""
    layer_type: MemoryLayerType
    schema_name: str
    lifetime: str
    storage: str
    read_conditions: str
    write_conditions: str
    retention: str
    max_prompt_size_chars: int
    is_authoritative: bool
    can_inject_into_prompt: bool
    description: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "layer_type": self.layer_type.value,
            "schema_name": self.schema_name,
            "lifetime": self.lifetime,
            "storage": self.storage,
            "read_conditions": self.read_conditions,
            "write_conditions": self.write_conditions,
            "retention": self.retention,
            "max_prompt_size_chars": self.max_prompt_size_chars,
            "is_authoritative": self.is_authoritative,
            "can_inject_into_prompt": self.can_inject_into_prompt,
            "description": self.description,
        }


# ==============================================================================
# Layer 1: Conversation Session Memory
# ==============================================================================
CONVERSATION_SESSION_SPEC = MemoryLayerSpec(
    layer_type=MemoryLayerType.CONVERSATION_SESSION,
    schema_name="ConversationSessionMemory",
    lifetime="Active user dialogue session (minutes to hours)",
    storage="In-memory dialogue ring buffer + SQLite conversation_sessions table",
    read_conditions="Read by PromptBuilder, ConversationTaskRouter, and response generator for conversational coherence",
    write_conditions="Written on each incoming user turn and outgoing assistant turn",
    retention="Recent turns in active session; pruned to last 20 turns, archived after 24h idle",
    max_prompt_size_chars=1000,
    is_authoritative=False,  # Crucial: NEVER authoritative for task execution state
    can_inject_into_prompt=True,
    description="Short-term conversational dialogue history, active topic, and user mood. Non-authoritative for task execution."
)


@dataclass
class ConversationSessionMemory:
    """Layer 1 Schema: Ephemeral conversation session context."""
    session_id: str = "default_session"
    conversation_id: str = "default_conversation"
    turns: List[Dict[str, str]] = field(default_factory=list)  # [{"role": "user"|"assistant", "content": "..."}]
    active_topic: str = "General"
    user_mood: str = "neutral"
    last_active_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "conversation_id": self.conversation_id,
            "turns": self.turns,
            "active_topic": self.active_topic,
            "user_mood": self.user_mood,
            "last_active_at": self.last_active_at,
        }

    def format_for_prompt(self, max_chars: int = 1000) -> str:
        """Formats recent dialogue turns within character budget."""
        if not self.turns:
            return ""
        lines: List[str] = ["[Recent Dialogue]"]
        char_count = len(lines[0])
        # Include recent turns in reverse to prioritize latest, then restore order
        recent = self.turns[-5:]
        formatted_turns = []
        for t in reversed(recent):
            role = t.get("role", "user").capitalize()
            content = t.get("content", "").strip()
            line = f"{role}: {content}"
            if char_count + len(line) + 1 > max_chars:
                break
            formatted_turns.append(line)
            char_count += len(line) + 1
        lines.extend(reversed(formatted_turns))
        return "\n".join(lines)


# ==============================================================================
# Layer 2: Task Working Memory (AUTHORITATIVE FOR EXECUTING TASKS)
# ==============================================================================
TASK_WORKING_SPEC = MemoryLayerSpec(
    layer_type=MemoryLayerType.TASK_WORKING,
    schema_name="TaskWorkingMemory",
    lifetime="Task execution lifecycle (CREATED -> terminal state)",
    storage="Authoritative SQLite canonical_tasks table (TaskStateStore)",
    read_conditions="Read by ExecutiveAgent, Agent Harness, ContextAssembler, DecisionRouter, ToolCallingLayer",
    write_conditions="Written exclusively on task state transitions, verified tool executions, checkpoints, recoveries",
    retention="Permanent durable record in SQLite with full milestone and checkpoint audit trail",
    max_prompt_size_chars=2500,
    is_authoritative=True,  # Crucial: Sole authoritative source of truth for task execution
    can_inject_into_prompt=True,
    description="Authoritative executing task state, active parameters, verified milestones, checkpoints, and recovery telemetry."
)


@dataclass
class TaskWorkingMemory:
    """
    Layer 2 Schema: Authoritative task working memory for an executing task.
    Directly reflects and projects CanonicalTaskState.
    """
    task_id: str
    goal: str
    variables: Dict[str, Any] = field(default_factory=dict)
    milestones: List[Dict[str, Any]] = field(default_factory=list)
    current_state: str = "CREATED"
    verified_actions: List[Dict[str, Any]] = field(default_factory=list)
    failures: List[Dict[str, Any]] = field(default_factory=list)
    recovery_attempts: List[Dict[str, Any]] = field(default_factory=list)
    pending_input: Optional[Any] = None
    checkpoints: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "variables": self.variables,
            "milestones": self.milestones,
            "current_state": self.current_state,
            "verified_actions": self.verified_actions,
            "failures": self.failures,
            "recovery_attempts": self.recovery_attempts,
            "pending_input": self.pending_input,
            "checkpoints": self.checkpoints,
        }

    def format_for_prompt(self, max_chars: int = 2500) -> str:
        """Formats authoritative task context for LLM prompt within budget."""
        sections = [
            f"[Active Task: {self.task_id}]",
            f"Goal: {self.goal}",
            f"State: {self.current_state}",
        ]
        if self.variables:
            sections.append(f"Variables: {json.dumps(self.variables, default=str)}")
        if self.checkpoints:
            last_cp = self.checkpoints[-1]
            sections.append(f"Latest Checkpoint: {last_cp.get('milestone', '')} - {last_cp.get('summary', '')}")
        if self.pending_input is not None:
            sections.append(f"Pending Input: {self.pending_input}")
        if self.recovery_attempts:
            sections.append(f"Recovery Attempts: {len(self.recovery_attempts)}")

        res = "\n".join(sections)
        return res[:max_chars]


# ==============================================================================
# Layer 3: Episodic Memory
# ==============================================================================
EPISODIC_SPEC = MemoryLayerSpec(
    layer_type=MemoryLayerType.EPISODIC,
    schema_name="EpisodicMemoryRecord",
    lifetime="Long-term durable cross-session memory",
    storage="SQLite task_episode_strategies table",
    read_conditions="Read strictly when current task goal or intent matches past episodic experiences",
    write_conditions="Written strictly upon verified task completion or milestone achievement (never during mid-execution)",
    retention="Permanent; prioritized by utility, outcome success, and recency",
    max_prompt_size_chars=800,
    is_authoritative=False,  # Crucial: Must NEVER override current observed state
    can_inject_into_prompt=True,
    description="Consolidated past execution episodes, successful plans, and lessons learned. Never overrides current state."
)


@dataclass
class EpisodicMemoryRecord:
    """Layer 3 Schema: Consolidated past execution episode."""
    episode_id: str
    task_type: str
    goal: str
    summary: str
    successful_strategy: str
    tool_sequence: List[str] = field(default_factory=list)
    outcome: str = "SUCCESS"  # SUCCESS | FAILED | RECOVERED
    lessons_learned: str = ""
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "episode_id": self.episode_id,
            "task_type": self.task_type,
            "goal": self.goal,
            "summary": self.summary,
            "successful_strategy": self.successful_strategy,
            "tool_sequence": self.tool_sequence,
            "outcome": self.outcome,
            "lessons_learned": self.lessons_learned,
            "timestamp": self.timestamp,
        }

    def format_for_prompt(self, max_chars: int = PER_RECORD_EPISODIC_CHARS) -> str:
        """Formats this episode for prompt injection, bounded to max_chars.

        Stored record data is NEVER modified.
        Metadata prefix is always preserved; content fields are bounded.
        """
        # Metadata prefix always retained for identification
        header = f"- Past Episode ({self.task_type}): "
        goal_part = (self.goal or "")[:max_chars - len(header)]
        if goal_part != self.goal:
            goal_part += _TRUNCATION_SUFFIX
        lines = [header + goal_part]

        remaining = max_chars - len(lines[0])
        if remaining > 20 and self.summary:
            summary_prefix = "  Summary: "
            summary_part = (self.summary or "")[:remaining - len(summary_prefix)]
            if summary_part != self.summary:
                summary_part += _TRUNCATION_SUFFIX
            lines.append(summary_prefix + summary_part)
            remaining -= len(lines[-1])

        if remaining > 20:
            strat_prefix = "  Strategy: "
            strat_part = (self.successful_strategy or "")[:remaining - len(strat_prefix)]
            if strat_part != self.successful_strategy:
                strat_part += _TRUNCATION_SUFFIX
            lines.append(strat_prefix + strat_part)
            remaining -= len(lines[-1])

        if remaining > 10:
            outcome_line = f"  Outcome: {self.outcome}"
            if self.lessons_learned and remaining > len(outcome_line) + 12:
                lesson = self.lessons_learned[:remaining - len(outcome_line) - 12]
                outcome_line += f" | Lesson: {lesson}"
            lines.append(outcome_line)

        result = "\n".join(lines)
        # Final safety truncation — must never exceed max_chars regardless of edge cases
        if len(result) > max_chars:
            result = result[:max_chars - len(_TRUNCATION_SUFFIX)] + _TRUNCATION_SUFFIX
        return result


# ==============================================================================
# Layer 4: Semantic Memory
# ==============================================================================
SEMANTIC_SPEC = MemoryLayerSpec(
    layer_type=MemoryLayerType.SEMANTIC,
    schema_name="SemanticMemoryRecord",
    lifetime="Permanent domain and world knowledge",
    storage="SQLite semantic_knowledge table",
    read_conditions="Read only when keywords, entities, or concepts in current goal match knowledge records",
    write_conditions="Written on explicit user fact teaching or verified domain discovery",
    retention="Permanent until explicitly updated, superseded, or forgotten",
    max_prompt_size_chars=800,
    is_authoritative=False,  # World knowledge / background facts
    can_inject_into_prompt=True,
    description="Reusable facts, domain entities, platform behaviors, and relationships. Injected only on match."
)


@dataclass
class SemanticMemoryRecord:
    """Layer 4 Schema: Reusable domain knowledge or user fact."""
    record_id: str
    concept: str
    category: str  # e.g., "travel", "system", "contact", "project"
    content: str
    related_entities: List[str] = field(default_factory=list)
    confidence: float = 1.0
    source: str = "USER_EXPLICIT"
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "record_id": self.record_id,
            "concept": self.concept,
            "category": self.category,
            "content": self.content,
            "related_entities": self.related_entities,
            "confidence": self.confidence,
            "source": self.source,
            "timestamp": self.timestamp,
        }

    def format_for_prompt(self, max_chars: int = PER_RECORD_SEMANTIC_CHARS) -> str:
        """Formats this semantic fact for prompt injection, bounded to max_chars.

        Stored record data is NEVER modified.
        Concept (metadata) is always preserved; content is bounded if needed.
        """
        prefix = f"- [{self.concept}] "
        content_budget = max_chars - len(prefix)
        if content_budget <= 0:
            # Edge case: concept alone exceeds budget — truncate concept
            return (prefix + (self.content or ""))[:max_chars - len(_TRUNCATION_SUFFIX)] + _TRUNCATION_SUFFIX
        content_part = (self.content or "")
        if len(content_part) > content_budget:
            content_part = content_part[:content_budget - len(_TRUNCATION_SUFFIX)] + _TRUNCATION_SUFFIX
        return prefix + content_part


# ==============================================================================
# Layer 5: User Preference Memory
# ==============================================================================
USER_PREFERENCE_SPEC = MemoryLayerSpec(
    layer_type=MemoryLayerType.USER_PREFERENCE,
    schema_name="UserPreferenceMemoryRecord",
    lifetime="Permanent user configuration and behavioral preferences",
    storage="SQLite user_preferences table",
    read_conditions="Read strictly when current application, tool, or intent requires user defaults",
    write_conditions="Written on explicit user instructions ('always use...', 'my preferred...')",
    retention="Permanent until updated or revoked by user",
    max_prompt_size_chars=500,
    is_authoritative=False,  # Preference guidance, not task state
    can_inject_into_prompt=True,
    description="User preferences for tools, applications, media, travel, and output formats. Injected only when relevant."
)


@dataclass
class UserPreferenceMemoryRecord:
    """Layer 5 Schema: Explicit user preference for a tool, application, or intent."""
    preference_id: str
    key: str
    category: str  # e.g., "spotify", "browser", "travel", "code"
    value: Any
    applicable_tools: List[str] = field(default_factory=list)
    applicable_intents: List[str] = field(default_factory=list)
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "preference_id": self.preference_id,
            "key": self.key,
            "category": self.category,
            "value": self.value,
            "applicable_tools": self.applicable_tools,
            "applicable_intents": self.applicable_intents,
            "timestamp": self.timestamp,
        }

    def format_for_prompt(self, max_chars: int = PER_RECORD_PREFERENCE_CHARS) -> str:
        """Formats this preference for prompt injection, bounded to max_chars.

        Stored record data is NEVER modified.
        Key (metadata) is always preserved; value is bounded if needed.
        """
        key_part = f"- {self.key}: "
        value_budget = max_chars - len(key_part)
        if value_budget <= 0:
            return (key_part)[:max_chars - len(_TRUNCATION_SUFFIX)] + _TRUNCATION_SUFFIX
        value_str = str(self.value) if self.value is not None else ""
        if len(value_str) > value_budget:
            value_str = value_str[:value_budget - len(_TRUNCATION_SUFFIX)] + _TRUNCATION_SUFFIX
        return key_part + value_str


# Master mapping of all layer specifications
ALL_MEMORY_LAYER_SPECS: Dict[MemoryLayerType, MemoryLayerSpec] = {
    MemoryLayerType.CONVERSATION_SESSION: CONVERSATION_SESSION_SPEC,
    MemoryLayerType.TASK_WORKING: TASK_WORKING_SPEC,
    MemoryLayerType.EPISODIC: EPISODIC_SPEC,
    MemoryLayerType.SEMANTIC: SEMANTIC_SPEC,
    MemoryLayerType.USER_PREFERENCE: USER_PREFERENCE_SPEC,
}
