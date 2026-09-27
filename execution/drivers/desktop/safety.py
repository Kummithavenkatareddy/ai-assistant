"""
Canonical Safety Guard module for Sam V2.
Migrated to execution/drivers/desktop/safety.py during Phase E6.
Coordinates safety boundaries, screenshot state hash comparison, and user presence validation.
"""

from typing import Tuple, Optional
import logging
from services.vision.coordinate_mapper import CoordinateMapper

logger = logging.getLogger(__name__)

try:
    import win32api
    import win32con
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False


class SafetyGuard:
    """Evaluates automation commands prior to execution to prevent damage or invalid ranges."""

    def __init__(self, confidence_threshold: float = 0.8):
        self.confidence_threshold = confidence_threshold

    def is_coordinate_safe(self, x: int, y: int) -> bool:
        """Validates that target coordinate is within physical screen bounds."""
        w, h = CoordinateMapper.get_physical_screen_resolution()
        return 0 <= x <= w and 0 <= y <= h

    def is_action_safe(
        self,
        action_type: str,
        coordinates: Optional[Tuple[int, int]] = None,
        confidence: float = 1.0
    ) -> bool:
        """Determines if the proposed coordinates and confidence meet safety thresholds."""
        if confidence < self.confidence_threshold:
            logger.warning(
                f"[SafetyGuard] Blocked action {action_type} due to low confidence: "
                f"{confidence:.2f} < {self.confidence_threshold:.2f}"
            )
            return False

        if coordinates:
            x, y = coordinates
            if not self.is_coordinate_safe(x, y):
                logger.warning(
                    f"[SafetyGuard] Blocked action {action_type} due to out of bounds coordinates: ({x}, {y})"
                )
                return False

        return True

    @staticmethod
    def calculate_screen_hash(image_data) -> str:
        """Generates a simple perceptual difference hash of the screenshot to check state change."""
        try:
            # Perceptual hash or thumbnail difference
            thumb = image_data.resize((8, 8), 3).convert("L")
            pixels = list(thumb.getdata())
            avg = sum(pixels) / 64
            bits = "".join("1" if p > avg else "0" for p in pixels)
            return hex(int(bits, 2))[2:]
        except Exception as e:
            logger.warning(f"[SafetyGuard] Failed to calculate screen state hash: {e}")
            return ""


__all__ = ["SafetyGuard"]
