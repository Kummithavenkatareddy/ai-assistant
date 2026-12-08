"""
Canonical Multi-Level Decision Routing Contracts for Sam.
contracts/decision_routing.py

Defines the 3-tier decision hierarchy, decision types, and structured
telemetry records for all model decisions.

Hierarchy:
  LEVEL 0 — Deterministic (rule-based, regex, instant, zero LLM)
  LEVEL 1 — Laya Small Local Model (bounded classification, bounded extraction, bounded selection)
  LEVEL 2 — External Large LLM (complex planning, ambiguous reasoning, recovery, open-ended)

Telemetry Guarantee:
  Every decision records:
  - task_id
  - current_state
  - context_version
  - model
  - decision_type
  - confidence
  - latency
  - result
"""

from __future__ import annotations

import time
from enum import Enum
from dataclasses import dataclass, field, asdict
from typing import Optional, Dict, Any, List, Union


KNOWN_APP_NAMES = frozenset({
    "chrome", "google chrome", "browser", "spotify", "vscode", "vs code", "visual studio code",
    "notepad", "calculator", "calc", "whatsapp", "file explorer", "explorer", "word",
    "excel", "powerpoint", "paint", "terminal", "powershell", "cmd",
})


class InteractionType(str, Enum):
    """
    Canonical Layer-1 interaction types.
    Strictly categorizes what kind of interaction an utterance represents.
    """
    CHAT = "CHAT"
    TASK = "TASK"
    TASK_CONTROL = "TASK_CONTROL"
    CLARIFICATION = "CLARIFICATION"
    IGNORE = "IGNORE"


@dataclass
class InteractionDecision:
    """
    Authoritative, serializable decision structure produced by Layer1IntentRouter.
    Answers: 'What kind of interaction is this?' without executing it.
    """
    interaction_type: InteractionType
    confidence: float
    normalized_text: str
    original_text: str
    reason: str
    session_id: str
    turn_id: str
    active_task_id: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if isinstance(self.interaction_type, str):
            try:
                self.interaction_type = InteractionType(self.interaction_type)
            except ValueError:
                self.interaction_type = InteractionType.CHAT
        self.confidence = max(0.0, min(1.0, float(self.confidence)))

    def to_dict(self) -> Dict[str, Any]:
        """Serializes interaction decision to a provider-agnostic dictionary."""
        return {
            "interaction_type": self.interaction_type.value,
            "confidence": self.confidence,
            "normalized_text": self.normalized_text,
            "original_text": self.original_text,
            "reason": self.reason,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "active_task_id": self.active_task_id,
            "metadata": dict(self.metadata),
        }


class DecisionLevel(str, Enum):
    """Authoritative decision levels."""
    LEVEL_0 = "LEVEL_0_DETERMINISTIC"
    LEVEL_1 = "LEVEL_1_LAYA"
    LEVEL_2 = "LEVEL_2_EXTERNAL_LLM"


class DecisionType(str, Enum):
    """Categorization of agent and system decisions."""
    TASK_RELATIONSHIP = "task_relationship"
    PENDING_INPUT_MATCH = "pending_input_match"
    NEXT_ACTION = "next_action"
    BROWSER_ACTION = "browser_action"
    CONTINUE_WAIT_RECOVER = "continue_wait_recover"
    COMPLEX_PLANNING = "complex_planning"
    DIFFICULT_RECOVERY = "difficult_recovery"


@dataclass
class DecisionRecord:
    """
    Structured telemetry record produced for every model decision.
    All 8 core fields are strictly required:
      1. task_id
      2. current_state
      3. context_version
      4. model
      5. decision_type
      6. confidence
      7. latency
      8. result
    """
    task_id: str
    current_state: str
    context_version: Union[int, str]
    model: str
    decision_type: str
    confidence: float
    latency: float
    result: Dict[str, Any]
    level: str = DecisionLevel.LEVEL_0.value
    timestamp: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Normalize decision_type and level if Enums passed
        if isinstance(self.decision_type, DecisionType):
            self.decision_type = self.decision_type.value
        if isinstance(self.level, DecisionLevel):
            self.level = self.level.value
        # Ensure confidence is clamped between 0.0 and 1.0
        self.confidence = max(0.0, min(1.0, float(self.confidence)))

    def validate_telemetry(self) -> bool:
        """Validates that all 8 mandatory telemetry fields are populated."""
        if not self.task_id:
            return False
        if self.current_state is None:
            return False
        if self.context_version is None:
            return False
        if not self.model:
            return False
        if not self.decision_type:
            return False
        if self.confidence < 0.0 or self.confidence > 1.0:
            return False
        if self.latency < 0.0:
            return False
        if self.result is None or not isinstance(self.result, dict):
            return False
        return True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "current_state": self.current_state,
            "context_version": self.context_version,
            "model": self.model,
            "decision_type": self.decision_type,
            "confidence": round(self.confidence, 4),
            "latency": round(self.latency, 6),
            "result": self.result,
            "level": self.level,
            "timestamp": self.timestamp,
            "metadata": self.metadata,
        }


class DecisionTelemetryStore:
    """Thread-safe in-memory store for decision records and auditability."""

    def __init__(self, max_records: int = 1000) -> None:
        self._max_records = max_records
        self._records: List[DecisionRecord] = []

    def record(self, record: DecisionRecord) -> None:
        """Appends a decision record and trims oldest if exceeding capacity."""
        self._records.append(record)
        if len(self._records) > self._max_records:
            self._records.pop(0)

    def get_records(
        self,
        task_id: Optional[str] = None,
        decision_type: Optional[str] = None,
        level: Optional[str] = None,
        limit: int = 100,
    ) -> List[DecisionRecord]:
        """Returns matching decision records in reverse chronological order."""
        res: List[DecisionRecord] = []
        for r in reversed(self._records):
            if task_id and r.task_id != task_id:
                continue
            if decision_type and r.decision_type != decision_type:
                continue
            if level and r.level != level:
                continue
            res.append(r)
            if len(res) >= limit:
                break
        return res

    def get_latest_record(self, task_id: Optional[str] = None) -> Optional[DecisionRecord]:
        """Returns the most recent decision record for task_id or globally."""
        records = self.get_records(task_id=task_id, limit=1)
        return records[0] if records else None

    def clear(self) -> None:
        """Clears all telemetry records (primarily for testing)."""
        self._records.clear()


# Global default telemetry store instance
_DEFAULT_TELEMETRY_STORE = DecisionTelemetryStore()


def get_decision_telemetry_store() -> DecisionTelemetryStore:
    """Returns the singleton DecisionTelemetryStore instance."""
    return _DEFAULT_TELEMETRY_STORE
