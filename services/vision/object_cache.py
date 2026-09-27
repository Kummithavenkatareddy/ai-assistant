"""
Scene-level object cache for the Neural Vision subsystem.

Avoids redundant expensive vision API calls by caching the latest
VisualScene keyed by a desktop context fingerprint. Auto-invalidates
when the foreground context changes or when TTL expires.
"""

import time
import threading
from typing import Optional, Tuple
from logs.logger import logger
from contracts.vision import VisualScene


class ObjectCache:
    """Thread-safe cache for the latest VisualScene result."""

    def __init__(self, ttl_seconds: float = 30.0):
        """
        Args:
            ttl_seconds: Time-to-live in seconds before a cached scene expires.
        """
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._scene: Optional[VisualScene] = None
        self._context_key: Optional[str] = None
        self._timestamp: float = 0.0

    @staticmethod
    def make_context_key(foreground_app: str = "", window_title: str = "", browser_url: str = "") -> str:
        """Creates a fingerprint string from the desktop context."""
        return f"{foreground_app}|{window_title}|{browser_url}"

    def get(self, context_key: str) -> Optional[VisualScene]:
        """
        Returns cached VisualScene if context_key matches and TTL has not expired.
        Returns None otherwise.
        """
        with self._lock:
            if self._scene is None:
                return None
            if self._context_key != context_key:
                logger.debug(f"[ObjectCache] Cache MISS — context key changed")
                return None
            elapsed = time.time() - self._timestamp
            if elapsed > self._ttl:
                logger.debug(f"[ObjectCache] Cache MISS — TTL expired ({elapsed:.1f}s > {self._ttl}s)")
                self._scene = None
                return None
            logger.debug(f"[ObjectCache] Cache HIT — age {elapsed:.1f}s")
            return self._scene

    def put(self, context_key: str, scene: VisualScene) -> None:
        """Stores a VisualScene in the cache."""
        with self._lock:
            self._scene = scene
            self._context_key = context_key
            self._timestamp = time.time()
            logger.debug(f"[ObjectCache] Cached scene — key='{context_key}', elements={len(scene.elements)}")

    def invalidate(self) -> None:
        """Manually clears the cache."""
        with self._lock:
            had_data = self._scene is not None
            self._scene = None
            self._context_key = None
            self._timestamp = 0.0
            if had_data:
                logger.info("[ObjectCache] Cache invalidated")

    @property
    def is_valid(self) -> bool:
        """Returns True if the cache has a non-expired entry."""
        with self._lock:
            if self._scene is None:
                return False
            return (time.time() - self._timestamp) <= self._ttl

    @property
    def cached_scene(self) -> Optional[VisualScene]:
        """Returns cached scene regardless of key match (for read-only access)."""
        with self._lock:
            if self._scene is None:
                return None
            if (time.time() - self._timestamp) > self._ttl:
                return None
            return self._scene

    @property
    def ttl(self) -> float:
        return self._ttl

    @ttl.setter
    def ttl(self, value: float) -> None:
        with self._lock:
            self._ttl = max(1.0, value)
