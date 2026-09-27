"""
Coordinate Mapper module.
Handles resolution scaling, coordinate normalization, DPI calculations, and safe click points.
"""

from typing import Tuple
from contracts.vision import BoundingBox
from logs.logger import logger

# Try loading win32 API components for scaling checks
try:
    import ctypes
    import win32api
    import win32con
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False


class CoordinateMapper:
    """Performs geometric mappings and pixel scaling between screens and model resolution boxes."""

    @staticmethod
    def get_physical_screen_resolution() -> Tuple[int, int]:
        """Returns the primary monitor resolution in physical display pixels."""
        if HAS_WIN32:
            try:
                # Direct windows API call to fetch physical width and height
                w = ctypes.windll.user32.GetSystemMetrics(0)
                h = ctypes.windll.user32.GetSystemMetrics(1)
                return w, h
            except Exception as e:
                logger.warning(f"[CoordinateMapper] Failed user32 GetSystemMetrics: {e}")
        return 1920, 1080

    @staticmethod
    def get_dpi_scaling_factor() -> float:
        """Returns the DPI scale factor (e.g., 1.25 or 1.5). Defaults to 1.0."""
        if HAS_WIN32:
            try:
                hdc = ctypes.windll.user32.GetDC(0)
                # LOGPIXELSX = 88
                logical_dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)
                ctypes.windll.user32.ReleaseDC(0, hdc)
                return logical_dpi / 96.0
            except Exception as e:
                logger.warning(f"[CoordinateMapper] Failed DeviceCaps DPI retrieval: {e}")
        return 1.0

    @staticmethod
    def scale_point(
        point: Tuple[int, int], 
        source_res: Tuple[int, int], 
        target_res: Tuple[int, int]
    ) -> Tuple[int, int]:
        """Scales pixel point coordinate between source and target resolutions."""
        sx, sy = source_res
        tx, ty = target_res
        
        if sx == 0 or sy == 0:
            return point
            
        px, py = point
        rx = px / sx
        ry = py / sy
        
        return int(rx * tx), int(ry * ty)

    @classmethod
    def scale_bounding_box(
        cls, 
        bbox: BoundingBox, 
        source_res: Tuple[int, int], 
        target_res: Tuple[int, int]
    ) -> BoundingBox:
        """Scales BoundingBox parameters between coordinate resolutions."""
        sx, sy = source_res
        tx, ty = target_res
        
        if sx == 0 or sy == 0 or sx == tx and sy == ty:
            return bbox
            
        x, y = cls.scale_point((bbox.x, bbox.y), source_res, target_res)
        w = int((bbox.width / sx) * tx)
        h = int((bbox.height / sy) * ty)
        
        return BoundingBox(x=x, y=y, width=w, height=h)

    @staticmethod
    def safe_click_point(bbox: BoundingBox, margin_percent: float = 0.1) -> Tuple[int, int]:
        """
        Calculates a safe target click point. 
        Defaults to the exact center of the bounding box.
        """
        cx = bbox.x + bbox.width // 2
        cy = bbox.y + bbox.height // 2
        return cx, cy

    @staticmethod
    def normalize_point(point: Tuple[int, int], resolution: Tuple[int, int]) -> Tuple[float, float]:
        """Converts pixel coordinate point into a normalized space (0.0 to 1.0)."""
        w, h = resolution
        if w == 0 or h == 0:
            return 0.0, 0.0
        return float(point[0] / w), float(point[1] / h)

    @staticmethod
    def denormalize_point(norm_point: Tuple[float, float], resolution: Tuple[int, int]) -> Tuple[int, int]:
        """Translates normalized 0.0-1.0 coordinate point back into absolute screen pixels."""
        w, h = resolution
        return int(norm_point[0] * w), int(norm_point[1] * h)
