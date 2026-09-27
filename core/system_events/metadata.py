"""
Event metadata and correlation structures for Sam V2.
"""

from dataclasses import dataclass, field
import time
from typing import Dict, Any, Optional
from contracts.execution_identity import generate_correlation_id


@dataclass
class EventMetadata:
    """Standardized metadata attached to observable system events."""
    correlation_id: str = field(default_factory=generate_correlation_id)
    emitter: str = "CORE"
    source_component: str = "CORE"
    client_timestamp: float = field(default_factory=time.time)
    timestamp: Optional[float] = None
    attributes: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if self.source_component != "CORE" and self.emitter == "CORE":
            self.emitter = self.source_component
        elif self.emitter != "CORE" and self.source_component == "CORE":
            self.source_component = self.emitter

        if self.timestamp is not None:
            self.client_timestamp = self.timestamp
        else:
            self.timestamp = self.client_timestamp
