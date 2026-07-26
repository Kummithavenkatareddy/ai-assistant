"""
Action Validator module.
Re-observes screen state right before execution to verify if target UI element moved or disappeared.
"""

from typing import Tuple, Optional
from vision.models import BoundingBox
from core.vision_manager import get_vision_manager
from vision.ui_grounding import GroundedElement
from vision.coordinate_mapper import CoordinateMapper
from logs.logger import logger


class ActionValidator:
    """Pre-execution layout validator."""

    @staticmethod
    def validate_and_update(
        element_id: str, 
        target_name: str, 
        original_coords: Tuple[int, int]
    ) -> Tuple[str, Tuple[int, int]]:
        """
        Re-evaluates the grounded elements on screen.
        Returns:
            status: "valid", "moved", "disappeared"
            coords: Updated target (x, y) coordinates
        """
        logger.info(f"[ActionValidator] Re-validating target '{target_name}' (ID: {element_id}) before action execution...")
        
        # Trigger fresh screen grounding
        # Note: ground_scene() runs on cached or fresh. To guarantee pre-execution check we clear cache
        get_vision_manager().invalidate_cache()
        elements = get_vision_manager().ground_scene()
        
        # 1. Search by stable ID
        matched_elem: Optional[GroundedElement] = None
        for e in elements:
            if e.id == element_id:
                matched_elem = e
                break
                
        # 2. Fallback to lookup by text name if ID not found
        if not matched_elem and target_name:
            matches = get_vision_manager().find_best_match(target_name)
            if matches:
                matched_elem = matches[0]
                
        if not matched_elem:
            logger.warning(f"[ActionValidator] Target '{target_name}' (ID: {element_id}) is no longer visible on screen")
            return "disappeared", original_coords
            
        # Check if coordinates shifted significantly
        new_x, new_y = CoordinateMapper.safe_click_point(matched_elem.bounding_box)
        orig_x, orig_y = original_coords
        
        shift_dist = ((new_x - orig_x) ** 2 + (new_y - orig_y) ** 2) ** 0.5
        if shift_dist > 15: # Significant shift threshold
            logger.info(f"[ActionValidator] Target '{target_name}' moved by {shift_dist:.1f}px. Updating coordinates to ({new_x}, {new_y})")
            return "moved", (new_x, new_y)
            
        logger.debug("[ActionValidator] Target validated. Layout position unchanged.")
        return "valid", original_coords
