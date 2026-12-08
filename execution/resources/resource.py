"""
Resource and Grant models for Sam V2.
"""

from enum import Enum
from dataclasses import dataclass, field
import time
import uuid
from typing import Optional, Dict, Any


class LockMode(str, Enum):
    """Lock mode for resource acquisition."""
    EXCLUSIVE = "EXCLUSIVE"  # Single writer / mutator
    SHARED    = "SHARED"     # Multiple concurrent readers


@dataclass(frozen=True)
class Resource:
    """Canonical representation of an addressable system resource."""
    resource_id: str
    resource_type: str = "GENERIC"  # APPLICATION | HARDWARE | MODEL | FILESYSTEM | PROCESS
    description: str = ""
    is_exclusive_only: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ResourceGrant:
    """Represents an active lock grant awarded to a task owner."""
    grant_id: str = field(default_factory=lambda: f"grant_{uuid.uuid4().hex[:8]}")
    resource_id: str = ""
    owner_id: str = ""
    lock_mode: LockMode = LockMode.EXCLUSIVE
    acquired_resources: list = field(default_factory=list)
    acquired_at: float = field(default_factory=time.time)
    released_at: Optional[float] = None

    def __post_init__(self):
        if not self.acquired_resources and self.resource_id:
            self.acquired_resources = [self.resource_id]
        elif self.acquired_resources and not self.resource_id:
            self.resource_id = self.acquired_resources[0]

    @property
    def task_id(self) -> str:
        return self.owner_id

    @task_id.setter
    def task_id(self, value: str) -> None:
        self.owner_id = value

    @property
    def mode(self) -> LockMode:
        return self.lock_mode

    @property
    def is_active(self) -> bool:
        return self.released_at is None
