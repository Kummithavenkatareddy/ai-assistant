"""Lightweight pixel downscaling, JPEG encoding, and ChangeGate optimization.

Adapted from Freefall (MIT License, Copyright (c) 2026 Freefall contributors;
reference source: `freefall/src/freefall/capture/gate.py` (SHA-256: 057FBC9F...),
LICENSE SHA-256: 88609E5AF51D7179633B2F967375596B4D99DC9F3C58D713D3BE57B23BA9D9AD) with thread safety,
diff-fraction computation, and changed-region bounding box mapping for SAM.

ChangeGate is strictly an efficiency and change-event trigger mechanism:
- Luminance diff can miss sub-pixel / color-only deltas.
- Animations/cursors can trigger pixel deltas without semantic UI changes.
- Static pixels never prove semantic DOM or accessibility actionability.
"""

from __future__ import annotations

import io
import threading
import time
from typing import Optional, Tuple

from PIL import Image, ImageChops, ImageStat

from contracts.perception import ChangeDetectionResult

THUMB_SIZE = (96, 60)
DIFF_PIXEL_DELTA = 12


def fit_size(width: int, height: int, max_edge: int) -> Tuple[int, int]:
    """Return dimensions scaled cleanly so max(w, h) <= max_edge without upscaling."""
    long_edge = max(width, height)
    if long_edge <= 0:
        return (1, 1)
    if long_edge <= max_edge:
        return (width, height)
    scale = max_edge / float(long_edge)
    return (max(1, round(width * scale)), max(1, round(height * scale)))


def downscale(img: Image.Image, max_edge: int) -> Image.Image:
    """Downscale PIL Image when larger than `max_edge` using bilinear filtering."""
    size = fit_size(img.width, img.height, max_edge)
    if size == img.size:
        return img
    return img.resize(size, Image.Resampling.BILINEAR)


def encode_jpeg(img: Image.Image, quality: int = 70) -> bytes:
    """Encode PIL Image into compact RGB JPEG bytes in memory."""
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=int(quality), optimize=False)
    return buf.getvalue()


def make_luma_thumbnail(img: Image.Image, thumb_size: Tuple[int, int] = THUMB_SIZE) -> Image.Image:
    """Return compact grayscale thumbnail (`96x60`) for fast luminance diffing."""
    return img.convert("L").resize(thumb_size, Image.Resampling.BILINEAR)


class ChangeGate:
    """Thread-safe luminance ChangeGate with duplicate suppression and heartbeat retention."""

    def __init__(
        self,
        threshold: float = 1.5,
        heartbeat_s: float = 2.0,
        diff_pixel_delta: int = DIFF_PIXEL_DELTA,
        thumb_size: Tuple[int, int] = THUMB_SIZE,
    ) -> None:
        self._lock = threading.Lock()
        self.threshold = max(0.05, float(threshold))
        self.heartbeat_s = max(0.2, float(heartbeat_s))
        self.diff_pixel_delta = max(1, int(diff_pixel_delta))
        self.thumb_size = thumb_size
        self._last_thumb: Optional[Image.Image] = None
        self._last_kept_t: Optional[float] = None
        self._last_checked_t: Optional[float] = None

    def reset(self) -> None:
        """Reset comparison baseline (must be called on scope change or privacy purge)."""
        with self._lock:
            self._last_thumb = None
            self._last_kept_t = None
            self._last_checked_t = None

    @property
    def last_checked_monotonic(self) -> Optional[float]:
        with self._lock:
            return self._last_checked_t

    @property
    def last_kept_monotonic(self) -> Optional[float]:
        with self._lock:
            return self._last_kept_t

    def evaluate(self, img: Image.Image, now_monotonic: float) -> ChangeDetectionResult:
        """Evaluate whether frame differs meaningfully or satisfies heartbeat interval."""
        t0 = time.perf_counter()
        thumb = make_luma_thumbnail(img, self.thumb_size)

        with self._lock:
            self._last_checked_t = now_monotonic
            prev = self._last_thumb
            if prev is None or prev.size != thumb.size:
                mean_diff = 255.0
                diff_fraction = 1.0
                diff_box = (0, 0, img.width, img.height)
                meaningful_change = True
            else:
                delta_img = ImageChops.difference(prev, thumb)
                mean_diff = float(ImageStat.Stat(delta_img).mean[0])
                px_thr = self.diff_pixel_delta
                binary = delta_img.point(lambda p: 255 if p >= px_thr else 0)
                hist = binary.histogram()
                changed_pixels = hist[255] if len(hist) > 255 else 0
                total_pixels = max(1, thumb.width * thumb.height)
                diff_fraction = changed_pixels / float(total_pixels)
                bbox = binary.getbbox()
                if bbox is not None:
                    sx = img.width / float(thumb.width)
                    sy = img.height / float(thumb.height)
                    x0 = max(0, int(bbox[0] * sx))
                    y0 = max(0, int(bbox[1] * sy))
                    x1 = min(img.width, max(x0 + 1, int(bbox[2] * sx + 0.999)))
                    y1 = min(img.height, max(y0 + 1, int(bbox[3] * sy + 0.999)))
                    diff_box = (x0, y0, x1 - x0, y1 - y0)
                else:
                    diff_box = None
                meaningful_change = mean_diff >= self.threshold

            is_heartbeat = (
                not meaningful_change
                and (self._last_kept_t is None or (now_monotonic - self._last_kept_t) >= self.heartbeat_s)
            )
            should_retain = meaningful_change or is_heartbeat
            if should_retain:
                self._last_thumb = thumb
                self._last_kept_t = now_monotonic

        latency_ms = (time.perf_counter() - t0) * 1000.0
        return ChangeDetectionResult(
            should_retain=should_retain,
            meaningful_change=meaningful_change,
            is_heartbeat=is_heartbeat,
            mean_abs_diff=mean_diff,
            diff_fraction=diff_fraction,
            diff_box=diff_box,
            threshold_used=self.threshold,
            evaluated_monotonic=now_monotonic,
            latency_ms=latency_ms,
        )
