"""Deterministic Safety Controller, Double-Escape KillSwitch, and Execution Leases (Phase P0-C).

Security Boundary Purity:
- Imports ONLY contracts.safety, config.settings, events, core.system_events, logs, and stdlib.
- Zero execution.*, capabilities.*, pyautogui, subprocess, or LLM imports.
- Operational hooks (cancelling tasks, revoking perception consent, hiding virtual cursor,
  releasing SAM-held keys/resources) are attached via callbacks during runtime bootstrap.
- Adapted KillSwitch & InputArbiter state machine from Freefall (MIT License, Copyright (c) 2026
  Freefall contributors; source SHA-256: ADC41A273FEA448BA63692782BC45564BC68ADA2C6C0289FD2D44FAA95260AA0,
  hooks.rs SHA-256: 191401C3988EAF6E01B9C004595BAEC79396948CA027C96245ADF4DE28BD05F6,
  LICENSE SHA-256: 88609E5AF51D7179633B2F967375596B4D99DC9F3C58D713D3BE57B23BA9D9AD).
"""

from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import threading
import time
import uuid
from dataclasses import replace
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from config.settings import get_safety_config
from contracts.safety import (
    SAM_SYNTHETIC_INPUT_TAG,
    CancellationReason,
    DispatchAuthorization,
    EmergencyStopEvent,
    ExecutionLease,
    ExecutionLeaseState,
    HookHealthStatus,
    InputActivity,
    InputActivityKind,
    InputHookHealth,
    InputOrigin,
    QuiescenceStatus,
    SafetyState,
    UserTakeoverEvent,
)
from core.system_events.event_types import SystemEventType
from events.bus import EventBus, get_event_bus
from events.telemetry import TelemetryCollector, get_telemetry_collector
from logs.logger import logger


_UNTRUSTED_RESET_SOURCES = frozenset({
    "llm",
    "model",
    "agent",
    "planner",
    "executor",
    "verifier",
    "orchestrator",
    "web",
    "web_content",
    "webpage",
    "dom",
    "tool",
    "automation",
    "script",
    "assistant",
    "sam",
    "system_llm",
    "untrusted",
    "anonymous",
    "unknown",
    "",
})

_IMPERSONATION_TOKENS = (
    "llm",
    "model",
    "agent",
    "planner",
    "executor",
    "verifier",
    "orchestrator",
    "browser",
    "playwright",
    "webpage",
    "web_content",
    "dom",
    "prompt",
    "script",
    "tool",
    "automation",
    "bot",
    "assistant",
    "sam",
    "spoof",
    "untrusted",
    "synthetic",
    "anonymous",
    "guest",
)


class DoubleEscapeKillSwitch:
    """Two distinct non-repeat non-SAM Escape key-downs within `window_s` latch emergency stop."""

    def __init__(self, window_s: float = 1.0) -> None:
        self._lock = threading.Lock()
        self.window_s = max(0.2, float(window_s))
        self._last_esc_monotonic: Optional[float] = None
        self._latched = False
        self._reason: str = ""

    @property
    def latched(self) -> bool:
        with self._lock:
            return self._latched

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def on_escape_key_down(
        self,
        monotonic_ts: float,
        *,
        origin: InputOrigin = InputOrigin.USER_PHYSICAL,
        is_repeat: bool = False,
    ) -> bool:
        """Process an Escape key-down. Ignores SAM synthetic input and held-key auto-repeats.
        Returns True ONLY on the transition that latches emergency stop.
        """
        if origin == InputOrigin.SAM_SYNTHETIC or is_repeat:
            return False
        t = float(monotonic_ts)
        with self._lock:
            if self._latched:
                return False
            if self._last_esc_monotonic is not None:
                delta = t - self._last_esc_monotonic
                if 0.0 <= delta <= self.window_s:
                    self._latched = True
                    self._reason = f"Double Escape detected within {delta:.3f}s"
                    self._last_esc_monotonic = None
                    return True
            self._last_esc_monotonic = t
            return False

    def latch(self, reason: str) -> bool:
        """Latch directly (e.g., trusted UI emergency stop or hook failure)."""
        with self._lock:
            if self._latched:
                return False
            self._latched = True
            self._reason = str(reason or "Emergency stop triggered")
            self._last_esc_monotonic = None
            return True

    def reset(self) -> None:
        """Clear latched state after explicit trusted user reset."""
        with self._lock:
            self._latched = False
            self._reason = ""
            self._last_esc_monotonic = None


