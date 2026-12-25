"""Unit tests for Phase P0-C safety contracts, DoubleEscapeKillSwitch, SafetyController latch,
explicit human-only reset, zero-resurrection, and non-keylogging guarantees."""

from __future__ import annotations

import json
import sys
import time
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from contracts.safety import (
    SAM_SYNTHETIC_INPUT_TAG,
    CancellationReason,
    HookHealthStatus,
    InputActivity,
    InputActivityKind,
    InputHookHealth,
    InputOrigin,
    SafetyState,
)
from events.bus import EventBus
from events.telemetry import TelemetryCollector
from security.input_arbiter import interpret_keyboard_event, interpret_mouse_event
from security.safety_controller import DoubleEscapeKillSwitch, SafetyController


def test_contracts_safety_module_purity():
    import ast
    src = Path("contracts/safety.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    forbidden_prefixes = (
        "execution",
        "security",
        "services",
        "core",
        "agents",
        "orchestration",
        "providers",
        "capabilities",
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden_prefixes)
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(forbidden_prefixes)


def test_safety_contracts_are_immutable():
    evt = InputActivity(
        kind=InputActivityKind.KEY_DOWN,
        origin=InputOrigin.USER_PHYSICAL,
        monotonic_ts=10.0,
        is_escape=True,
    )
    with pytest.raises((FrozenInstanceError, AttributeError)):
        evt.is_escape = False  # type: ignore[misc]


def test_double_escape_killswitch_timing_and_repeat_and_synthetic():
    ks = DoubleEscapeKillSwitch(window_s=1.0)

    # First physical Escape arms without latching
    assert ks.on_escape_key_down(100.0, origin=InputOrigin.USER_PHYSICAL, is_repeat=False) is False
    assert ks.latched is False

    # Held-key auto-repeat must NOT latch emergency stop
    assert ks.on_escape_key_down(100.1, origin=InputOrigin.USER_PHYSICAL, is_repeat=True) is False
    assert ks.latched is False

    # SAM synthetic Escape must NOT latch emergency stop
    assert ks.on_escape_key_down(100.2, origin=InputOrigin.SAM_SYNTHETIC, is_repeat=False) is False
    assert ks.latched is False

    # Second Escape outside 1.0s window re-arms cleanly
    assert ks.on_escape_key_down(101.05, origin=InputOrigin.USER_PHYSICAL, is_repeat=False) is False
    assert ks.latched is False

    # Boundary: second distinct non-repeat physical Escape within <= 1.0s latches
    assert ks.on_escape_key_down(101.85, origin=InputOrigin.USER_PHYSICAL, is_repeat=False) is True
    assert ks.latched is True

    # Already latched: idempotent False return for subsequent triggers
    assert ks.on_escape_key_down(101.95, origin=InputOrigin.USER_PHYSICAL, is_repeat=False) is False

    # Reset clears KillSwitch (human-only policy enforced by SafetyController.reset)
    ks.reset()
    assert ks.latched is False


def test_safety_controller_latch_generation_reset_and_no_resurrection():
    bus = EventBus()
    tel = TelemetryCollector()
    sc = SafetyController(runtime_id="test_rt", runtime_generation=1, isolated=True, event_bus=bus, telemetry=tel)

    cancelled_calls = []
    approvals_invalidated = []
    perception_revoked = []
    viz_hidden = []
    held_released = []

    sc.register_cancellation_callback(lambda reason, detail, tids: cancelled_calls.append((reason, detail, tids)))
    sc.register_approval_invalidator(lambda reason, tids: approvals_invalidated.append((reason, tids)))
    sc.register_perception_revoker(lambda r: (perception_revoked.append(r) or 3))
    sc.register_visualization_hider(lambda r: viz_hidden.append(r))
    sc.register_held_input_releaser(lambda: (held_released.append(True) or 1))

    # Double Esc through SafetyController.on_input_activity
    sc.on_input_activity(
        InputActivity(
            kind=InputActivityKind.KEY_DOWN,
            origin=InputOrigin.USER_PHYSICAL,
            monotonic_ts=200.0,
            is_escape=True,
            is_repeat=False,
        )
    )
    assert sc.state == SafetyState.NORMAL
    sc.on_input_activity(
        InputActivity(
            kind=InputActivityKind.KEY_DOWN,
            origin=InputOrigin.USER_PHYSICAL,
            monotonic_ts=200.4,
            is_escape=True,
            is_repeat=False,
        )
    )

    assert sc.is_emergency_stopped is True
    assert sc.safety_generation == 2
    assert len(cancelled_calls) == 1
    assert cancelled_calls[0][0] == CancellationReason.EMERGENCY_STOP
    assert len(approvals_invalidated) == 1
    assert len(perception_revoked) == 1
    assert len(viz_hidden) == 1
    assert len(held_released) == 1

    # Dispatch blocked across ALL tasks (GUI and non-GUI)
    auth_fg = sc.authorize_dispatch(task_id="t1", is_foreground_gui=True)
    auth_bg = sc.authorize_dispatch(task_id="t2", is_foreground_gui=False)
    assert auth_fg.allowed is False and auth_fg.error_code == "EMERGENCY_STOP_BLOCKED"
    assert auth_bg.allowed is False and auth_bg.error_code == "EMERGENCY_STOP_BLOCKED"

    # Model / webpage / agent / planner reset attempts MUST be rejected
    for bad_src in ("llm", "model", "agent", "planner", "executor", "webpage", "web_content", "dom", ""):
        ok, _ = sc.reset(authorized_by="system_llm", source=bad_src)
        assert ok is False
        assert sc.is_emergency_stopped is True

    # Trusted UI human reset succeeds, advances generation again, does NOT re-enable old tasks
    ok, msg = sc.reset(authorized_by="desktop_user", source="trusted_ui", reason="Owner verified safe")
    assert ok is True
    assert sc.state == SafetyState.NORMAL
    assert sc.safety_generation == 3
    assert sc.authorize_dispatch(task_id="new_task", expected_safety_generation=2).allowed is False
    assert sc.authorize_dispatch(task_id="new_task", expected_safety_generation=3).allowed is True


