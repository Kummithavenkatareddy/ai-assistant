"""Thread-safe RAM-only bounded FrameRing for SAM Phase P0-B.

Synchronization & waiting design adapted from Freefall (`freefall/src/freefall/capture/ring.py`,
SHA-256: 6AA90F25..., MIT License, Copyright (c) 2026 Freefall contributors), extended for SAM with:
- Configurable frame-count AND byte-size memory budget (default: 8 frames, 35 MiB / 36,700,160 bytes)
- Strict oversized single-frame rejection
- Dual-clock ordering (capture_start_monotonic strictly checked for post-action evidence)
- Distinct last_duplicate_check_monotonic updates without perturbing original capture timestamps
- Generation-scoped invalidation on consent revocation / privacy purge / shutdown
- Waiter wakeups & cancellation on close or purge

Security / Memory Limitation Note:
Purging releases Python object references to volatile byte buffers in RAM so garbage collection
reclaims them without touching disk. Python `bytes` objects are immutable in CPython and are NOT
cryptographically zeroed in-place in physical DRAM.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import Deque, Optional, Tuple

from contracts.perception import (
    CaptureFailureReason,
    CaptureScope,
    FrameMetadata,
    PrivacyClassification,
)


@dataclass(frozen=True)
class RetainedFrame:
    """Volatile RAM-only observation entry holding immutable metadata & compressed JPEG bytes."""

    metadata: FrameMetadata
    encoded_image_bytes: bytes


class FrameRing:
    """Thread-safe bounded RAM ring buffer enforcing count, byte, age, and generation limits."""

    DEFAULT_MAX_FRAMES = 8
    DEFAULT_MAX_BYTES = 36_700_160  # 35 MiB
    DEFAULT_MAX_AGE_SEC = 10.0

    def __init__(
        self,
        max_frames: int = DEFAULT_MAX_FRAMES,
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_age_sec: float = DEFAULT_MAX_AGE_SEC,
    ) -> None:
        self._max_frames = max(1, int(max_frames))
        self._max_bytes = max(1024, int(max_bytes))
        self._max_age_sec = max(0.2, float(max_age_sec))
        self._cond = threading.Condition(threading.RLock())
        self._frames: Deque[RetainedFrame] = deque()
        self._total_bytes: int = 0
        self._seq: int = 0
        self._generation: int = 1
        self._closed: bool = False
        self._last_changed_monotonic: Optional[float] = None
        self._changes_count: int = 0

    @property
    def max_frames(self) -> int:
        return self._max_frames

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    @property
    def max_age_sec(self) -> float:
        return self._max_age_sec

    @property
    def generation(self) -> int:
        with self._cond:
            return self._generation

    @property
    def retained_bytes(self) -> int:
        with self._cond:
            return self._total_bytes

    @property
    def retained_count(self) -> int:
        with self._cond:
            return len(self._frames)

    def push(
        self,
        metadata: FrameMetadata,
        encoded_image_bytes: bytes,
        *,
        expected_generation: Optional[int] = None,
    ) -> Tuple[bool, Optional[FrameMetadata], CaptureFailureReason]:
        """Insert a permitted frame respecting generation, privacy, count, and byte caps."""
        if not isinstance(encoded_image_bytes, (bytes, bytearray)) or not encoded_image_bytes:
            return False, None, CaptureFailureReason.BACKEND_ERROR
        payload = bytes(encoded_image_bytes)
        payload_len = len(payload)
        if payload_len > self._max_bytes:
            return False, None, CaptureFailureReason.OVERSIZED_FRAME
        if metadata.privacy_class != PrivacyClassification.PUBLIC:
            return False, None, CaptureFailureReason.PRIVACY_BLOCKED

        with self._cond:
            if self._closed:
                return False, None, CaptureFailureReason.DISABLED
            if expected_generation is not None and expected_generation != self._generation:
                return False, None, CaptureFailureReason.STALE_GENERATION
            if metadata.capture_session_generation != self._generation:
                return False, None, CaptureFailureReason.STALE_GENERATION

            self._seq += 1
            bound_meta = replace(metadata, frame_seq=self._seq, byte_length=payload_len)
            while self._frames and (
                len(self._frames) >= self._max_frames or (self._total_bytes + payload_len) > self._max_bytes
            ):
                evicted = self._frames.popleft()
                self._total_bytes = max(0, self._total_bytes - len(evicted.encoded_image_bytes))

            self._frames.append(RetainedFrame(metadata=bound_meta, encoded_image_bytes=payload))
            self._total_bytes += payload_len
            if bound_meta.change.meaningful_change:
                self._last_changed_monotonic = bound_meta.capture_start_monotonic
                self._changes_count += 1
            self._cond.notify_all()
            return True, bound_meta, CaptureFailureReason.NONE

    def note_duplicate_check(self, checked_monotonic: float, *, expected_generation: Optional[int] = None) -> bool:
        """Update `last_duplicate_check_monotonic` on newest frame without rewriting capture timestamps."""
        with self._cond:
            if self._closed or not self._frames:
                return False
            if expected_generation is not None and expected_generation != self._generation:
                return False
            newest = self._frames.pop()
            updated_meta = replace(
                newest.metadata,
                last_duplicate_check_monotonic=checked_monotonic,
                last_permitted_monotonic=checked_monotonic,
            )
            self._frames.append(RetainedFrame(metadata=updated_meta, encoded_image_bytes=newest.encoded_image_bytes))
            self._cond.notify_all()
            return True

    def latest(
        self,
        *,
        now_monotonic: Optional[float] = None,
        max_age_sec: Optional[float] = None,
        include_image_bytes: bool = True,
        expected_generation: Optional[int] = None,
        require_captured_after_monotonic: Optional[float] = None,
        requested_scope: Optional[CaptureScope] = None,
    ) -> Tuple[Optional[FrameMetadata], Optional[bytes], CaptureFailureReason]:
        """Return newest permitted entry satisfying generation, freshness, scope, and clock checks."""
        t_now = time.monotonic() if now_monotonic is None else float(now_monotonic)
        age_cap = self._max_age_sec if max_age_sec is None else max(0.05, float(max_age_sec))

        with self._cond:
            if self._closed:
                return None, None, CaptureFailureReason.DISABLED
            if expected_generation is not None and expected_generation != self._generation:
                return None, None, CaptureFailureReason.STALE_GENERATION
            if not self._frames:
                return None, None, CaptureFailureReason.SCOPE_UNAVAILABLE

            for entry in reversed(self._frames):
                meta = entry.metadata
                if meta.privacy_class != PrivacyClassification.PUBLIC:
                    continue
                if require_captured_after_monotonic is not None:
                    # Strictly compare against capture START so pre-action captures never satisfy post-action reads.
                    if meta.capture_start_monotonic <= require_captured_after_monotonic:
                        continue
                age = max(0.0, t_now - meta.capture_start_monotonic)
                if age > age_cap:
                    continue
                if requested_scope is not None:
                    if meta.capture_scope_kind != requested_scope.kind:
                        continue
                    if requested_scope.kind == CaptureScopeKind_WINDOW():
                        if requested_scope.target_hwnd and meta.window_hwnd and requested_scope.target_hwnd != meta.window_hwnd:
                            continue
                        if requested_scope.target_pid and meta.window_pid and requested_scope.target_pid != meta.window_pid:
                            continue
                img_out = entry.encoded_image_bytes if include_image_bytes else None
                return meta, img_out, CaptureFailureReason.NONE

            return None, None, CaptureFailureReason.SCOPE_UNAVAILABLE

    def wait_for_frame(
        self,
        *,
        after_capture_start_monotonic: float,
        timeout_sec: float = 2.0,
        require_change: bool = False,
        include_image_bytes: bool = True,
        expected_generation: Optional[int] = None,
    ) -> Tuple[Optional[FrameMetadata], Optional[bytes], CaptureFailureReason]:
        """Block until a frame captured *after* `after_capture_start_monotonic` arrives or aborted."""
        deadline = time.monotonic() + max(0.01, float(timeout_sec))
        with self._cond:
            while True:
                if self._closed:
                    return None, None, CaptureFailureReason.DISABLED
                if expected_generation is not None and expected_generation != self._generation:
                    return None, None, CaptureFailureReason.STALE_GENERATION
                for entry in self._frames:
                    meta = entry.metadata
                    if meta.privacy_class != PrivacyClassification.PUBLIC:
                        continue
                    if meta.capture_start_monotonic <= after_capture_start_monotonic:
                        continue
                    if require_change and not meta.change.meaningful_change:
                        continue
                    return (
                        meta,
                        (entry.encoded_image_bytes if include_image_bytes else None),
                        CaptureFailureReason.NONE,
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None, None, CaptureFailureReason.SCOPE_UNAVAILABLE
                self._cond.wait(timeout=remaining)

    def invalidate_generation(self, *, bump_generation: bool = True) -> int:
        """Purge all retained frames, optionally advance capture-session generation, and wake waiters."""
        with self._cond:
            self._frames.clear()
            self._total_bytes = 0
            if bump_generation:
                self._generation += 1
            gen = self._generation
            self._cond.notify_all()
            return gen

    def purge(self) -> int:
        """Explicit purge alias advancing generation so obsolete in-flight frames are rejected."""
        return self.invalidate_generation(bump_generation=True)

    def shutdown(self) -> None:
        """Permanently close the ring, purge volatile images, and unblock all waiters."""
        with self._cond:
            self._closed = True
            self._frames.clear()
            self._total_bytes = 0
            self._generation += 1
            self._cond.notify_all()

    def reopen(self) -> int:
        """Re-enable buffer cleanly with a fresh generation after reset."""
        with self._cond:
            self._closed = False
            self._frames.clear()
            self._total_bytes = 0
            self._generation += 1
            return self._generation


def CaptureScopeKind_WINDOW():
    from contracts.perception import CaptureScopeKind
    return CaptureScopeKind.WINDOW
