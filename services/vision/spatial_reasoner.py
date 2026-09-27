"""
Spatial Reasoner module.
Calculates distance, direction, containment, visual hierarchy, and spatial proximity queries.
"""

import math
from typing import List, Optional, Tuple
from services.vision.ui_grounding import GroundedElement


def distance_between(a: GroundedElement, b: GroundedElement) -> float:
    """Calculates Euclidean distance between centers of two GroundedElements."""
    ax, ay = a.center
    bx, by = b.center
    return math.sqrt((ax - bx) ** 2 + (ay - by) ** 2)


def is_left_of(a: GroundedElement, b: GroundedElement) -> bool:
    """True if a is to the left of b (comparing center X and right/left boundaries)."""
    # A is to the left if its center is less than B's left edge, or if its right boundary is less than B's left boundary.
    return (a.bounding_box.x + a.bounding_box.width) <= b.bounding_box.x


def is_right_of(a: GroundedElement, b: GroundedElement) -> bool:
    """True if a is to the right of b."""
    return a.bounding_box.x >= (b.bounding_box.x + b.bounding_box.width)


def is_above(a: GroundedElement, b: GroundedElement) -> bool:
    """True if a is vertically above b."""
    return (a.bounding_box.y + a.bounding_box.height) <= b.bounding_box.y


def is_below(a: GroundedElement, b: GroundedElement) -> bool:
    """True if a is vertically below b."""
    return a.bounding_box.y >= (b.bounding_box.y + b.bounding_box.height)


def is_contained_in(a: GroundedElement, b: GroundedElement) -> bool:
    """True if a's bounding box is fully contained within b's bounding box."""
    abox = a.bounding_box
    bbox = b.bounding_box
    return (
        abox.x >= bbox.x and
        abox.y >= bbox.y and
        (abox.x + abox.width) <= (bbox.x + bbox.width) and
        (abox.y + abox.height) <= (bbox.y + bbox.height)
    )


def compute_iou(a: GroundedElement, b: GroundedElement) -> float:
    """Intersection over Union (IoU) of two elements' bounding boxes."""
    boxA = a.bounding_box
    boxB = b.bounding_box
    
    # Coordinates of intersection rectangle
    xA = max(boxA.x, boxB.x)
    yA = max(boxA.y, boxB.y)
    xB = min(boxA.x + boxA.width, boxB.x + boxB.width)
    yB = min(boxA.y + boxA.height, boxB.y + boxB.height)
    
    interWidth = max(0, xB - xA)
    interHeight = max(0, yB - yA)
    interArea = interWidth * interHeight
    
    if interArea == 0:
        return 0.0
        
    unionArea = boxA.area + boxB.area - interArea
    return interArea / unionArea


class SpatialReasoner:
    """Proximity queries and spatial solvers."""

    @staticmethod
    def nearest_to(
        ref: GroundedElement, 
        candidates: List[GroundedElement], 
        direction: Optional[str] = None
    ) -> Optional[GroundedElement]:
        """Finds closest candidate element optionally filtered by direction ('left', 'right', 'above', 'below')."""
        valid_candidates = []
        
        for c in candidates:
            if c.id == ref.id:
                continue
            if direction == "left" and not is_left_of(c, ref):
                continue
            if direction == "right" and not is_right_of(c, ref):
                continue
            if direction == "above" and not is_above(c, ref):
                continue
            if direction == "below" and not is_below(c, ref):
                continue
            valid_candidates.append(c)
            
        if not valid_candidates:
            return None
            
        return min(valid_candidates, key=lambda c: distance_between(ref, c))

    @staticmethod
    def largest(candidates: List[GroundedElement]) -> Optional[GroundedElement]:
        """Returns the candidate with largest area."""
        if not candidates:
            return None
        return max(candidates, key=lambda c: c.bounding_box.area)

    @staticmethod
    def smallest(candidates: List[GroundedElement]) -> Optional[GroundedElement]:
        """Returns the candidate with smallest area."""
        if not candidates:
            return None
        return min(candidates, key=lambda c: c.bounding_box.area)

    @staticmethod
    def left_most(candidates: List[GroundedElement]) -> Optional[GroundedElement]:
        """Returns candidate closest to the left side (min X)."""
        if not candidates:
            return None
        return min(candidates, key=lambda c: c.bounding_box.x)

    @staticmethod
    def right_most(candidates: List[GroundedElement]) -> Optional[GroundedElement]:
        """Returns candidate closest to the right side (max X+W)."""
        if not candidates:
            return None
        return max(candidates, key=lambda c: c.bounding_box.x + c.bounding_box.width)

    @staticmethod
    def top_most(candidates: List[GroundedElement]) -> Optional[GroundedElement]:
        """Returns candidate closest to top (min Y)."""
        if not candidates:
            return None
        return min(candidates, key=lambda c: c.bounding_box.y)

    @staticmethod
    def bottom_most(candidates: List[GroundedElement]) -> Optional[GroundedElement]:
        """Returns candidate closest to bottom (max Y+H)."""
        if not candidates:
            return None
        return max(candidates, key=lambda c: c.bounding_box.y + c.bounding_box.height)

    @staticmethod
    def closest_to_center(candidates: List[GroundedElement], screen_res: Tuple[int, int] = (1920, 1080)) -> Optional[GroundedElement]:
        """Returns candidate center closest to screen center."""
        if not candidates:
            return None
        sx, sy = screen_res[0] // 2, screen_res[1] // 2
        return min(candidates, key=lambda c: math.sqrt((c.center[0] - sx)**2 + (c.center[1] - sy)**2))
