"""Runtime-neutral immutable contracts for SAM Phase P0-C Input Arbitration & Emergency Stop.

Strict Contract Layer Purity (`AGENTS.md` Section 3.5):
- Standard library and ``typing`` imports ONLY.
- Zero runtime, security, execution, UI, ctypes, or provider imports.
- Operational synthetic markers (``SAM_SYNTHETIC_INPUT_TAG``) distinguish
  SAM-originated native ``SendInput`` traffic from physical user events for
  arbiter suppression; they are NOT cryptographic authentication tokens.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Optional, Tuple


# Operational dwExtraInfo marker attached ONLY to SAM-originated native SendInput events.
# Not a cryptographic credential or permission token.
SAM_SYNTHETIC_INPUT_TAG: int = 0x53414D01


class InputOrigin(str, Enum):
    """Classification of an observed low-level OS or internal input event."""

    USER_PHYSICAL = "USER_PHYSICAL"
    SAM_SYNTHETIC = "SAM_SYNTHETIC"
    FOREIGN_INJECTED = "FOREIGN_INJECTED"
    UNKNOWN = "UNKNOWN"
    NON_INPUT_EVENT = "NON_INPUT_EVENT"


class InputActivityKind(str, Enum):
    """Minimal event categories (never stores typed characters or raw keylogs)."""

    KEY_DOWN = "KEY_DOWN"
    KEY_UP = "KEY_UP"
    MOUSE_DOWN = "MOUSE_DOWN"
    MOUSE_UP = "MOUSE_UP"
    MOUSE_MOVE = "MOUSE_MOVE"
    MOUSE_WHEEL = "MOUSE_WHEEL"


class SafetyState(str, Enum):
    """Authoritative safety latch state governing action dispatch."""

    NORMAL = "NORMAL"
    TAKEOVER_PAUSED = "TAKEOVER_PAUSED"
    QUIESCING = "QUIESCING"
    EMERGENCY_STOP_LATCHED = "EMERGENCY_STOP_LATCHED"
    HOOK_UNAVAILABLE_SUSPENDED = "HOOK_UNAVAILABLE_SUSPENDED"


class CancellationReason(str, Enum):
    """Structured cause of interruption, takeover, or emergency stopping."""

    NONE = "NONE"
    USER_COMMAND = "USER_COMMAND"
    VOICE_BARGE_IN = "VOICE_BARGE_IN"
    USER_TAKEOVER = "USER_TAKEOVER"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    HOOK_FAILURE_FAIL_SAFE = "HOOK_FAILURE_FAIL_SAFE"
    FOREGROUND_SWITCH = "FOREGROUND_SWITCH"
    FOREIGN_INPUT_REVALIDATION = "FOREIGN_INPUT_REVALIDATION"
    SHUTDOWN = "SHUTDOWN"
    TIMEOUT = "TIMEOUT"


class HookHealthStatus(str, Enum):
    """Lifecycle and delivery health status for Windows low-level input hooks."""

    DISABLED = "DISABLED"
    STARTING = "STARTING"
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    STOPPED = "STOPPED"


class ExecutionLeaseState(str, Enum):
    """Ownership lifecycle of a foreground GUI or resource execution lease."""

    IDLE = "IDLE"
    ACTIVE = "ACTIVE"
    QUIESCING = "QUIESCING"
    RELEASED = "RELEASED"


@dataclass(frozen=True)
class InputActivity:
    """Minimal ephemeral OS input metadata (zero characters/passwords/trajectories)."""

    kind: InputActivityKind
    origin: InputOrigin
    monotonic_ts: float
    is_escape: bool = False
    is_repeat: bool = False
    delta_px: float = 0.0
    x: int = 0
    y: int = 0
    dw_extra_info: int = 0

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind.value,
            "origin": self.origin.value,
            "monotonic_ts": round(self.monotonic_ts, 6),
            "is_escape": self.is_escape,
            "is_repeat": self.is_repeat,
        }


@dataclass(frozen=True)
class UserTakeoverEvent:
    """Immutable audit record emitted when physical/foreign input yields foreground control."""

    event_id: str
    safety_generation: int
    origin: InputOrigin
    activity_kind: InputActivityKind
    monotonic_ts: float
    affected_task_ids: Tuple[str, ...] = ()
    reason: str = "physical_user_takeover"

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "safety_generation": self.safety_generation,
            "origin": self.origin.value,
            "activity_kind": self.activity_kind.value,
            "monotonic_ts": round(self.monotonic_ts, 6),
            "affected_task_ids": list(self.affected_task_ids),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class EmergencyStopEvent:
    """Immutable audit record emitted when double-Escape or trusted UI stop latches."""

    event_id: str
    safety_generation: int
    trigger_source: str
    reason: str
    monotonic_ts: float
    affected_task_ids: Tuple[str, ...] = ()
    perception_revoked: bool = False

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "safety_generation": self.safety_generation,
            "trigger_source": self.trigger_source,
            "reason": self.reason,
            "monotonic_ts": round(self.monotonic_ts, 6),
            "affected_task_ids": list(self.affected_task_ids),
            "perception_revoked": self.perception_revoked,
        }


@dataclass(frozen=True)
class ExecutionLease:
    """Explicit foreground execution lease pinned to a safety generation."""

    lease_id: str
    owner_task_id: str
    surface_kind: str
    resource_ids: Tuple[str, ...]
    safety_generation: int
    acquired_monotonic: float
    state: ExecutionLeaseState = ExecutionLeaseState.ACTIVE
    session_id: str = ""
    is_foreground_gui: bool = True

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "lease_id": self.lease_id,
            "owner_task_id": self.owner_task_id,
            "surface_kind": self.surface_kind,
            "resource_ids": list(self.resource_ids),
            "safety_generation": self.safety_generation,
            "acquired_monotonic": round(self.acquired_monotonic, 6),
            "state": self.state.value,
            "session_id": self.session_id,
            "is_foreground_gui": self.is_foreground_gui,
        }


@dataclass(frozen=True)
class DispatchAuthorization:
    """Result of deterministic pre-dispatch safety gate validation."""

    allowed: bool
    safety_state: SafetyState
    safety_generation: int
    lease_id: str = ""
    cancellation_reason: CancellationReason = CancellationReason.NONE
    detail: str = ""

    @property
    def state(self) -> SafetyState:
        return self.safety_state

    @property
    def is_emergency_stop(self) -> bool:
        return (
            self.safety_state == SafetyState.EMERGENCY_STOP_LATCHED
            or self.cancellation_reason == CancellationReason.EMERGENCY_STOP
        )

    @property
    def reason(self) -> str:
        return self.detail

    @property
    def error_code(self) -> str:
        if self.allowed:
            return "NONE"
        if self.is_emergency_stop:
            return "EMERGENCY_STOP_BLOCKED"
        if self.safety_state == SafetyState.TAKEOVER_PAUSED:
            return "USER_TAKEOVER_ACTIVE"
        if self.safety_state == SafetyState.HOOK_UNAVAILABLE_SUSPENDED:
            return "INPUT_ARBITER_UNHEALTHY"
        return "SAFETY_BLOCKED"

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "allowed": self.allowed,
            "safety_state": self.safety_state.value,
            "safety_generation": self.safety_generation,
            "lease_id": self.lease_id,
            "cancellation_reason": self.cancellation_reason.value,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class QuiescenceStatus:
    """Executor quiescence & resource-release status during cancellation or takeover."""

    task_id: str
    lease_id: str
    executor_quiesced: bool
    resources_released: bool
    pending_operations: int = 0
    detail: str = ""
    monotonic_ts: float = 0.0

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "lease_id": self.lease_id,
            "executor_quiesced": self.executor_quiesced,
            "resources_released": self.resources_released,
            "pending_operations": self.pending_operations,
            "detail": self.detail,
            "monotonic_ts": round(self.monotonic_ts, 6),
        }


@dataclass(frozen=True)
class InputHookHealth:
    """Non-keylogging OS input hook health snapshot."""

    status: HookHealthStatus
    keyboard_hook_installed: bool = False
    mouse_hook_installed: bool = False
    thread_alive: bool = False
    last_pump_monotonic: float = 0.0
    last_error: str = ""
    restart_blocked: bool = False

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status.value,
            "keyboard_hook_installed": self.keyboard_hook_installed,
            "mouse_hook_installed": self.mouse_hook_installed,
            "thread_alive": self.thread_alive,
            "last_pump_monotonic": round(self.last_pump_monotonic, 6),
            "last_error": self.last_error,
            "restart_blocked": self.restart_blocked,
        }


__all__ = [
    "SAM_SYNTHETIC_INPUT_TAG",
    "InputOrigin",
    "InputActivityKind",
    "SafetyState",
    "CancellationReason",
    "HookHealthStatus",
    "ExecutionLeaseState",
    "InputActivity",
    "UserTakeoverEvent",
    "EmergencyStopEvent",
    "ExecutionLease",
    "DispatchAuthorization",
    "QuiescenceStatus",
    "InputHookHealth",
]
