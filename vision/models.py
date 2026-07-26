"""
Structured data models for the Neural Vision subsystem.

These dataclasses define the canonical output format for all vision operations.
Every vision method returns structured objects — never raw strings.
"""

from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional, Tuple
import numpy as np
from PIL import Image


@dataclass
class BoundingBox:
    """Pixel-coordinate bounding box for a detected element."""
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0

    @property
    def center(self) -> Tuple[int, int]:
        """Returns the center point of the bounding box."""
        return (self.x + self.width // 2, self.y + self.height // 2)

    @property
    def area(self) -> int:
        return self.width * self.height

    def to_dict(self) -> Dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "BoundingBox":
        return cls(
            x=int(d.get("x", 0)),
            y=int(d.get("y", 0)),
            width=int(d.get("width", 0)),
            height=int(d.get("height", 0)),
        )


@dataclass
class DetectedElement:
    """A single UI element detected on screen."""
    type: str = "unknown"          # e.g. "button", "text", "icon", "image", "input", "link"
    label: str = ""                # Human-readable label (e.g. "Run", "Submit", "Close")
    confidence: float = 0.0        # 0.0–1.0
    bounding_box: Optional[BoundingBox] = None
    text: str = ""                 # OCR / visible text content
    attributes: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type,
            "label": self.label,
            "confidence": self.confidence,
            "bounding_box": self.bounding_box.to_dict() if self.bounding_box else None,
            "text": self.text,
            "attributes": self.attributes,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "DetectedElement":
        bbox = None
        if d.get("bounding_box"):
            bbox = BoundingBox.from_dict(d["bounding_box"])
        return cls(
            type=d.get("type", "unknown"),
            label=d.get("label", ""),
            confidence=float(d.get("confidence", 0.0)),
            bounding_box=bbox,
            text=d.get("text", ""),
            attributes=d.get("attributes", {}),
        )


@dataclass
class VisualScene:
    """Complete structured result from a vision analysis of the desktop."""
    elements: List[DetectedElement] = field(default_factory=list)
    summary: str = ""
    ocr_text: str = ""
    resolution: Tuple[int, int] = (0, 0)
    timestamp: str = ""
    provider: str = "unknown"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "elements": [e.to_dict() for e in self.elements],
            "summary": self.summary,
            "ocr_text": self.ocr_text,
            "resolution": list(self.resolution),
            "timestamp": self.timestamp,
            "provider": self.provider,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "VisualScene":
        elements = [DetectedElement.from_dict(e) for e in d.get("elements", [])]
        res = d.get("resolution", [0, 0])
        return cls(
            elements=elements,
            summary=d.get("summary", ""),
            ocr_text=d.get("ocr_text", ""),
            resolution=tuple(res) if isinstance(res, (list, tuple)) else (0, 0),
            timestamp=d.get("timestamp", ""),
            provider=d.get("provider", "unknown"),
        )

    def get_elements_by_type(self, element_type: str) -> List[DetectedElement]:
        """Filter elements by type (e.g. 'button', 'text', 'icon')."""
        return [e for e in self.elements if e.type == element_type]

    def get_element_by_label(self, label: str) -> Optional[DetectedElement]:
        """Find first element matching the label (case-insensitive)."""
        label_lower = label.lower()
        for e in self.elements:
            if e.label.lower() == label_lower:
                return e
        return None


@dataclass
class CaptureResult:
    """Result from a screen capture operation."""
    image: Image.Image = None
    numpy_array: Optional[np.ndarray] = None
    timestamp: str = ""
    resolution: Tuple[int, int] = (0, 0)
