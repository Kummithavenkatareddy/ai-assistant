"""Deterministic Runtime Readiness & Independent State Dimension Projection."""

from __future__ import annotations

from typing import Any, List, Optional

from contracts.events import RuntimeReadinessProjection
from events.bus import get_event_bus
from events.state import (
    get_audio_frames_received,
    get_runtime_dimensions,
    get_system_state,
    get_vad_active,
)


def project_runtime_readiness(
    *,
    execution_ready: bool,
    runtime: Optional[Any] = None,
    task_store: Optional[Any] = None,
    approval_manager: Optional[Any] = None,
) -> RuntimeReadinessProjection:
    """Compute honest readiness and independent subsystem state without mutating state."""
    dims = get_runtime_dimensions()
    degraded: List[str] = []

    runtime_started = bool(getattr(runtime, "is_started", False)) if runtime is not None else False
    runtime_shutdown = bool(getattr(runtime, "is_shutdown", False)) if runtime is not None else False
    sched = getattr(runtime, "scheduler", None) if runtime is not None else None
    scheduler_ready = bool(sched is not None and not getattr(sched, "is_shutdown", False))
    bus = getattr(runtime, "event_bus", None) if runtime is not None else None
    if bus is None:
        bus = get_event_bus()
    event_bus_ready = bool(bus is not None and not getattr(bus, "is_shutdown", False))

    if runtime is None or not runtime_started or runtime_shutdown:
        degraded.append("runtime_not_ready")
    if not scheduler_ready:
        degraded.append("scheduler_unavailable")
    if not event_bus_ready:
        degraded.append("event_bus_unavailable")

    active_tasks_count = 0
    if task_store is not None and hasattr(task_store, "get_nonterminal_canonical_tasks"):
        try:
            active_tasks_count = len(task_store.get_nonterminal_canonical_tasks())
        except Exception:
            degraded.append("task_store_error")

    pending_approvals_count = 0
    if approval_manager is not None and hasattr(approval_manager, "list_pending_approvals"):
        try:
            pending_approvals_count = len(approval_manager.list_pending_approvals())
        except Exception:
            degraded.append("approval_manager_error")

    effective_ready = bool(execution_ready and runtime_started and not runtime_shutdown and scheduler_ready)

    return RuntimeReadinessProjection(
        execution_ready=effective_ready,
        runtime_started=runtime_started,
        runtime_shutdown=runtime_shutdown,
        scheduler_ready=scheduler_ready,
        event_bus_ready=event_bus_ready,
        system_state=get_system_state(),
        voice_input_state=str(dims.get("voice_input_state", "IDLE")),
        speech_playback_state=str(dims.get("speech_playback_state", "IDLE")),
        conversation_state=str(dims.get("conversation_state", "IDLE")),
        active_tasks_count=active_tasks_count,
        pending_approvals_count=pending_approvals_count,
        vad_active=get_vad_active(),
        audio_frames_received=get_audio_frames_received(),
        degraded_reasons=degraded,
    )


__all__ = ["project_runtime_readiness"]