class SafetyController:
    """Central runtime-owned deterministic safety latch, takeover arbiter, and execution lease gate."""

    def __init__(
        self,
        *,
        runtime_id: str = "default",
        runtime_generation: int = 1,
        isolated: bool = False,
        config: Optional[Dict[str, Any]] = None,
        event_bus: Optional[EventBus] = None,
        telemetry: Optional[TelemetryCollector] = None,
        pointer_jitter_threshold_px: float = 18.0,
        pointer_move_window_sec: float = 0.25,
        pointer_move_min_samples: int = 3,
    ) -> None:
        cfg = dict(get_safety_config() if config is None else config)
        self._runtime_id = runtime_id
        self._runtime_generation = max(1, int(runtime_generation))
        self._isolated = bool(isolated)
        self._event_bus = event_bus
        self._telemetry = telemetry

        self._enable_input_arbitration = bool(cfg.get("enable_input_arbitration", False))
        self._enable_emergency_stop_hook = bool(cfg.get("enable_emergency_stop_hook", True))
        self._double_escape_seconds = max(0.2, float(cfg.get("double_escape_seconds", 1.0)))
        self._user_takeover_enabled = bool(cfg.get("user_takeover_enabled", True))
        self._require_healthy_hooks_for_native_gui = bool(
            cfg.get("require_healthy_input_arbiter_for_native_gui", True)
        )

        self._pointer_jitter_px = max(4.0, float(pointer_jitter_threshold_px))
        self._pointer_window_s = max(0.05, float(pointer_move_window_sec))
        self._pointer_min_samples = max(2, int(pointer_move_min_samples))

        self._lock = threading.RLock()
        self._kill_switch = DoubleEscapeKillSwitch(window_s=self._double_escape_seconds)
        self._state: SafetyState = SafetyState.NORMAL
        self._safety_generation: int = 1
        self._trusted_reset_secret: bytes = secrets.token_bytes(32)
        self._last_cancellation_reason: CancellationReason = CancellationReason.NONE
        self._last_reason_detail: str = ""
        self._last_emergency_stop: Optional[EmergencyStopEvent] = None
        self._last_takeover: Optional[UserTakeoverEvent] = None
        self._hook_health = InputHookHealth(
            status=HookHealthStatus.DISABLED if not self._enable_input_arbitration else HookHealthStatus.STARTING
        )

        # Bounded recent pointer-move samples for jitter filtering: list[(ts, x, y)]
        self._recent_moves: List[Tuple[float, int, int]] = []
        self._last_coalesced_takeover_ts: float = 0.0
        self._last_coalesced_unavailable_ts: float = 0.0

        # Active leases & cooperative quiescence tracking
        self._leases: Dict[str, ExecutionLease] = {}
        self._lease_quiescence: Dict[str, QuiescenceStatus] = {}
        self._in_flight_actions: Dict[str, int] = {}  # task_id -> count
        self._cancellation_callbacks: List[Callable[[CancellationReason, str, Tuple[str, ...]], None]] = []
        self._approval_invalidator: Optional[Callable[[CancellationReason, Tuple[str, ...]], None]] = None
        self._perception_revoker: Optional[Callable[[str], int]] = None
        self._visualization_hider: Optional[Callable[[str], None]] = None
        self._held_input_releaser: Optional[Callable[[], int]] = None
        self._resource_releaser: Optional[Callable[[str], None]] = None

        # Latency & diagnostic metrics
        self._latency_records: List[Dict[str, Any]] = []
        self._counters: Dict[str, int] = {
            "emergency_stops": 0,
            "user_takeovers": 0,
            "synthetic_events_ignored": 0,
            "foreign_events_observed": 0,
            "dispatches_blocked": 0,
            "safety_resets": 0,
            "untrusted_reset_rejected": 0,
            "perception_purged_frames_on_stop": 0,
        }

    # ── Hook / Subsystem Callback Registration ───────────────────────────────

    def register_cancellation_callback(
        self, cb: Callable[[CancellationReason, str, Tuple[str, ...]], None]
    ) -> None:
        with self._lock:
            if cb not in self._cancellation_callbacks:
                self._cancellation_callbacks.append(cb)

    def register_approval_invalidator(
        self, fn: Optional[Callable[[CancellationReason, Tuple[str, ...]], None]]
    ) -> None:
        with self._lock:
            self._approval_invalidator = fn

    def register_perception_revoker(self, fn: Optional[Callable[[str], int]]) -> None:
        with self._lock:
            self._perception_revoker = fn

    def register_visualization_hider(self, fn: Optional[Callable[[str], None]]) -> None:
        with self._lock:
            self._visualization_hider = fn

    def register_held_input_releaser(self, fn: Optional[Callable[[], int]]) -> None:
        with self._lock:
            self._held_input_releaser = fn

    def register_resource_releaser(self, fn: Optional[Callable[[str], None]]) -> None:
        with self._lock:
            self._resource_releaser = fn

    # ── Execution Lease & Quiescence Tracking ────────────────────────────────

    @property
    def safety_generation(self) -> int:
        with self._lock:
            return self._safety_generation

    @property
    def state(self) -> SafetyState:
        with self._lock:
            return self._state

    @property
    def is_emergency_stopped(self) -> bool:
        with self._lock:
            return self._state == SafetyState.EMERGENCY_STOP_LATCHED or self._kill_switch.latched

    def acquire_execution_lease(
        self,
        *,
        task_id: str,
        surface_kind: str = "foreground_gui",
        resource_ids: Iterable[str] = (),
        session_id: str = "",
        is_foreground_gui: bool = True,
    ) -> Tuple[bool, Optional[ExecutionLease], str]:
        """Claim an exclusive execution lease on `surface_kind` / `resource_ids` if safe."""
        now = time.monotonic()
        clean_tid = str(task_id or "").strip()
        if not clean_tid:
            return False, None, "missing_task_id"

        res_tuple = tuple(sorted({str(r).strip().lower() for r in resource_ids if str(r).strip()}))
        with self._lock:
            if self._state != SafetyState.NORMAL:
                self._counters["dispatches_blocked"] += 1
                return False, None, f"safety_state_blocked:{self._state.value}"
            if (
                is_foreground_gui
                and surface_kind == "native_gui"
                and self._require_healthy_hooks_for_native_gui
                and self._enable_input_arbitration
                and self._hook_health.status not in (HookHealthStatus.HEALTHY, HookHealthStatus.STARTING)
            ):
                self._counters["dispatches_blocked"] += 1
                return False, None, f"input_arbiter_unhealthy:{self._hook_health.status.value}"

            # Enforce single-owner foreground exclusivity until prior lease quiesces & releases
            for active in self._leases.values():
                if active.owner_task_id == clean_tid:
                    continue
                if active.state in (ExecutionLeaseState.ACTIVE, ExecutionLeaseState.QUIESCING):
                    if is_foreground_gui and active.is_foreground_gui:
                        return False, None, f"foreground_lease_held_by:{active.owner_task_id}"
                    if set(res_tuple) & set(active.resource_ids):
                        return False, None, f"resource_lease_conflict:{active.owner_task_id}"

            lease = ExecutionLease(
                lease_id=f"lease_{uuid.uuid4().hex[:10]}",
                owner_task_id=clean_tid,
                surface_kind=surface_kind,
                resource_ids=res_tuple,
                safety_generation=self._safety_generation,
                acquired_monotonic=now,
                state=ExecutionLeaseState.ACTIVE,
                session_id=session_id,
                is_foreground_gui=bool(is_foreground_gui),
            )
            self._leases[lease.lease_id] = lease
            self._lease_quiescence[lease.lease_id] = QuiescenceStatus(
                task_id=clean_tid,
                lease_id=lease.lease_id,
                executor_quiesced=False,
                resources_released=False,
                pending_operations=0,
                monotonic_ts=now,
            )
            return True, lease, "acquired"

    def enter_in_flight(self, task_id: str) -> None:
        with self._lock:
            clean = str(task_id or "").strip()
            self._in_flight_actions[clean] = self._in_flight_actions.get(clean, 0) + 1

    def exit_in_flight(self, task_id: str) -> None:
        release_ids: List[str] = []
        with self._lock:
            clean = str(task_id or "").strip()
            cur = max(0, self._in_flight_actions.get(clean, 0) - 1)
            if cur == 0:
                self._in_flight_actions.pop(clean, None)
            else:
                self._in_flight_actions[clean] = cur
            # Check if any QUIESCING lease for this task now has 0 in-flight actions
            if cur == 0:
                for lid, lease in list(self._leases.items()):
                    if lease.owner_task_id == clean and lease.state == ExecutionLeaseState.QUIESCING:
                        release_ids.append(lid)

        for lid in release_ids:
            self.mark_executor_quiesced(lid, pending_operations=0)

    def mark_executor_quiesced(self, lease_id: str, *, pending_operations: int = 0) -> Optional[QuiescenceStatus]:
        """Confirm executor for `lease_id` has quiesced; safely release resources iff 0 in-flight."""
        now = time.monotonic()
        owner_tid = ""
        res_releaser: Optional[Callable[[str], None]] = None
        can_release = False
        with self._lock:
            lease = self._leases.get(lease_id)
            if lease is None:
                return None
            owner_tid = lease.owner_task_id
            in_flight = self._in_flight_actions.get(owner_tid, 0)
            quiesced = (in_flight == 0) and (int(pending_operations) == 0)
            if quiesced:
                self._leases[lease_id] = replace(lease, state=ExecutionLeaseState.RELEASED)
                can_release = True
                res_releaser = self._resource_releaser
            status = QuiescenceStatus(
                task_id=owner_tid,
                lease_id=lease_id,
                executor_quiesced=quiesced,
                resources_released=quiesced,
                pending_operations=max(int(pending_operations), in_flight),
                detail="quiesced_and_released" if quiesced else "waiting_in_flight_quiescence",
                monotonic_ts=now,
            )
            self._lease_quiescence[lease_id] = status

        if can_release and res_releaser is not None and owner_tid:
            try:
                res_releaser(owner_tid)
            except Exception as exc:
                logger.debug(f"[SafetyController] Resource release notice for '{owner_tid}': {exc}")
        if can_release:
            self._emit_event(SystemEventType.EXECUTION_QUIESCED, status.to_public_dict(), force=True)
        return status

    def release_execution_lease(self, lease_id: str, *, force_if_idle: bool = False) -> Tuple[bool, str]:
        """Release lease ONLY if no in-flight operations remain (never release active conflicting lock early)."""
        with self._lock:
            lease = self._leases.get(lease_id)
            if lease is None:
                return True, "unknown_or_already_released"
            in_flight = self._in_flight_actions.get(lease.owner_task_id, 0)
            if in_flight > 0 and not force_if_idle:
                self._leases[lease_id] = replace(lease, state=ExecutionLeaseState.QUIESCING)
                return False, f"quiescing_deferred:in_flight={in_flight}"
        st = self.mark_executor_quiesced(lease_id, pending_operations=0)
        return bool(st and st.resources_released), (st.detail if st else "released")

    def has_active_foreground_lease(self) -> bool:
        with self._lock:
            return any(
                lease.is_foreground_gui and lease.state == ExecutionLeaseState.ACTIVE
                for lease in self._leases.values()
            )

    def get_active_foreground_task_ids(self) -> Tuple[str, ...]:
        with self._lock:
            return tuple(
                lease.owner_task_id
                for lease in self._leases.values()
                if lease.is_foreground_gui and lease.state in (ExecutionLeaseState.ACTIVE, ExecutionLeaseState.QUIESCING)
            )

    # ── Single Authoritative Pre-Dispatch Safety Gate ────────────────────────

    def authorize_dispatch(
        self,
        *,
        task_id: str = "",
        is_foreground_gui: bool = False,
        is_native_gui: bool = False,
        lease_id: str = "",
        expected_safety_generation: Optional[int] = None,
    ) -> DispatchAuthorization:
        """Fast deterministic gate queried before planning, scheduling, tool calls, browser steps, & SendInput."""
        with self._lock:
            cur_gen = self._safety_generation
            cur_state = self._state

            if cur_state == SafetyState.EMERGENCY_STOP_LATCHED or self._kill_switch.latched:
                self._counters["dispatches_blocked"] += 1
                return DispatchAuthorization(
                    allowed=False,
                    safety_state=SafetyState.EMERGENCY_STOP_LATCHED,
                    safety_generation=cur_gen,
                    lease_id=lease_id,
                    cancellation_reason=CancellationReason.EMERGENCY_STOP,
                    detail=self._last_reason_detail or "emergency_stop_latched",
                )

            if expected_safety_generation is not None and int(expected_safety_generation) != cur_gen:
                self._counters["dispatches_blocked"] += 1
                return DispatchAuthorization(
                    allowed=False,
                    safety_state=cur_state,
                    safety_generation=cur_gen,
                    lease_id=lease_id,
                    cancellation_reason=self._last_cancellation_reason,
                    detail=f"stale_safety_generation:{expected_safety_generation}!={cur_gen}",
                )

            if cur_state == SafetyState.TAKEOVER_PAUSED and is_foreground_gui:
                self._counters["dispatches_blocked"] += 1
                return DispatchAuthorization(
                    allowed=False,
                    safety_state=cur_state,
                    safety_generation=cur_gen,
                    lease_id=lease_id,
                    cancellation_reason=CancellationReason.USER_TAKEOVER,
                    detail="user_takeover_paused_foreground_gui",
                )

            if cur_state == SafetyState.HOOK_UNAVAILABLE_SUSPENDED and is_native_gui:
                self._counters["dispatches_blocked"] += 1
                return DispatchAuthorization(
                    allowed=False,
                    safety_state=cur_state,
                    safety_generation=cur_gen,
                    lease_id=lease_id,
                    cancellation_reason=CancellationReason.HOOK_FAILURE_FAIL_SAFE,
                    detail="input_hooks_unavailable_for_native_gui",
                )

            if (
                is_native_gui
                and self._require_healthy_hooks_for_native_gui
                and self._enable_input_arbitration
                and self._hook_health.status not in (HookHealthStatus.HEALTHY, HookHealthStatus.STARTING)
            ):
                self._counters["dispatches_blocked"] += 1
                return DispatchAuthorization(
                    allowed=False,
                    safety_state=cur_state,
                    safety_generation=cur_gen,
                    lease_id=lease_id,
                    cancellation_reason=CancellationReason.HOOK_FAILURE_FAIL_SAFE,
                    detail=f"hook_health_blocked:{self._hook_health.status.value}",
                )

            if lease_id:
                lease = self._leases.get(lease_id)
                if lease is None or lease.state != ExecutionLeaseState.ACTIVE:
                    self._counters["dispatches_blocked"] += 1
                    return DispatchAuthorization(
                        allowed=False,
                        safety_state=cur_state,
                        safety_generation=cur_gen,
                        lease_id=lease_id,
                        cancellation_reason=self._last_cancellation_reason,
                        detail="execution_lease_inactive_or_revoked",
                    )

            return DispatchAuthorization(
                allowed=True,
                safety_state=cur_state,
                safety_generation=cur_gen,
                lease_id=lease_id,
                cancellation_reason=CancellationReason.NONE,
                detail="ok",
            )

    # ── Input Observation & Takeover / Double-Escape Processing ──────────────

    def on_input_activity(
        self,
        activity: InputActivity,
        *,
        foreground_active: Optional[bool] = None,
    ) -> Optional[str]:
        """Evaluate a sanitized low-level OS input activity without ever logging keystrokes.

        Returns action taken: ``None``, ``"ignored_synthetic"``, ``"takeover"``, or ``"emergency_stop"``.
        """
        if activity.origin == InputOrigin.SAM_SYNTHETIC:
            with self._lock:
                self._counters["synthetic_events_ignored"] += 1
            return "ignored_synthetic"

        if activity.origin in (InputOrigin.FOREIGN_INJECTED, InputOrigin.UNKNOWN):
            with self._lock:
                self._counters["foreign_events_observed"] += 1

        # 1. Double-Escape detection (active whenever hook emergency stop enabled, even if no task busy)
        if activity.kind == InputActivityKind.KEY_DOWN and activity.is_escape:
            if self._enable_emergency_stop_hook and self._kill_switch.on_escape_key_down(
                activity.monotonic_ts,
                origin=activity.origin,
                is_repeat=activity.is_repeat,
            ):
                self.trigger_emergency_stop(
                    source="double_escape_hook",
                    reason=f"Double Escape ({activity.origin.value})",
                    t0_input_monotonic=activity.monotonic_ts,
                )
                return "emergency_stop"

        # 2. Physical / foreign takeover detection ONLY affects active foreground GUI work
        if not self._user_takeover_enabled:
            return None

        busy = self.has_active_foreground_lease() if foreground_active is None else bool(foreground_active)
        if not busy:
            return None

        if activity.kind in (InputActivityKind.KEY_UP, InputActivityKind.MOUSE_UP):
            return None

        trigger_takeover = False
        reason_detail = f"user_input:{activity.kind.value}"

        if activity.kind in (
            InputActivityKind.KEY_DOWN,
            InputActivityKind.MOUSE_DOWN,
            InputActivityKind.MOUSE_WHEEL,
        ):
            if not activity.is_repeat:
                trigger_takeover = True
                if activity.origin in (InputOrigin.FOREIGN_INJECTED, InputOrigin.UNKNOWN):
                    reason_detail = f"foreign_or_unknown_input:{activity.origin.value}:{activity.kind.value}"
        elif activity.kind == InputActivityKind.MOUSE_MOVE:
            with self._lock:
                cutoff = activity.monotonic_ts - self._pointer_window_s
                self._recent_moves = [m for m in self._recent_moves if m[0] >= cutoff]
                self._recent_moves.append((activity.monotonic_ts, activity.x, activity.y))
                if len(self._recent_moves) >= self._pointer_min_samples:
                    x0, y0 = self._recent_moves[0][1], self._recent_moves[0][2]
                    x1, y1 = self._recent_moves[-1][1], self._recent_moves[-1][2]
                    disp = math.hypot(x1 - x0, y1 - y0)
                    if disp >= self._pointer_jitter_px or activity.delta_px >= self._pointer_jitter_px:
                        trigger_takeover = True
                        self._recent_moves.clear()
                        reason_detail = f"pointer_takeover:disp={disp:.1f}px"

        if trigger_takeover:
            self.trigger_user_takeover(
                origin=activity.origin,
                activity_kind=activity.kind,
                t0_input_monotonic=activity.monotonic_ts,
                reason=reason_detail,
            )
            return "takeover"
        return None

    def trigger_user_takeover(
        self,
        *,
        origin: InputOrigin = InputOrigin.USER_PHYSICAL,
        activity_kind: InputActivityKind = InputActivityKind.MOUSE_DOWN,
        t0_input_monotonic: Optional[float] = None,
        reason: str = "physical_user_takeover",
    ) -> UserTakeoverEvent:
        """Yield foreground GUI control to the user while preserving background non-GUI tasks."""
        t0 = time.monotonic() if t0_input_monotonic is None else float(t0_input_monotonic)
        callbacks: List[Callable[[CancellationReason, str, Tuple[str, ...]], None]] = []
        vis_hider: Optional[Callable[[str], None]] = None
        held_releaser: Optional[Callable[[], int]] = None
        app_invalidator: Optional[Callable[[CancellationReason, Tuple[str, ...]], None]] = None

        with self._lock:
            self._counters["user_takeovers"] += 1
            if self._state != SafetyState.EMERGENCY_STOP_LATCHED:
                self._state = SafetyState.TAKEOVER_PAUSED
            self._safety_generation += 1
            gen = self._safety_generation
            cancel_reason = (
                CancellationReason.FOREIGN_INPUT_REVALIDATION
                if origin in (InputOrigin.FOREIGN_INJECTED, InputOrigin.UNKNOWN)
                else CancellationReason.USER_TAKEOVER
            )
            self._last_cancellation_reason = cancel_reason
            self._last_reason_detail = str(reason)[:120]

            affected_ids: List[str] = []
            for lid, lease in list(self._leases.items()):
                if lease.is_foreground_gui and lease.state == ExecutionLeaseState.ACTIVE:
                    affected_ids.append(lease.owner_task_id)
                    in_flight = self._in_flight_actions.get(lease.owner_task_id, 0)
                    new_st = (
                        ExecutionLeaseState.QUIESCING
                        if in_flight > 0
                        else ExecutionLeaseState.RELEASED
                    )
                    self._leases[lid] = replace(lease, state=new_st)
                    self._lease_quiescence[lid] = QuiescenceStatus(
                        task_id=lease.owner_task_id,
                        lease_id=lid,
                        executor_quiesced=(in_flight == 0),
                        resources_released=(in_flight == 0),
                        pending_operations=in_flight,
                        detail="takeover_quiescing" if in_flight > 0 else "takeover_released",
                        monotonic_ts=time.monotonic(),
                    )
            affected_tuple = tuple(affected_ids)
            evt = UserTakeoverEvent(
                event_id=f"to_{uuid.uuid4().hex[:10]}",
                safety_generation=gen,
                origin=origin,
                activity_kind=activity_kind,
                monotonic_ts=time.monotonic(),
                affected_task_ids=affected_tuple,
                reason=self._last_reason_detail,
            )
            self._last_takeover = evt
            t1_latch = time.monotonic()
            callbacks = list(self._cancellation_callbacks)
            vis_hider = self._visualization_hider
            held_releaser = self._held_input_releaser
            app_invalidator = self._approval_invalidator

        self._invoke_side_effects(
            cancel_reason=cancel_reason,
            reason_detail=self._last_reason_detail,
            affected_task_ids=affected_tuple,
            callbacks=callbacks,
            approval_invalidator=app_invalidator,
            perception_revoker=None,  # Takeover preserves passive perception unless emergency stopped
            visualization_hider=vis_hider,
            held_input_releaser=held_releaser,
            foreground_only=True,
        )
        t_end = time.monotonic()
        self._record_latency("takeover", t0, t1_latch, t_end)
        self._emit_coalesced_takeover(evt)
        self._emit_event(
            SystemEventType.FOREGROUND_OWNERSHIP_REVOKED,
            {"safety_generation": gen, "affected_task_ids": list(affected_tuple), "reason": self._last_reason_detail},
            force=True,
        )
        return evt

    def trigger_emergency_stop(
        self,
        *,
        source: str = "trusted_ui",
        reason: str = "Emergency stop activated",
        session_id: Optional[str] = None,
        t0_input_monotonic: Optional[float] = None,
    ) -> EmergencyStopEvent:
        """Atomically latch emergency stop, cancel active tasks, purge perception, and hide visuals."""
        t0 = time.monotonic() if t0_input_monotonic is None else float(t0_input_monotonic)
        callbacks: List[Callable[[CancellationReason, str, Tuple[str, ...]], None]] = []
        app_invalidator: Optional[Callable[[CancellationReason, Tuple[str, ...]], None]] = None
        perc_revoker: Optional[Callable[[str], int]] = None
        vis_hider: Optional[Callable[[str], None]] = None
        held_releaser: Optional[Callable[[], int]] = None

        with self._lock:
            already_latched = self._state == SafetyState.EMERGENCY_STOP_LATCHED
            self._kill_switch.latch(reason)
            self._state = SafetyState.EMERGENCY_STOP_LATCHED
            self._safety_generation += 1
            gen = self._safety_generation
            self._last_cancellation_reason = CancellationReason.EMERGENCY_STOP
            self._last_reason_detail = f"{source}: {reason}"[:140]
            if not already_latched:
                self._counters["emergency_stops"] += 1

            affected_ids: List[str] = []
            for lid, lease in list(self._leases.items()):
                if session_id and lease.session_id and lease.session_id != session_id:
                    continue
                affected_ids.append(lease.owner_task_id)
                in_flight = self._in_flight_actions.get(lease.owner_task_id, 0)
                new_st = ExecutionLeaseState.QUIESCING if in_flight > 0 else ExecutionLeaseState.RELEASED
                self._leases[lid] = replace(lease, state=new_st)
                self._lease_quiescence[lid] = QuiescenceStatus(
                    task_id=lease.owner_task_id,
                    lease_id=lid,
                    executor_quiesced=(in_flight == 0),
                    resources_released=(in_flight == 0),
                    pending_operations=in_flight,
                    detail="emergency_quiescing" if in_flight > 0 else "emergency_released",
                    monotonic_ts=time.monotonic(),
                )
            affected_tuple = tuple(affected_ids)
            t1_latch = time.monotonic()
            callbacks = list(self._cancellation_callbacks)
            app_invalidator = self._approval_invalidator
            perc_revoker = self._perception_revoker
            vis_hider = self._visualization_hider
            held_releaser = self._held_input_releaser

        perc_revoked = self._invoke_side_effects(
            cancel_reason=CancellationReason.EMERGENCY_STOP,
            reason_detail=self._last_reason_detail,
            affected_task_ids=affected_tuple,
            callbacks=callbacks,
            approval_invalidator=app_invalidator,
            perception_revoker=perc_revoker,
            visualization_hider=vis_hider,
            held_input_releaser=held_releaser,
            foreground_only=False,
        )
        t_end = time.monotonic()
        evt = EmergencyStopEvent(
            event_id=f"estop_{uuid.uuid4().hex[:10]}",
            safety_generation=gen,
            trigger_source=str(source),
            reason=self._last_reason_detail,
            monotonic_ts=t_end,
            affected_task_ids=affected_tuple,
            perception_revoked=perc_revoked,
        )
        with self._lock:
            self._last_emergency_stop = evt

        self._record_latency("emergency_stop", t0, t1_latch, t_end)
        self._emit_event(SystemEventType.EMERGENCY_STOP_TRIGGERED, evt.to_public_dict(), force=True)
        self._emit_event(SystemEventType.EMERGENCY_STOP_LATCHED, evt.to_public_dict(), force=True)
        return evt

    def issue_trusted_reset_context(
        self,
        *,
        authorized_by: str,
        channel: str = "trusted_server_ui",
        origin: str = "",
        server_user_id: str = "",
        ttl_sec: float = 15.0,
    ) -> Dict[str, Any]:
        """Issues an internal HMAC-signed reset provenance context derived from verified server/UI auth."""
        with self._lock:
            gen = self._safety_generation
            rt_id = self._runtime_id
            secret = self._trusted_reset_secret
        issued_mono = time.monotonic()
        exp_mono = issued_mono + max(1.0, float(ttl_sec))
        nonce = secrets.token_hex(12)
        auth_norm = str(authorized_by or "").strip()
        chan_norm = str(channel or "trusted_server_ui").strip().lower()
        orig_norm = str(origin or "").strip().lower()
        uid_norm = str(server_user_id or "").strip()
        payload = f"{rt_id}|{gen}|{auth_norm}|{chan_norm}|{orig_norm}|{uid_norm}|{nonce}|{exp_mono:.6f}"
        sig = hmac.new(secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return {
            "runtime_id": rt_id,
            "safety_generation": gen,
            "authorized_by": auth_norm,
            "channel": chan_norm,
            "origin": orig_norm,
            "server_user_id": uid_norm,
            "nonce": nonce,
            "expires_monotonic": exp_mono,
            "signature": sig,
        }

    def _verify_trusted_reset_context(self, ctx: Any) -> Tuple[bool, str]:
        if not isinstance(ctx, dict):
            return False, "Missing or malformed trusted reset context"
        with self._lock:
            expected_rt = self._runtime_id
            expected_gen = self._safety_generation
            secret = self._trusted_reset_secret
        rt_id = str(ctx.get("runtime_id") or "")
        try:
            ctx_gen = int(ctx.get("safety_generation") or 0)
            exp_mono = float(ctx.get("expires_monotonic") or 0.0)
        except (TypeError, ValueError):
            return False, "Invalid reset context numeric fields"
        if rt_id != expected_rt or ctx_gen != expected_gen:
            return False, "Stale or mismatched runtime safety generation in reset context"
        if time.monotonic() > exp_mono:
            return False, "Expired trusted reset context"
        auth_norm = str(ctx.get("authorized_by") or "").strip()
        chan_norm = str(ctx.get("channel") or "").strip().lower()
        orig_norm = str(ctx.get("origin") or "").strip().lower()
        uid_norm = str(ctx.get("server_user_id") or "").strip()
        nonce = str(ctx.get("nonce") or "")
        sig = str(ctx.get("signature") or "")
        if not auth_norm or not nonce or not sig or not chan_norm:
            return False, "Incomplete trusted reset context"
        payload = f"{rt_id}|{ctx_gen}|{auth_norm}|{chan_norm}|{orig_norm}|{uid_norm}|{nonce}|{exp_mono:.6f}"
        expected_sig = hmac.new(secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            return False, "Invalid trusted reset signature"
        return True, "ok"

    def reset(
        self,
        *,
        authorized_by: str,
        source: str = "trusted_ui",
        reason: str = "Explicit user safety reset",
        trusted_context: Optional[Dict[str, Any]] = None,
        require_trusted_context: bool = False,
    ) -> Tuple[bool, str]:
        """Explicitly clear takeover pause or latched emergency stop.

        Never resurrects cancelled tasks, revoked observation consent, or stale approvals.
        Strictly rejects resets originating from LLM/model/web/tool outputs or forged provenance.
        """
        src_norm = str(source or "").strip().lower()
        auth_norm = str(authorized_by or "").strip().lower()
        if (
            not auth_norm
            or src_norm in _UNTRUSTED_RESET_SOURCES
            or any(tok in src_norm for tok in _IMPERSONATION_TOKENS)
            or any(tok in auth_norm for tok in _IMPERSONATION_TOKENS)
        ):
            with self._lock:
                self._counters["untrusted_reset_rejected"] += 1
            return False, f"Safety reset rejected from untrusted source '{source}'"

        if require_trusted_context or trusted_context is not None:
            ok_ctx, err_ctx = self._verify_trusted_reset_context(trusted_context)
            if not ok_ctx:
                with self._lock:
                    self._counters["untrusted_reset_rejected"] += 1
                return False, f"Safety reset rejected: {err_ctx}"
            if str(trusted_context.get("authorized_by") or "").strip().lower() != auth_norm:
                with self._lock:
                    self._counters["untrusted_reset_rejected"] += 1
                return False, "Safety reset rejected: authorized_by mismatch with server context"

        with self._lock:
            self._kill_switch.reset()
            self._recent_moves.clear()
            if (
                self._enable_input_arbitration
                and self._require_healthy_hooks_for_native_gui
                and self._hook_health.status == HookHealthStatus.FAILED
            ):
                self._state = SafetyState.HOOK_UNAVAILABLE_SUSPENDED
            else:
                self._state = SafetyState.NORMAL
            self._safety_generation += 1
            gen = self._safety_generation
            self._last_cancellation_reason = CancellationReason.NONE
            self._last_reason_detail = str(reason)[:120]
            # Retire any old leases explicitly without resurrecting prior owners
            for lid, lease in list(self._leases.items()):
                if lease.state != ExecutionLeaseState.RELEASED:
                    self._leases[lid] = replace(lease, state=ExecutionLeaseState.RELEASED)
            self._counters["safety_resets"] += 1

        self._emit_event(
            SystemEventType.SAFETY_RESET,
            {
                "safety_generation": gen,
                "authorized_by": str(authorized_by)[:64],
                "source": src_norm,
                "reason": str(reason)[:100],
            },
            force=True,
        )
        return True, f"Safety reset to {self._state.value} (generation={gen})"

    def update_hook_health(self, health: InputHookHealth) -> None:
        """Update OS input hook health; hook loss fail-safes active native GUI execution."""
        trigger_failsafe = False
        emit_unavailable = False
        now = time.monotonic()
        with self._lock:
            prev_status = self._hook_health.status
            self._hook_health = health
            if health.status == HookHealthStatus.FAILED:
                if prev_status != HookHealthStatus.FAILED or (now - self._last_coalesced_unavailable_ts) >= 2.0:
                    self._last_coalesced_unavailable_ts = now
                    emit_unavailable = True
                if self._enable_input_arbitration and self.has_active_foreground_lease():
                    trigger_failsafe = True
                elif self._state == SafetyState.NORMAL and self._enable_input_arbitration:
                    self._state = SafetyState.HOOK_UNAVAILABLE_SUSPENDED
                    self._safety_generation += 1
            elif health.status == HookHealthStatus.HEALTHY and self._state == SafetyState.HOOK_UNAVAILABLE_SUSPENDED:
                self._state = SafetyState.NORMAL
                self._safety_generation += 1

        if emit_unavailable:
            self._emit_event(SystemEventType.INPUT_ARBITER_UNAVAILABLE, health.to_public_dict(), force=True)
        if health.status == HookHealthStatus.HEALTHY:
            self._emit_event(SystemEventType.INPUT_ARBITER_STARTED, health.to_public_dict(), force=True)

        if trigger_failsafe:
            self.trigger_emergency_stop(
                source="input_hook_lost",
                reason=health.last_error or "Low-level input hooks lost while foreground execution active",
            )

    # ── Status, Latency & Metrics ────────────────────────────────────────────

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "runtime_id": self._runtime_id,
                "runtime_generation": self._runtime_generation,
                "isolated": self._isolated,
                "state": self._state.value,
                "safety_generation": self._safety_generation,
                "emergency_stop_latched": self._state == SafetyState.EMERGENCY_STOP_LATCHED or self._kill_switch.latched,
                "last_cancellation_reason": self._last_cancellation_reason.value,
                "last_reason_detail": self._last_reason_detail,
                "hook_health": self._hook_health.to_public_dict(),
                "active_leases": [l.to_public_dict() for l in self._leases.values() if l.state != ExecutionLeaseState.RELEASED],
                "in_flight_tasks": dict(self._in_flight_actions),
                "in_flight_actions": sum(self._in_flight_actions.values()),
                "last_takeover": self._last_takeover.to_public_dict() if self._last_takeover else None,
                "last_emergency_stop": self._last_emergency_stop.to_public_dict() if self._last_emergency_stop else None,
                "counters": dict(self._counters),
            }

    def get_latency_records(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        with self._lock:
            recs = list(self._latency_records)
            if limit is not None and int(limit) > 0:
                return recs[-int(limit):]
            return recs

    def shutdown(self) -> None:
        """Stop callbacks/leases cleanly on AppRuntime teardown without resurrecting stopped tasks."""
        with self._lock:
            self._cancellation_callbacks.clear()
            self._approval_invalidator = None
            self._perception_revoker = None
            self._visualization_hider = None
            self._held_input_releaser = None
            self._resource_releaser = None

    # ── Internal Helpers ─────────────────────────────────────────────────────

    def _invoke_side_effects(
        self,
        *,
        cancel_reason: CancellationReason,
        reason_detail: str,
        affected_task_ids: Tuple[str, ...],
        callbacks: List[Callable[[CancellationReason, str, Tuple[str, ...]], None]],
        approval_invalidator: Optional[Callable[[CancellationReason, Tuple[str, ...]], None]],
        perception_revoker: Optional[Callable[[str], int]],
        visualization_hider: Optional[Callable[[str], None]],
        held_input_releaser: Optional[Callable[[], int]],
        foreground_only: bool,
    ) -> bool:
        for cb in callbacks:
            try:
                cb(cancel_reason, reason_detail, affected_task_ids)
            except Exception as exc:
                logger.debug(f"[SafetyController] Cancellation callback warning: {exc}")

        if approval_invalidator is not None:
            try:
                approval_invalidator(cancel_reason, affected_task_ids if foreground_only else ())
            except Exception as exc:
                logger.debug(f"[SafetyController] Approval invalidation warning: {exc}")

        perc_revoked = False
        if perception_revoker is not None:
            try:
                purged = int(perception_revoker(reason_detail) or 0)
                with self._lock:
                    self._counters["perception_purged_frames_on_stop"] += purged
                perc_revoked = True
            except Exception as exc:
                logger.debug(f"[SafetyController] Perception revoke warning: {exc}")

        if visualization_hider is not None:
            try:
                visualization_hider(reason_detail)
            except Exception as exc:
                logger.debug(f"[SafetyController] Visualization hide warning: {exc}")

        if held_input_releaser is not None:
            try:
                held_input_releaser()
            except Exception as exc:
                logger.debug(f"[SafetyController] Held input release warning: {exc}")

        return perc_revoked

    def _record_latency(self, kind: str, t0: float, t1_latch: float, t_end: float) -> None:
        latch_ms = max(0.0, (t1_latch - t0) * 1000.0)
        total_ms = max(0.0, (t_end - t0) * 1000.0)
        with self._lock:
            self._latency_records.append({
                "kind": kind,
                "safety_generation": self._safety_generation,
                "t0_monotonic": round(t0, 6),
                "t1_latch_ms": round(latch_ms, 3),
                "t3_prop_ms": round(total_ms, 3),
            })
            if len(self._latency_records) > 200:
                self._latency_records = self._latency_records[-200:]
        try:
            tc = self._telemetry or get_telemetry_collector()
            if hasattr(tc, "record_duration_ms"):
                tc.record_duration_ms(f"safety.{kind}_latch_ms", latch_ms)
                tc.record_duration_ms(f"safety.{kind}_prop_ms", total_ms)
        except Exception:
            pass

    def _emit_coalesced_takeover(self, evt: UserTakeoverEvent) -> None:
        now = time.monotonic()
        with self._lock:
            if (now - self._last_coalesced_takeover_ts) < 0.25:
                return
            self._last_coalesced_takeover_ts = now
        self._emit_event(SystemEventType.USER_TAKEOVER_DETECTED, evt.to_public_dict(), force=True)

    def _emit_event(self, event_type: SystemEventType, payload: Dict[str, Any], *, force: bool = False) -> None:
        bus = self._event_bus or get_event_bus()
        safe = dict(payload)
        safe.setdefault("runtime_id", self._runtime_id)
        safe.setdefault("runtime_generation", self._runtime_generation)
        safe["emitted_monotonic"] = round(time.monotonic(), 6)
        try:
            bus.publish(event_type.value, safe)
        except Exception:
            pass


# ── Process Singleton Helpers ────────────────────────────────────────────────

_controller_lock = threading.Lock()
_controller: Optional[SafetyController] = None


def get_safety_controller() -> SafetyController:
    global _controller
    with _controller_lock:
        if _controller is None:
            _controller = SafetyController(isolated=False)
        return _controller


def set_safety_controller(controller: Optional[SafetyController]) -> None:
    global _controller
    with _controller_lock:
        _controller = controller


def reset_safety_controller() -> None:
    global _controller
    old: Optional[SafetyController] = None
    with _controller_lock:
        old = _controller
        _controller = None
    if old is not None:
        try:
            old.shutdown()
        except Exception:
            pass
