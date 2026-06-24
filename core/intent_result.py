from dataclasses import dataclass, field
from typing import Optional

@dataclass
class IntentResult:
    action: str
    target: Optional[str] = None
    parameters: dict = field(default_factory=dict)
    confidence: float = 1.0
    source: str = "gemini"
    risk_level: str = "SAFE"
    matched_by: str = "unknown"
    fallback_count: int = 0
