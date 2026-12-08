"""
Canonical Context Engineering Contracts for Sam / Buddy.
core/context/types.py

Defines the Context Stack representations, component data structures,
and the canonical provider-independent ContextPackage.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, asdict
from typing import Optional, Dict, Any, List, Protocol, runtime_checkable

from contracts.decision_routing import InteractionType


class ContextTrustLevel:
    """Canonical provenance trust classifications separating instructions from passive/untrusted data."""
    TRUSTED_SYSTEM = "TRUSTED_SYSTEM"
    USER_CONFIRMED_MEMORY = "USER_CONFIRMED_MEMORY"
    CONVERSATIONAL_HISTORY = "CONVERSATIONAL_HISTORY"
    HISTORICAL_REFERENCE = "HISTORICAL_REFERENCE"
    UNTRUSTED_TOOL_OUTPUT = "UNTRUSTED_TOOL_OUTPUT"
    UNTRUSTED_WEB_CONTENT = "UNTRUSTED_WEB_CONTENT"


_UNTRUSTED_SOURCES = frozenset({
    "tool", "tool_output", "web", "web_content", "browser", "dom", "html", "document", "external", "untrusted",
})


def classify_fact_trust(source: str, explicit_trust: Optional[str] = None) -> str:
    """Determines explicit trust level from explicit tag or source origin."""
    if explicit_trust:
        return str(explicit_trust).upper().strip()
    src = (source or "").lower().strip()
    if any(tok in src for tok in ("web", "browser", "dom", "html", "http")):
        return ContextTrustLevel.UNTRUSTED_WEB_CONTENT
    if src in _UNTRUSTED_SOURCES or "tool" in src or "document" in src:
        return ContextTrustLevel.UNTRUSTED_TOOL_OUTPUT
    if "history" in src or "episodic" in src:
        return ContextTrustLevel.HISTORICAL_REFERENCE
    return ContextTrustLevel.UNTRUSTED_TOOL_OUTPUT


# ---------------------------------------------------------------------------
# Context Stack Components
# ---------------------------------------------------------------------------

@dataclass
class UserInputComponent:
    """Represents the current user turn input in the Context Stack."""
    original_text: str
    normalized_text: str
    turn_id: str
    timestamp: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class FactItem:
    """Represents a single retrieved fact or knowledge snippet."""
    fact_id: str
    content: str
    source: str = "retrieval"
    score: float = 1.0
    metadata: Dict[str, Any] = field(default_factory=dict)
    provenance: str = "RETRIEVED_FACT"
    trust_level: str = ""

    def __post_init__(self) -> None:
        if not self.trust_level:
            self.trust_level = classify_fact_trust(
                self.source,
                self.metadata.get("trust_level") if isinstance(self.metadata, dict) else None,
            )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ToolDefinition:
    """Represents a model-callable tool capability schema."""
    name: str
    description: str
    parameters: Dict[str, Any] = field(default_factory=dict)
    category: str = "general"
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class MemoryItem:
    """Represents a stable retrieved memory or preference."""
    memory_id: str
    key: str
    value: str
    category: str = "preference"
    relevance_score: float = 1.0
    metadata: Dict[str, Any] = field(default_factory=dict)
    provenance: str = "LONG_TERM_MEMORY"
    trust_level: str = ""

    def __post_init__(self) -> None:
        if not self.trust_level:
            meta_trust = self.metadata.get("trust_level") if isinstance(self.metadata, dict) else None
            if meta_trust:
                self.trust_level = str(meta_trust).upper().strip()
            elif str(self.category or "").lower() in ("episodic", "history", "historical", "past_task"):
                self.trust_level = ContextTrustLevel.HISTORICAL_REFERENCE
            else:
                self.trust_level = ContextTrustLevel.USER_CONFIRMED_MEMORY

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ShortTermContextComponent:
    """Represents bounded recent conversational turns and active task summary."""
    recent_turns: List[Dict[str, Any]] = field(default_factory=list)
    active_task_summary: Optional[str] = None
    pending_interaction: Optional[Dict[str, Any]] = None
    recent_tool_results: List[Dict[str, Any]] = field(default_factory=list)
    current_state: str = "IDLE"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "recent_turns": list(self.recent_turns),
            "active_task_summary": self.active_task_summary,
            "pending_interaction": self.pending_interaction,
            "recent_tool_results": list(self.recent_tool_results),
            "current_state": self.current_state,
        }


@dataclass
class OutputFormatComponent:
    """Specifies expected output constraints and response formats."""
    format_type: str = "conversational_text"  # "conversational_text", "json", "action_plan"
    instructions: Optional[str] = None
    schema: Optional[Dict[str, Any]] = None
    max_tokens: Optional[int] = None
    temperature: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "format_type": self.format_type,
            "instructions": self.instructions,
            "schema": self.schema,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
        }


# ---------------------------------------------------------------------------
# Canonical ContextPackage
# ---------------------------------------------------------------------------

@dataclass
class ContextPackage:
    """
    Authoritative, provider-independent context package for a single reasoning operation.
    Selected and assembled by ContextManager according to ContextPolicy.
    """
    session_id: str
    turn_id: str
    interaction_type: InteractionType
    context_version: str = "1"
    active_task_id: Optional[str] = None

    # Context Stack layers
    instructions: Optional[str] = None
    user_input: Optional[UserInputComponent] = None
    retrieved_facts: List[FactItem] = field(default_factory=list)
    tools: List[ToolDefinition] = field(default_factory=list)
    short_term_context: Optional[ShortTermContextComponent] = None
    long_term_memory: List[MemoryItem] = field(default_factory=list)
    output_format: Optional[OutputFormatComponent] = None

    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if isinstance(self.interaction_type, str):
            try:
                self.interaction_type = InteractionType(self.interaction_type)
            except ValueError:
                self.interaction_type = InteractionType.CHAT

    def to_dict(self) -> Dict[str, Any]:
        """Serializes the context package into a clean, provider-agnostic dictionary."""
        return {
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "interaction_type": self.interaction_type.value,
            "context_version": self.context_version,
            "active_task_id": self.active_task_id,
            "instructions": self.instructions,
            "user_input": self.user_input.to_dict() if self.user_input else None,
            "retrieved_facts": [f.to_dict() for f in self.retrieved_facts],
            "tools": [t.to_dict() for t in self.tools],
            "short_term_context": self.short_term_context.to_dict() if self.short_term_context else None,
            "long_term_memory": [m.to_dict() for m in self.long_term_memory],
            "output_format": self.output_format.to_dict() if self.output_format else None,
            "metadata": dict(self.metadata),
        }


# ---------------------------------------------------------------------------
# Extension Interfaces (Protocols)
# ---------------------------------------------------------------------------

@runtime_checkable
class MemoryProvider(Protocol):
    """Protocol for future memory sources (preferences, facts, long-term items)."""
    def get_relevant_memories(self, query: str, limit: int = 5) -> List[MemoryItem]:
        ...


@runtime_checkable
class RetrievalProvider(Protocol):
    """Protocol for future fact retrieval sources (documents, search snippets, facts)."""
    def get_relevant_facts(self, query: str, limit: int = 5) -> List[FactItem]:
        ...
