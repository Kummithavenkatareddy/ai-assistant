"""
Screen capture module for the Neural Vision subsystem.

Wraps the existing ScreenCaptureService into the new CaptureResult
dataclass interface. Captures are on-demand only — never continuous.
"""

import numpy as np
from datetime import datetime
from typing import Optional, Tuple
from PIL import Image
from logs.logger import logger
from contracts.vision import CaptureResult
from services.screen_capture_service import ScreenCaptureService


def _to_capture_result(payload: dict) -> CaptureResult:
    """Converts ScreenCaptureService output dict into a CaptureResult."""
    image: Image.Image = payload["image"]
    metadata = payload["metadata"]
    resolution = tuple(metadata.get("resolution", [image.width, image.height]))
    timestamp = metadata.get("timestamp", datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"))

    # Convert PIL image to numpy array
    numpy_array = np.array(image)

    return CaptureResult(
        image=image,
        numpy_array=numpy_array,
        timestamp=timestamp,
        resolution=resolution,
    )


def capture_entire_screen() -> CaptureResult:
    """Captures the primary monitor screen."""
    logger.info("[ScreenCapture] Capturing entire screen...")
    payload = ScreenCaptureService.capture_primary_monitor()
    result = _to_capture_result(payload)
    logger.info(f"[ScreenCapture] Captured {result.resolution[0]}x{result.resolution[1]}")
    return result


def capture_active_window() -> CaptureResult:
    """Captures the active foreground window."""
    logger.info("[ScreenCapture] Capturing active window...")
    payload = ScreenCaptureService.capture_active_window()
    result = _to_capture_result(payload)
    logger.info(f"[ScreenCapture] Captured active window {result.resolution[0]}x{result.resolution[1]}")
    return result


def capture_region(bbox: Tuple[int, int, int, int]) -> CaptureResult:
    """Captures a specific screen region (left, top, right, bottom)."""
    logger.info(f"[ScreenCapture] Capturing region {bbox}...")
    payload = ScreenCaptureService.capture_region(bbox)
    result = _to_capture_result(payload)
    logger.info(f"[ScreenCapture] Captured region {result.resolution[0]}x{result.resolution[1]}")
    return result
