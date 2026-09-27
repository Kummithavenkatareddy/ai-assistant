"""
UI Grounding module.
Defines GroundedElement representation and the parser to translate raw detections into grounded models.
"""

import uuid
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional, Tuple
from contracts.vision import BoundingBox, VisualScene, DetectedElement


@dataclass
class GroundedElement:
    """A visual element anchored/grounded with spatial coordinates, stable IDs, and hierarchy context."""
    id: str
    label: str
    type: str
    bounding_box: BoundingBox
    center: Tuple[int, int]
    text: str
    confidence: float
    parent: Optional[str] = None
    children: List[str] = field(default_factory=list)
    attributes: Dict[str, Any] = field(default_factory=dict)
    relative_position: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "type": self.type,
            "bounding_box": self.bounding_box.to_dict(),
            "center": list(self.center),
            "text": self.text,
            "confidence": self.confidence,
            "parent": self.parent,
            "children": self.children,
            "attributes": self.attributes,
            "relative_position": self.relative_position,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "GroundedElement":
        return cls(
            id=d["id"],
            label=d["label"],
            type=d["type"],
            bounding_box=BoundingBox.from_dict(d["bounding_box"]),
            center=tuple(d["center"]),
            text=d.get("text", ""),
            confidence=float(d.get("confidence", 1.0)),
            parent=d.get("parent"),
            children=list(d.get("children", [])),
            attributes=dict(d.get("attributes", {})),
            relative_position=d.get("relative_position", ""),
        )


def compute_relative_position(bbox: BoundingBox, screen_res: Tuple[int, int]) -> str:
    """Classifies which sector of the screen an element resides in."""
    if not screen_res or screen_res == (0, 0):
        return "CENTER"
    
    cx, cy = bbox.center
    sw, sh = screen_res
    
    # 3x3 sectors
    x_sector = "LEFT" if cx < sw / 3 else ("RIGHT" if cx > 2 * sw / 3 else "CENTER")
    y_sector = "TOP" if cy < sh / 3 else ("BOTTOM" if cy > 2 * sh / 3 else "CENTER")
    
    if x_sector == "CENTER" and y_sector == "CENTER":
        return "CENTER"
    if x_sector == "CENTER":
        return y_sector
    if y_sector == "CENTER":
        return x_sector
        
    return f"{y_sector}_{x_sector}"


def ground_scene_elements(scene: VisualScene) -> List[GroundedElement]:
    """
    Parses VisualScene elements, creates unique default IDs,
    calculates centers, hierarchy and positions.
    """
    elements: List[GroundedElement] = []
    screen_res = scene.resolution or (1920, 1080)
    
    # First pass: Instantiate GroundedElements
    for idx, raw in enumerate(scene.elements):
        bbox = raw.bounding_box
        if not bbox:
            # Generate dummy bbox at center if not provided
            bbox = BoundingBox(x=screen_res[0]//2 - 10, y=screen_res[1]//2 - 10, width=20, height=20)
            
        elem_id = raw.attributes.get("id") or f"{raw.type}_{idx}"
        
        grounded = GroundedElement(
            id=elem_id,
            label=raw.label or f"unlabeled {raw.type}",
            type=raw.type or "element",
            bounding_box=bbox,
            center=bbox.center,
            text=raw.text or raw.label or "",
            confidence=raw.confidence or 0.9,
            attributes=dict(raw.attributes),
            relative_position=compute_relative_position(bbox, screen_res),
        )
        elements.append(grounded)
        
    # Second pass: Compute hierarchy containment rules (which bbox is inside which)
    # Simple containment rule: A is inside B if B contains A completely and B has larger area.
    for a in elements:
        abox = a.bounding_box
        possible_parents = []
        for b in elements:
            if a.id == b.id:
                continue
            bbox = b.bounding_box
            # Check if abox is inside bbox
            is_inside = (
                abox.x >= bbox.x and
                abox.y >= bbox.y and
                (abox.x + abox.width) <= (bbox.x + bbox.width) and
                (abox.y + abox.height) <= (bbox.y + bbox.height)
            )
            if is_inside and bbox.area > abox.area:
                possible_parents.append(b)
                
        if possible_parents:
            # The smallest container is the direct parent
            parent = min(possible_parents, key=lambda p: p.bounding_box.area)
            a.parent = parent.id
            if a.id not in parent.children:
                parent.children.append(a.id)
                
    return elements
