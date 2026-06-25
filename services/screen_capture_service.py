import base64
import io
import time
from datetime import datetime
from typing import Optional, Dict, Any, Tuple
from PIL import Image, ImageGrab
from logs.logger import logger

# Import pywin32 components safely
try:
    import win32gui
    import win32api
    import win32con
    import win32process
    HAS_WIN32 = True
except ImportError:
    logger.warning("[ScreenCaptureService] pywin32 is not installed or unavailable.")
    HAS_WIN32 = False

class ScreenCaptureService:
    """Service to capture screen displays, active windows, or custom bounds on Windows."""

    @staticmethod
    def get_monitor_count() -> int:
        """Returns the number of connected monitors."""
        if HAS_WIN32:
            try:
                monitors = win32api.EnumDisplayMonitors()
                return len(monitors)
            except Exception as e:
                logger.warning(f"[ScreenCaptureService] Error counting monitors: {e}")
        return 1

    @staticmethod
    def get_active_window_title() -> str:
        """Returns the title text of the active foreground window."""
        if HAS_WIN32:
            try:
                hwnd = win32gui.GetForegroundWindow()
                if hwnd:
                    title = win32gui.GetWindowText(hwnd)
                    if title:
                        return title.strip()
            except Exception as e:
                logger.warning(f"[ScreenCaptureService] Error getting active window title: {e}")
        return "Unknown Application"

    @classmethod
    def capture_primary_monitor(cls) -> Dict[str, Any]:
        """Captures the primary monitor screen."""
        logger.info("[ScreenCaptureService] Capturing primary monitor...")
        img = ImageGrab.grab(all_screens=False)
        return cls._process_captured_image(img)

    @classmethod
    def capture_all_monitors(cls) -> Dict[str, Any]:
        """Captures all active monitor screens as a single canvas."""
        logger.info("[ScreenCaptureService] Capturing all monitors...")
        # ImageGrab.grab(all_screens=True) grabs the entire virtual display coordinate space
        img = ImageGrab.grab(all_screens=True)
        return cls._process_captured_image(img)

    @classmethod
    def capture_active_window(cls) -> Dict[str, Any]:
        """Captures the bounds of the active foreground window, falling back to primary monitor if fails."""
        logger.info("[ScreenCaptureService] Capturing active window...")
        if HAS_WIN32:
            try:
                hwnd = win32gui.GetForegroundWindow()
                if hwnd:
                    # GetWindowRect returns left, top, right, bottom
                    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                    
                    # Coordinate sanity checks
                    width = right - left
                    height = bottom - top
                    if width > 10 and height > 10:
                        img = ImageGrab.grab(bbox=(left, top, right, bottom))
                        return cls._process_captured_image(img)
                    else:
                        logger.warning(f"[ScreenCaptureService] Window dimensions too small ({width}x{height}), falling back to primary screen.")
            except Exception as e:
                logger.error(f"[ScreenCaptureService] Failed to capture active window bounds: {e}, falling back.")
        
        return cls.capture_primary_monitor()

    @classmethod
    def capture_region(cls, bbox: Tuple[int, int, int, int]) -> Dict[str, Any]:
        """Captures a specific coordinate region bounded by bbox (left, top, right, bottom)."""
        logger.info(f"[ScreenCaptureService] Capturing region selection bounding box: {bbox}...")
        img = ImageGrab.grab(bbox=bbox)
        return cls._process_captured_image(img)

    @classmethod
    def compress_image(cls, img: Image.Image, max_dim: int = 1600, quality: int = 75) -> Image.Image:
        """Resizes the image if its dimensions exceed max_dim and compresses it to JPEG format in-memory."""
        # 1. Resize if needed
        w, h = img.size
        if max(w, h) > max_dim:
            if w > h:
                new_w = max_dim
                new_h = int(h * (max_dim / w))
            else:
                new_h = max_dim
                new_w = int(w * (max_dim / h))
            img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
            logger.info(f"[ScreenCaptureService] Image resized from {w}x{h} to {new_w}x{new_h}")

        # 2. Compress to JPEG bytes
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
            
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        buf.seek(0)
        return Image.open(buf)

    @classmethod
    def _process_captured_image(cls, img: Image.Image) -> Dict[str, Any]:
        """Compresses the raw screenshot, generates base64 encoding and metadata payload."""
        timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
        
        # Original resolution before compression
        orig_w, orig_h = img.size
        
        # Compress / resize image
        compressed_img = cls.compress_image(img)
        w, h = compressed_img.size
        
        # Convert compressed image to base64
        buf = io.BytesIO()
        compressed_img.save(buf, format="JPEG")
        b64_data = base64.b64encode(buf.getvalue()).decode("utf-8")
        image_b64 = f"data:image/jpeg;base64,{b64_data}"
        
        active_app = cls.get_active_window_title()
        monitor_count = cls.get_monitor_count()
        
        return {
            "image": compressed_img,
            "image_b64": image_b64,
            "metadata": {
                "resolution": [orig_w, orig_h],
                "compressed_resolution": [w, h],
                "timestamp": timestamp,
                "active_application": active_app,
                "monitor_count": monitor_count
            }
        }
