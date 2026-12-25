"""Canonical Bounded Runtime Telemetry & Redacted Observability Collector."""

from __future__ import annotations

from collections import deque
import contextlib
import contextvars
import re
import threading
import time
from typing import Any, Deque, Dict, Iterator, Optional

_SENSITIVE_KEYS = frozenset({
    "token",
    "auth_token",
    "session_token",
    "cookie",
    "cookies",
    "api_key",
    "secret",
    "password",
    "authorization",
    "raw_audio",
    "pcm",
    "prompt",
    "full_prompt",
    "request_headers",
    "raw_model_request",
    "headers",
    "rgb_bytes",
    "image_bytes",
    "encoded_image_bytes",
    "screenshot_bytes",
    "image_b64",
    "window_title_raw",
    "browser_url_raw",
})

_SECRET_STRING_PATTERNS = (
    re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9]{12,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z\-_]{16,}\b"),
)


def _scrub_inline_secrets(text: str) -> str:
    masked = text
    for pat in _SECRET_STRING_PATTERNS:
        masked = pat.sub("[REDACTED_SECRET]", masked)
    return masked


def redact_sensitive_fields(data: Any, *, max_depth: int = 5) -> Any:
    """Recursively strip or mask secret/credential/raw-prompt fields without erasing normal user text."""
    if max_depth <= 0:
        return "[REDACTED_DEPTH]"
    if isinstance(data, str):
        return _scrub_inline_secrets(data)
    if isinstance(data, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in data.items():
            kl = str(k).lower()
            if kl in _SENSITIVE_KEYS or any(tok in kl for tok in ("secret", "token", "cookie", "password", "api_key")):
                sanitized[str(k)] = "[REDACTED]"
            else:
                sanitized[str(k)] = redact_sensitive_fields(v, max_depth=max_depth - 1)
        return sanitized
    if isinstance(data, (list, tuple)):
        return [redact_sensitive_fields(item, max_depth=max_depth - 1) for item in data[:50]]
    return data


class TelemetryCollector:
    """Thread-safe, bounded-memory runtime telemetry aggregator."""

    def __init__(
        self,
        max_samples_per_metric: int = 200,
        max_sessions: int = 128,
        max_metrics: int = 128,
        max_counters: int = 128,
    ) -> None:
        self._max_samples = max(16, int(max_samples_per_metric))
        self._max_sessions = max(8, int(max_sessions))
        self._max_metrics = max(8, int(max_metrics))
        self._max_counters = max(8, int(max_counters))
        self._lock = threading.RLock()
        self._durations_ms: Dict[str, Deque[float]] = {}
        self._counters: Dict[str, int] = {}
        self._session_stats: Dict[str, Dict[str, Any]] = {}
        self._last_recovery_summary: Dict[str, Any] = {}

    def record_duration_ms(
        self,
        metric_name: str,
        duration_ms: float,
        *,
        session_id: Optional[str] = None,
    ) -> None:
        val = max(0.0, float(duration_ms))
        with self._lock:
            buf = self._durations_ms.get(metric_name)
            if buf is None:
                if len(self._durations_ms) >= self._max_metrics:
                    oldest_metric = next(iter(self._durations_ms))
                    self._durations_ms.pop(oldest_metric, None)
                buf = deque(maxlen=self._max_samples)
                self._durations_ms[metric_name] = buf
            buf.append(val)
            if session_id:
                self._touch_session(session_id)["last_duration_ms"][metric_name] = round(val, 3)

    def increment_counter(
        self,
        counter_name: str,
        delta: int = 1,
        *,
        session_id: Optional[str] = None,
    ) -> int:
        with self._lock:
            if counter_name not in self._counters and len(self._counters) >= self._max_counters:
                oldest_counter = next(iter(self._counters))
                self._counters.pop(oldest_counter, None)
            new_val = self._counters.get(counter_name, 0) + int(delta)
            self._counters[counter_name] = new_val
            if session_id:
                s_counters = self._touch_session(session_id)["counters"]
                s_counters[counter_name] = s_counters.get(counter_name, 0) + int(delta)
            return new_val

    def record_recovery_outcome(self, summary: Dict[str, Any]) -> None:
        with self._lock:
            self._last_recovery_summary = {
                "timestamp": time.time(),
                "summary": redact_sensitive_fields(summary),
            }

    def clear_session_telemetry(self, session_id: str) -> bool:
        with self._lock:
            return self._session_stats.pop(session_id, None) is not None

    def _touch_session(self, session_id: str) -> Dict[str, Any]:
        entry = self._session_stats.get(session_id)
        if entry is None:
            while len(self._session_stats) >= self._max_sessions:
                oldest = next(iter(self._session_stats))
                self._session_stats.pop(oldest, None)
            entry = {"updated_at": time.time(), "counters": {}, "last_duration_ms": {}}
            self._session_stats[session_id] = entry
        else:
            entry["updated_at"] = time.time()
        return entry

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            durations_summary: Dict[str, Dict[str, Any]] = {}
            for name, samples in self._durations_ms.items():
                if not samples:
                    continue
                ordered = sorted(samples)
                p95_idx = min(len(ordered) - 1, int(0.95 * (len(ordered) - 1)))
                durations_summary[name] = {
                    "count": len(ordered),
                    "avg_ms": round(sum(ordered) / len(ordered), 2),
                    "p95_ms": round(ordered[p95_idx], 2),
                    "max_ms": round(ordered[-1], 2),
                }
            return {
                "counters": dict(self._counters),
                "durations": durations_summary,
                "tracked_sessions": len(self._session_stats),
                "last_recovery": dict(self._last_recovery_summary),
            }

    def reset(self) -> None:
        with self._lock:
            self._durations_ms.clear()
            self._counters.clear()
            self._session_stats.clear()
            self._last_recovery_summary.clear()


_DEFAULT_COLLECTOR: Optional[TelemetryCollector] = None
_COLLECTOR_LOCK = threading.Lock()
_SCOPED_COLLECTOR: contextvars.ContextVar[Optional[TelemetryCollector]] = contextvars.ContextVar(
    "sam_scoped_telemetry",
    default=None,
)


@contextlib.contextmanager
def telemetry_scope(collector: Optional[TelemetryCollector]) -> Iterator[None]:
    """Bind a runtime-scoped TelemetryCollector cleanly via ContextVar without touching globals."""
    token = _SCOPED_COLLECTOR.set(collector)
    try:
        yield
    finally:
        _SCOPED_COLLECTOR.reset(token)


def get_telemetry_collector() -> TelemetryCollector:
    scoped = _SCOPED_COLLECTOR.get()
    if scoped is not None:
        return scoped
    global _DEFAULT_COLLECTOR
    if _DEFAULT_COLLECTOR is None:
        with _COLLECTOR_LOCK:
            if _DEFAULT_COLLECTOR is None:
                _DEFAULT_COLLECTOR = TelemetryCollector()
    return _DEFAULT_COLLECTOR


def reset_telemetry_collector() -> None:
    global _DEFAULT_COLLECTOR
    with _COLLECTOR_LOCK:
        if _DEFAULT_COLLECTOR is not None:
            _DEFAULT_COLLECTOR.reset()
        _DEFAULT_COLLECTOR = None


__all__ = [
    "TelemetryCollector",
    "get_telemetry_collector",
    "redact_sensitive_fields",
    "reset_telemetry_collector",
    "telemetry_scope",
]
