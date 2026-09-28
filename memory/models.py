"""
Domain models and contracts for Sam's Persistent Memory System (R3).
"""

from __future__ import annotations

import time
import uuid
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any


class MemoryType(str, Enum):
    """Classification of persistent long-term memories."""
    PREFERENCE = "PREFERENCE"        # User settings, UI themes, interaction styles
    FACT = "FACT"                    # Long-term stable facts (e.g. "Birthday is May 5")
    ENTITY = "ENTITY"                # Person, organization, place, application
    RELATIONSHIP = "RELATIONSHIP"    # Links between entities (e.g. "Rahul is colleague")
    EPISODIC = "EPISODIC"            # Significant consolidated past events / achievements
    PROJECT_FACT = "PROJECT_FACT"    # Project-specific persistent facts


class MemoryStatus(str, Enum):
    """Lifecycle status of a persistent memory record."""
    ACTIVE = "ACTIVE"                # Currently valid and retrievable
    SUPERSEDED = "SUPERSEDED"        # Replaced by newer contradictory memory
    ARCHIVED = "ARCHIVED"            # Historical record, deprioritized in retrieval
    DELETED = "DELETED"              # Soft-deleted / forgotten by user request


class SensitivityLevel(str, Enum):
    """Privacy and security classification."""
    PUBLIC = "PUBLIC"                # Non-sensitive facts
    INTERNAL = "INTERNAL"            # General user preferences
    CONFIDENTIAL = "CONFIDENTIAL"    # Personal details (PII)
    RESTRICTED = "RESTRICTED"        # Strictly gated (passwords/keys must NEVER reach memory)


@dataclass
class EmbeddingMetadata:
    """Metadata tracking embedding model, version, and dimensional compatibility."""
    model_name: str = "local-dense-v1"
    provider: str = "gateway"
    dimension: int = 384
    version: str = "1.0.0"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_name": self.model_name,
            "provider": self.provider,
            "dimension": self.dimension,
            "version": self.version,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EmbeddingMetadata":
        return cls(
            model_name=data.get("model_name", "local-dense-v1"),
            provider=data.get("provider", "gateway"),
            dimension=int(data.get("dimension", 384)),
            version=data.get("version", "1.0.0"),
        )


@dataclass
class MemoryItem:
    """
    Authoritative structured persistent memory entity.
    Stored primarily in SQLite database/memory.db (table: persistent_memories).
    """
    memory_id: str = field(default_factory=lambda: f"mem_{uuid.uuid4().hex[:12]}")
    memory_type: MemoryType = MemoryType.FACT
    key: str = ""                         # Canonical lookup key (e.g. "ui.theme", "user.project")
    value: str = ""                       # Raw value / structured content
    content: str = ""                     # Human-readable descriptive text for semantic indexing
    entity_id: Optional[str] = None       # Associated entity ID
    user_id: str = "default_user"
    source: str = "USER_EXPLICIT"         # USER_EXPLICIT | INFERRED | EPISODIC_SUMMARY | CONSOLIDATION
    confidence: float = 1.0               # Confidence score [0.0, 1.0]
    importance: float = 5.0               # Importance rating [1.0, 10.0]
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_accessed_at: float = field(default_factory=time.time)
    access_count: int = 0
    status: MemoryStatus = MemoryStatus.ACTIVE
    version: int = 1
    embedding_version: str = "1.0.0"
    sensitivity: SensitivityLevel = SensitivityLevel.INTERNAL
    superseded_by: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if not self.content and self.value:
            self.content = f"{self.key}: {self.value}" if self.key else self.value
        elif not self.value and self.content:
            self.value = self.content

        if isinstance(self.memory_type, str):
            self.memory_type = MemoryType(self.memory_type)
        if isinstance(self.status, str):
            self.status = MemoryStatus(self.status)
        if isinstance(self.sensitivity, str):
            self.sensitivity = SensitivityLevel(self.sensitivity)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "memory_type": self.memory_type.value,
            "key": self.key,
            "value": self.value,
            "content": self.content,
            "entity_id": self.entity_id,
            "user_id": self.user_id,
            "source": self.source,
            "confidence": self.confidence,
            "importance": self.importance,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_accessed_at": self.last_accessed_at,
            "access_count": self.access_count,
            "status": self.status.value,
            "version": self.version,
            "embedding_version": self.embedding_version,
            "sensitivity": self.sensitivity.value,
            "superseded_by": self.superseded_by,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MemoryItem":
        meta = data.get("metadata", {})
        if isinstance(meta, str):
            import json
            try:
                meta = json.loads(meta)
            except Exception:
                meta = {}
        return cls(
            memory_id=data.get("memory_id", f"mem_{uuid.uuid4().hex[:12]}"),
            memory_type=MemoryType(data.get("memory_type", MemoryType.FACT.value)),
            key=data.get("key", ""),
            value=data.get("value", ""),
            content=data.get("content", ""),
            entity_id=data.get("entity_id"),
            user_id=data.get("user_id", "default_user"),
            source=data.get("source", "USER_EXPLICIT"),
            confidence=float(data.get("confidence", 1.0)),
            importance=float(data.get("importance", 5.0)),
            created_at=float(data.get("created_at", time.time())),
            updated_at=float(data.get("updated_at", time.time())),
            last_accessed_at=float(data.get("last_accessed_at", time.time())),
            access_count=int(data.get("access_count", 0)),
            status=MemoryStatus(data.get("status", MemoryStatus.ACTIVE.value)),
            version=int(data.get("version", 1)),
            embedding_version=data.get("embedding_version", "1.0.0"),
            sensitivity=SensitivityLevel(data.get("sensitivity", SensitivityLevel.INTERNAL.value)),
            superseded_by=data.get("superseded_by"),
            metadata=meta,
        )


@dataclass
class MemorySearchResult:
    """Result returned by hybrid semantic memory search."""
    item: MemoryItem
    semantic_score: float = 0.0
    structured_score: float = 0.0
    final_score: float = 0.0
    match_reasons: List[str] = field(default_factory=list)

    def to_citation(self) -> Dict[str, Any]:
        """Compact citation representation for context assembly and auditability."""
        return {
            "memory_id": self.item.memory_id,
            "type": self.item.memory_type.value,
            "key": self.item.key,
            "content": self.item.content,
            "confidence": self.item.confidence,
            "relevance": round(self.final_score, 4),
            "source": self.item.source,
            "updated_at": self.item.updated_at,
        }


@dataclass
class MemoryPolicyDecision:
    """Outcome of MemoryWritePolicy evaluating candidate text for persistence."""
    should_persist: bool
    memory_type: MemoryType = MemoryType.FACT
    action: str = "CREATE"  # CREATE | UPDATE | SUPERSEDE | REJECT | IGNORE
    key: str = ""
    value: str = ""
    sanitized_content: str = ""
    confidence: float = 1.0
    importance: float = 5.0
    reason: str = ""
    existing_memory_id: Optional[str] = None
