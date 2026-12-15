"""Domain-neutral, non-blocking Action Visualization & Virtual Cursor controller.

Passive consumer only:
- Never executes, modifies, or authorizes tool/browser actions.
- Never modifies decision context or moves the OS cursor.
- Bounded queue (`maxsize=32`) coalesces stale events if execution outpaces rendering.
- Degrades safely on any backend exception or disabled settings.
"""

from __future__ import annotations

import queue
import re
import threading
import time
from typing import Dict, List, Optional

from contracts.visualization import (
    DEFAULT_ACTION_LABELS,
    ExecutionVisualizationEvent,
    IVisualizationBackend,
    VisualizationActionState,
    VisualizationPreferences,
    VisualizationTargetBounds,
)
from logs.logger import logger

_SENSITIVE_LABEL_RE = re.compile(
    r"\b(?:password|passwd|passcode|pin|otp|cvv|cvc|ssn|secret|token|api[_\s-]?key|credit[_\s-]?card|card[_\s-]?number|account[_\s-]?number)\b",
    re.IGNORECASE,
)


def sanitize_visual_target_label(label: str, *, is_sensitive: bool = False) -> str:
    """Strips secrets/PII and long prose from action labels before visualization."""
    if is_sensitive:
        return "Protected Field"
    clean = " ".join(str(label or "").split()).strip()
    if not clean:
        return ""
    if _SENSITIVE_LABEL_RE.search(clean):
        return "Protected Field"
    if len(clean) > 36:
        clean = clean[:33].rstrip() + "..."
    return clean