def test_user_takeover_jitter_filter_vs_real_interaction_and_background_preservation():
    sc = SafetyController(
        isolated=True,
        pointer_jitter_threshold_px=18.0,
        pointer_move_window_sec=0.25,
        pointer_move_min_samples=3,
    )
    ok_lease, lease, _ = sc.acquire_execution_lease(task_id="gui_task_1", surface_kind="foreground_gui", is_foreground_gui=True)
    assert ok_lease and lease is not None

    # Tiny jitter below threshold must NOT cause takeover
    sc.on_input_activity(InputActivity(kind=InputActivityKind.MOUSE_MOVE, origin=InputOrigin.USER_PHYSICAL, monotonic_ts=10.0, delta_px=2.0, x=100, y=100))
    sc.on_input_activity(InputActivity(kind=InputActivityKind.MOUSE_MOVE, origin=InputOrigin.USER_PHYSICAL, monotonic_ts=10.05, delta_px=3.0, x=102, y=101))
    sc.on_input_activity(InputActivity(kind=InputActivityKind.MOUSE_MOVE, origin=InputOrigin.USER_PHYSICAL, monotonic_ts=10.10, delta_px=2.0, x=104, y=102))
    assert sc.state == SafetyState.NORMAL

    # SAM synthetic input must NOT trigger takeover
    sc.on_input_activity(InputActivity(kind=InputActivityKind.MOUSE_DOWN, origin=InputOrigin.SAM_SYNTHETIC, monotonic_ts=10.2, x=104, y=102, dw_extra_info=SAM_SYNTHETIC_INPUT_TAG))
    assert sc.state == SafetyState.NORMAL

    # Real user mouse click DOES trigger physical user takeover on foreground GUI
    sc.on_input_activity(InputActivity(kind=InputActivityKind.MOUSE_DOWN, origin=InputOrigin.USER_PHYSICAL, monotonic_ts=10.3, x=200, y=200))
    assert sc.state == SafetyState.TAKEOVER_PAUSED
    assert sc.authorize_dispatch(task_id="gui_task_1", is_foreground_gui=True).allowed is False
    # Background non-GUI work is NOT blocked by mouse takeover!
    assert sc.authorize_dispatch(task_id="bg_calc_1", is_foreground_gui=False).allowed is True


def test_foreign_synthetic_input_triggers_conservative_takeover():
    sc = SafetyController(isolated=True)
    ok, lease, _ = sc.acquire_execution_lease(task_id="gui_task_fg", surface_kind="foreground_gui", is_foreground_gui=True)
    assert ok and lease is not None

    # Simulate injected keyboard event with dwExtraInfo != SAM_SYNTHETIC_INPUT_TAG
    act, _ = interpret_keyboard_event(
        wparam=0x0100,
        vk_code=0x41,  # 'A' (must NEVER appear in serialized InputActivity or events!)
        flags=0x10,  # LLKHF_INJECTED
        dw_extra_info=0xDEADBEEF,
        monotonic_ts=50.0,
        was_escape_held=False,
    )
    assert act is not None
    assert act.origin == InputOrigin.FOREIGN_INJECTED
    sc.on_input_activity(act)
    assert sc.state == SafetyState.TAKEOVER_PAUSED

    # Non-keylogging invariant: serialized payloads never leak typed key identity / vkCode 0x41
    pub_json = json.dumps(sc.get_status(), default=str)
    assert "0x41" not in pub_json
    assert "key_char" not in pub_json
    assert "vkCode" not in pub_json
    assert "password" not in pub_json


def test_non_keylogging_keyboard_event_interpretation():
    # Regular non-Escape key produces KEY_DOWN with NO vk code, NO scan code, NO character
    act, held_after = interpret_keyboard_event(
        wparam=0x0100,
        vk_code=0x53,  # 'S'
        flags=0,
        dw_extra_info=0,
        monotonic_ts=12.5,
        was_escape_held=False,
    )
    assert held_after is False
    assert act is not None
    assert act.kind == InputActivityKind.KEY_DOWN
    assert act.is_escape is False
    dumped = act.to_public_dict()
    assert set(dumped.keys()) == {
        "kind",
        "origin",
        "monotonic_ts",
        "is_escape",
        "is_repeat",
    }

    # Repeated key-down without intervening key-up marks is_repeat=True when Escape
    esc1, esc_held1 = interpret_keyboard_event(
        wparam=0x0100, vk_code=0x1B, flags=0, dw_extra_info=0, monotonic_ts=12.6, was_escape_held=False
    )
    esc2, esc_held2 = interpret_keyboard_event(
        wparam=0x0100, vk_code=0x1B, flags=0, dw_extra_info=0, monotonic_ts=12.7, was_escape_held=esc_held1
    )
    assert esc1 is not None and esc1.is_escape is True and esc1.is_repeat is False
    assert esc2 is not None and esc2.is_escape is True and esc2.is_repeat is True and esc_held2 is True
