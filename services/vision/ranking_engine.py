"""
Ranking Engine module.
Implements vertical, horizontal, reading order, area, confidence, distance sorting, and ordinal resolver.
"""

import re
from typing import List, Tuple, Optional, Callable
from services.vision.ui_grounding import GroundedElement


class RankingEngine:
    """Sorts/ranks candidate elements based on spatial layout or metrics."""

    @staticmethod
    def rank(
        elements: List[GroundedElement], 
        strategy: str, 
        ref_point: Optional[Tuple[int, int]] = None,
        row_threshold: int = 20,
        custom_comparator: Optional[Callable[[GroundedElement], Any]] = None
    ) -> List[GroundedElement]:
        """
        Ranks elements based on target strategy.
        Strategies: 'vertical', 'horizontal', 'reading_order', 'confidence', 'area', 'distance', 'custom'
        """
        if not elements:
            return []
            
        strategy = strategy.lower().strip()
        
        if strategy == "vertical":
            # Sort top to bottom (ascending Y), tie-break on left-to-right (ascending X)
            return sorted(elements, key=lambda e: (e.bounding_box.y, e.bounding_box.x))
            
        elif strategy == "horizontal":
            # Sort left to right (ascending X), tie-break on top-to-bottom (ascending Y)
            return sorted(elements, key=lambda e: (e.bounding_box.x, e.bounding_box.y))
            
        elif strategy == "reading_order":
            # 1. Sort by Y coordinate first
            sorted_by_y = sorted(elements, key=lambda e: e.bounding_box.y)
            rows: List[List[GroundedElement]] = []
            
            for e in sorted_by_y:
                placed = False
                for row in rows:
                    # Check if fits in current row threshold (average Y of row)
                    avg_y = sum(item.bounding_box.y for item in row) / len(row)
                    if abs(e.bounding_box.y - avg_y) <= row_threshold:
                        row.append(e)
                        placed = True
                        break
                if not placed:
                    rows.append([e])
            
            # Sort each row left to right (ascending X)
            sorted_rows = []
            for row in rows:
                sorted_rows.extend(sorted(row, key=lambda e: e.bounding_box.x))
            return sorted_rows
            
        elif strategy == "confidence":
            # Sort high to low confidence
            return sorted(elements, key=lambda e: e.confidence, reverse=True)
            
        elif strategy == "area":
            # Sort large to small area
            return sorted(elements, key=lambda e: e.bounding_box.area, reverse=True)
            
        elif strategy == "distance":
            if not ref_point:
                # Default to screen center (960, 540)
                ref_point = (960, 540)
            rx, ry = ref_point
            return sorted(elements, key=lambda e: (e.center[0] - rx) ** 2 + (e.center[1] - ry) ** 2)
            
        elif strategy == "custom" and custom_comparator:
            return sorted(elements, key=custom_comparator)
            
        return list(elements)


ORDINAL_MAP = {
    "first": 0, "1st": 0, "top": 0, "topmost": 0, "leftmost": 0,
    "second": 1, "2nd": 1,
    "third": 2, "3rd": 2,
    "fourth": 3, "4th": 3,
    "fifth": 4, "5th": 4,
    "last": -1, "bottommost": -1, "rightmost": -1,
}

def resolve_ordinal_index(text: str) -> Optional[int]:
    """Resolves keywords like 'second', '2nd', 'last' into zero-based array index by word token matching."""
    words = re.findall(r'[a-z0-9]+', text.lower())
    for w in words:
        if w in ORDINAL_MAP:
            return ORDINAL_MAP[w]
    return None


def resolve_ordinal_match(
    elements: List[GroundedElement], 
    ordinal_text: str,
    strategy: str = "reading_order"
) -> Optional[GroundedElement]:
    """
    Ranks elements using strategy, parses the ordinal_text, and returns the matching element.
    Example: (["btn1", "btn2"], "second button") -> "btn2"
    """
    if not elements:
        return None
        
    idx = resolve_ordinal_index(ordinal_text)
    if idx is None:
        return None
        
    ranked = RankingEngine.rank(elements, strategy)
    
    # Handle negative / out of bounds safely
    try:
        return ranked[idx]
    except IndexError:
        return None