class ExecutionVisualizationController:
    """Non-blocking visual coordinator shared across capabilities."""

    _instance: Optional["ExecutionVisualizationController"] = None
    _singleton_lock = threading.Lock()

    def __init__(self, *, max_queue_size: int = 32) -> None:
        self._lock = threading.Lock()
        self._backends: Dict[str, IVisualizationBackend] = {}
        self._prefs = VisualizationPreferences()
        self._seq = 0
        self._active_task_id = ""
        self._queue: "queue.Queue[tuple[str, object]]" = queue.Queue(maxsize=max(4, int(max_queue_size)))
        self._stop_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None
        self._emitted_count = 0
        self._coalesced_count = 0
        self._cleared_count = 0
        self._last_event: Optional[ExecutionVisualizationEvent] = None

    @classmethod
    def get(cls) -> "ExecutionVisualizationController":
        if cls._instance is None:
            with cls._singleton_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_for_tests(cls) -> "ExecutionVisualizationController":
        if cls._instance is not None:
            try:
                cls._instance.shutdown()
            except Exception:
                pass
        with cls._singleton_lock:
            cls._instance = cls()
        return cls._instance

    def _ensure_worker(self) -> None:
        if self._stop_event.is_set():
            return
        if self._worker_thread is not None and self._worker_thread.is_alive():
            return
        self._worker_thread = threading.Thread(
            target=self._run_worker,
            name="SAMVisualizationWorker",
            daemon=True,
        )
        self._worker_thread.start()

    def register_backend(self, name: str, backend: IVisualizationBackend) -> None:
        with self._lock:
            self._backends[str(name)] = backend
            prefs = self._prefs
        try:
            backend.update_preferences(prefs)
        except Exception:
            pass

    def unregister_backend(self, name: str) -> None:
        with self._lock:
            be = self._backends.pop(str(name), None)
        if be is not None:
            try:
                be.shutdown()
            except Exception:
                pass

    def get_preferences(self) -> VisualizationPreferences:
        with self._lock:
            return self._prefs

    def set_preferences(self, prefs: VisualizationPreferences) -> VisualizationPreferences:
        with self._lock:
            self._prefs = prefs
            backends = list(self._backends.values())
        for be in backends:
            try:
                be.update_preferences(prefs)
            except Exception:
                pass
        if prefs.performance_mode or (not prefs.show_virtual_cursor and not prefs.highlight_active_elements):
            self.clear(reason="preferences_disabled")
        return prefs

    def _enqueue_coalesced(self, op: str, payload: object) -> None:
        self._ensure_worker()
        if self._queue.full():
            try:
                dropped_op, _ = self._queue.get_nowait()
                if dropped_op == "emit":
                    self._coalesced_count += 1
            except queue.Empty:
                pass
        try:
            self._queue.put_nowait((op, payload))
        except queue.Full:
            self._coalesced_count += 1

    def emit(
        self,
        *,
        capability: str = "browser",
        task_id: str = "",
        session_id: str = "",
        tab_id: str = "",
        target_hwnd: int = 0,
        state: VisualizationActionState = VisualizationActionState.THINKING,
        action_label: Optional[str] = None,
        target_label: str = "",
        status: str = "executing",
        bounds: Optional[VisualizationTargetBounds] = None,
        is_coordinate_backed: Optional[bool] = None,
        is_sensitive: bool = False,
        observation_id: str = "",
        sync_for_test: bool = False,
    ) -> Optional[ExecutionVisualizationEvent]:
        """Validates, sanitizes, and asynchronously dispatches a visualization event."""
        with self._lock:
            prefs = self._prefs
            self._seq += 1
            seq = self._seq
            self._active_task_id = task_id or self._active_task_id

        if prefs.performance_mode:
            return None

        clean_target = sanitize_visual_target_label(target_label, is_sensitive=is_sensitive)
        verb = action_label if action_label is not None else DEFAULT_ACTION_LABELS.get(state, "")
        if not prefs.labels_enabled:
            verb = ""
            clean_target = ""

        has_coords = bool(bounds is not None and (is_coordinate_backed if is_coordinate_backed is not None else True))
        if status == "planned":
            # Never render planned coordinates as an executed click
            has_coords = False
            bounds = None

        evt = ExecutionVisualizationEvent(
            capability=capability,
            task_id=task_id,
            session_id=session_id,
            tab_id=tab_id,
            target_hwnd=int(target_hwnd or 0),
            state=state,
            action_label=verb,
            target_label=clean_target,
            status=status,
            bounds=bounds if has_coords else None,
            is_coordinate_backed=has_coords,
            is_sensitive=bool(is_sensitive),
            observation_id=observation_id,
            sequence_no=seq,
            timestamp=time.time(),
        )
        self._emitted_count += 1
        self._last_event = evt

        if sync_for_test:
            self._dispatch_emit(evt)
        else:
            self._enqueue_coalesced("emit", evt)
        return evt

    def clear(self, task_id: Optional[str] = None, reason: str = "", *, sync_for_test: bool = False) -> None:
        """Clears active overlays on completion, failure, cancellation, pause, or switch."""
        self._cleared_count += 1
        if sync_for_test:
            self._dispatch_clear((task_id, reason))
        else:
            self._enqueue_coalesced("clear", (task_id, reason))

    def get_metrics(self) -> Dict[str, object]:
        with self._lock:
            prefs = self._prefs.to_dict()
            backends = list(self._backends.keys())
        return {
            "emitted_count": self._emitted_count,
            "coalesced_count": self._coalesced_count,
            "cleared_count": self._cleared_count,
            "sequence_no": self._seq,
            "backends": backends,
            "preferences": prefs,
            "last_state": self._last_event.state.value if self._last_event else None,
        }

    def _dispatch_emit(self, evt: ExecutionVisualizationEvent) -> None:
        with self._lock:
            prefs = self._prefs
            backends = list(self._backends.values())
        for be in backends:
            try:
                be.emit(evt, prefs)
            except Exception as exc:
                logger.debug(f"[VISUALIZATION] Backend emit degraded cleanly: {exc}")

    def _dispatch_clear(self, info: tuple[Optional[str], str]) -> None:
        task_id, reason = info
        with self._lock:
            backends = list(self._backends.values())
        for be in backends:
            try:
                be.clear(task_id=task_id, reason=reason)
            except Exception as exc:
                logger.debug(f"[VISUALIZATION] Backend clear degraded cleanly: {exc}")

    def _run_worker(self) -> None:
        while not self._stop_event.is_set():
            try:
                op, payload = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                # Coalesce multiple queued 'emit' frames immediately to the newest pending event
                if op == "emit":
                    latest_op, latest_payload = op, payload
                    while True:
                        try:
                            n_op, n_payload = self._queue.get_nowait()
                            if n_op == "emit":
                                self._coalesced_count += 1
                                latest_op, latest_payload = n_op, n_payload
                            else:
                                self._dispatch_clear(n_payload)  # type: ignore[arg-type]
                                latest_op = ""
                                break
                        except queue.Empty:
                            break
                    if latest_op == "emit":
                        self._dispatch_emit(latest_payload)  # type: ignore[arg-type]
                elif op == "clear":
                    self._dispatch_clear(payload)  # type: ignore[arg-type]
            except Exception as exc:
                logger.debug(f"[VISUALIZATION] Worker loop handled error: {exc}")

    def shutdown(self) -> None:
        self._stop_event.set()
        with self._lock:
            backends = list(self._backends.values())
            self._backends.clear()
        for be in backends:
            try:
                be.clear(reason="shutdown")
                be.shutdown()
            except Exception:
                pass
        if self._worker_thread is not None and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=1.5)


def get_visualization_controller() -> ExecutionVisualizationController:
    return ExecutionVisualizationController.get()


__all__ = [
    "ExecutionVisualizationController",
    "get_visualization_controller",
    "sanitize_visual_target_label",
]
