"""
Scene Tracker module.
Tracks visual elements across captures to maintain stable tracking IDs for moved or updated elements.
"""

from typing import List, Dict, Tuple, Optional
from services.vision.ui_grounding import GroundedElement
from services.vision.spatial_reasoner import compute_iou, distance_between
from logs.logger import logger


def string_similarity(s1: str, s2: str) -> float:
    """Simple exact or substring similarity score between 0.0 and 1.0."""
    s1_clean = s1.lower().strip()
    s2_clean = s2.lower().strip()
    if not s1_clean or not s2_clean:
        return 0.0
    if s1_clean == s2_clean:
        return 1.0
    if s1_clean in s2_clean or s2_clean in s1_clean:
        return 0.5
    return 0.0


class SceneTracker:
    """Tracks grounded elements across captures to maintain consistent tracking IDs."""

    def __init__(self, match_threshold: float = 0.4):
        self.match_threshold: float = match_threshold
        # Key: tracked element ID, Value: last seen GroundedElement state
        self.tracked_elements: Dict[str, GroundedElement] = {}
        self._next_id_counter: int = 1

    def clear(self) -> None:
        """Clears tracked elements cache (e.g. on workspace or context key reset)."""
        self.tracked_elements.clear()
        self._next_id_counter = 1
        logger.info("[SceneTracker] Cleared tracked elements history")

    def _generate_stable_id(self, elem_type: str) -> str:
        """Generates a stable incremental ID prefix by type (e.g. btn_5, text_11)."""
        prefix = elem_type.lower().strip()
        if not prefix:
            prefix = "element"
        elem_id = f"{prefix}_{self._next_id_counter}"
        self._next_id_counter += 1
        return elem_id

    def track_scene(self, new_elements: List[GroundedElement]) -> List[GroundedElement]:
        """
        Updates tracked elements, maps matching historical IDs, 
        and registers new elements with stable tracking IDs.
        """
        matched_results: List[GroundedElement] = []
        unmatched_new = list(new_elements)
        
        # We will attempt to associate each tracked item with the best matching new item
        assigned_new_ids = set()
        new_id_mappings: Dict[str, str] = {} # temporary map from new initial id to historical tracked id
        
        for tracked_id, old_elem in list(self.tracked_elements.items()):
            best_new_elem = None
            best_score = -1.0
            
            for new_elem in unmatched_new:
                if new_elem.id in assigned_new_ids:
                    continue
                if new_elem.type != old_elem.type:
                    continue
                    
                # Calculate association metrics
                iou = compute_iou(old_elem, new_elem)
                lbl_sim = string_similarity(old_elem.label, new_elem.label)
                dist = distance_between(old_elem, new_elem)
                
                # Proximity score (closer center = higher score)
                max_dim = 2000.0
                proximity = max(0.0, 1.0 - (dist / max_dim))
                
                # Association score calculation
                score = (0.4 * lbl_sim) + (0.4 * iou) + (0.2 * proximity)
                
                if score > best_score:
                    best_score = score
                    best_new_elem = new_elem
                    
            if best_new_elem and best_score >= self.match_threshold:
                # Maintain the old stable tracked ID
                new_id_mappings[best_new_elem.id] = tracked_id
                assigned_new_ids.add(best_new_elem.id)
                logger.debug(
                    f"[SceneTracker] Match: tracked_id='{tracked_id}' -> "
                    f"new_elem_label='{best_new_elem.label}' (score={best_score:.2f}, IoU={compute_iou(old_elem, best_new_elem):.2f})"
                )

        # Build list of final GroundedElements with stable IDs
        updated_tracker_elements = {}
        
        for new_elem in new_elements:
            if new_elem.id in new_id_mappings:
                # Map to tracked ID
                stable_id = new_id_mappings[new_elem.id]
            else:
                # Assign a new stable incremental ID
                stable_id = self._generate_stable_id(new_elem.type)
                logger.debug(f"[SceneTracker] New element: generated_id='{stable_id}' for label='{new_elem.label}'")
                
            # Create a copy with the updated stable ID
            grounded_tracked = GroundedElement(
                id=stable_id,
                label=new_elem.label,
                type=new_elem.type,
                bounding_box=new_elem.bounding_box,
                center=new_elem.center,
                text=new_elem.text,
                confidence=new_elem.confidence,
                parent=new_elem.parent, # parent references will be corrected below
                children=list(new_elem.children),
                attributes=dict(new_elem.attributes),
                relative_position=new_elem.relative_position
            )
            matched_results.append(grounded_tracked)
            updated_tracker_elements[stable_id] = grounded_tracked
            
        # Re-map parent/children hierarchical references to the new stable IDs
        id_translation = {new_elem.id: matched_results[i].id for i, new_elem in enumerate(new_elements)}
        
        for elem in matched_results:
            if elem.parent and elem.parent in id_translation:
                elem.parent = id_translation[elem.parent]
            elem.children = [id_translation[c] for c in elem.children if c in id_translation]
            
            # Re-save updated state to tracker memory
            updated_tracker_elements[elem.id] = elem

        # Save latest tracker state
        self.tracked_elements = updated_tracker_elements
        return matched_results
