"""
Model inference request contracts and priorities for Sam V2 Model Resource Manager.
"""

from enum import Enum
from dataclasses import dataclass, field
import uuid
import time
from typing import Optional, Dict, Any, Union

from core.cancellation.token import CancellationToken


class ModelRole(str, Enum):
    """Canonical logical model roles in Sam V2."""
    FAST_LOCAL  = "FAST_LOCAL"   # Qwen3-1.7B-int4-ov (Resident, routing/classification/streaming)
    HEAVY_LOCAL = "HEAVY_LOCAL"  # Qwen2.5-VL-7B-int4 (Resident, planning/visual grounding/reasoning)
    VISION      = "VISION"       # Clean alias mapping directly to HEAVY_LOCAL
    CLOUD       = "CLOUD"        # Cloud fallback (Gemini 2.5 Flash / OpenRouter)

    @classmethod
    def normalize(cls, role_or_kind: Union["ModelRole", "ModelKind", str]) -> "ModelRole":
        """Normalizes ModelKind or string representations to canonical ModelRole."""
        val = str(role_or_kind).upper()
        if "1_7B" in val or "FAST" in val:
            return cls.FAST_LOCAL
        if "7B" in val or "HEAVY" in val:
            return cls.HEAVY_LOCAL
        if "VISION" in val:
            return cls.HEAVY_LOCAL
        if "CLOUD" in val or "GEMINI" in val:
            return cls.CLOUD
        try:
            return cls(role_or_kind)
        except ValueError:
            return cls.FAST_LOCAL


class ModelKind(str, Enum):
    """Supported model runtime tiers (legacy mapping preserved for compatibility)."""
    FAST_1_7B    = "FAST_1_7B"
    HEAVY_7B_VL  = "HEAVY_7B_VL"
    CLOUD_GEMINI = "CLOUD_GEMINI"


class ModelPriority(int, Enum):
    """
    Deterministic priority levels for model compute arbitration.
    Lower integer value indicates higher scheduling priority.
    Ordering:
        USER_INTERACTION > USER_ACTION > SYSTEM_TASK > PROACTIVE > BACKGROUND
    """
    USER_INTERACTION = 10
    P0_INTERACTION   = 10  # Legacy alias
    USER_ACTION      = 20
    P1_TASK          = 20  # Legacy alias
    SYSTEM_TASK      = 30
    PROACTIVE        = 40
    BACKGROUND       = 50
    P2_BACKGROUND    = 50  # Legacy alias

    def __lt__(self, other: "ModelPriority") -> bool:
        if not isinstance(other, ModelPriority):
            return NotImplemented
        return self.value < other.value


@dataclass
class ModelRequest:
    """
    Standardized, strongly-typed model inference request submitted to ModelResourceManager.
    """
    request_id: str = field(default_factory=lambda: f"mreq_{uuid.uuid4().hex[:8]}")
    session_id: str = "default_session"
    task_id: Optional[str] = None
    priority: ModelPriority = ModelPriority.USER_ACTION
    model_role: ModelRole = ModelRole.FAST_LOCAL
    model_kind: Optional[Union[ModelKind, str]] = None
    prompt: str = ""
    system_prompt: str = "You are a helpful assistant."
    image_input: Optional[Any] = None
    max_tokens: int = 512
    temperature: float = 0.7
    timeout: Optional[float] = None
    deadline: Optional[float] = None
    cancellation_token: Optional[CancellationToken] = None
    streaming: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    sequence_number: int = 0

    def __post_init__(self):
        # If model_kind was passed, normalize to model_role
        if self.model_kind is not None:
            self.model_role = ModelRole.normalize(self.model_kind)
        elif not isinstance(self.model_role, ModelRole):
            self.model_role = ModelRole.normalize(self.model_role)

        # Normalize priority
        if not isinstance(self.priority, ModelPriority):
            try:
                self.priority = ModelPriority(self.priority)
            except ValueError:
                self.priority = ModelPriority.USER_ACTION

        # Set deadline if timeout provided and deadline not explicitly set
        if self.timeout is not None and self.timeout > 0 and self.deadline is None:
            self.deadline = self.created_at + self.timeout

    def __lt__(self, other: "ModelRequest") -> bool:
        """
        Deterministic arbitration ordering:
        1. Higher priority (lower numerical value) first
        2. Stable FIFO tie-breaking using monotonic sequence_number
        """
        if self.priority.value != other.priority.value:
            return self.priority.value < other.priority.value
        return self.sequence_number < other.sequence_number


@dataclass
class ModelLease:
    """Represents an awarded execution lease on a specific local or cloud model."""
    lease_id: str = field(default_factory=lambda: f"mlease_{uuid.uuid4().hex[:8]}")
    model_role: ModelRole = ModelRole.FAST_LOCAL
    model_kind: Optional[Union[ModelKind, str]] = None
    owner_id: str = ""
    acquired_at: float = field(default_factory=time.time)
    released_at: Optional[float] = None

    def __post_init__(self):
        if self.model_kind is not None:
            self.model_role = ModelRole.normalize(self.model_kind)
        elif not isinstance(self.model_role, ModelRole):
            self.model_role = ModelRole.normalize(self.model_role)

    @property
    def is_active(self) -> bool:
        return self.released_at is None
