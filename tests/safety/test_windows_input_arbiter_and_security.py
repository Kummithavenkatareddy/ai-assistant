"""Win32 WH_KEYBOARD_LL / WH_MOUSE_LL hook lifecycle, tagged SendInput loop suppression,
virtual cursor hide-on-stop, and trusted REST endpoint security tests."""

from __future__ import annotations

import os
import sys
import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from contracts.safety import (
    SAM_SYNTHETIC_INPUT_TAG,
    HookHealthStatus,
    InputHookHealth,
    SafetyState,
)
from execution.native_input import TaggedNativeInputDispatcher
from security.input_arbiter import WindowsInputArbiter
from security.safety_controller import (
    SafetyController,
    get_safety_controller,
    reset_safety_controller,
    set_safety_controller,
)
from server.app import create_app


def test_real_win32_ll_hook_registration_clean_teardown_and_duplicate_guard():
    """Tests real OS WH_KEYBOARD_LL + WH_MOUSE_LL installation & teardown on Windows.
    Does NOT simulate OS physical keystrokes unless injected cleanly.
    """
    if sys.platform != "win32":
        pytest.skip("Win32-specific LL hook test")

    sc = SafetyController(isolated=True)
    arb1 = WindowsInputArbiter(
        on_activity=sc.on_input_activity,
        on_health_change=sc.update_hook_health,
        install_os_hooks=True,
    )
    arb2 = WindowsInputArbiter(
        on_activity=sc.on_input_activity,
        on_health_change=sc.update_hook_health,
        install_os_hooks=True,
    )
    try:
        h1 = arb1.start(timeout_sec=3.0)
        assert h1.status == HookHealthStatus.HEALTHY
        assert h1.keyboard_hook_installed is True
        assert h1.mouse_hook_installed is True
        assert h1.thread_alive is True

        # Second global hook registration must fail-closed cleanly without installing duplicate hooks
        h2 = arb2.start(timeout_sec=1.0)
        assert h2.status == HookHealthStatus.DISABLED
        assert h2.last_error == "duplicate_global_hook_prevented"
    finally:
        arb2.stop()
        arb1.stop()
        assert arb1.get_health().status in (HookHealthStatus.STOPPED, HookHealthStatus.DISABLED)


def test_hook_failure_triggers_failsafe_stop_for_native_gui_when_active():
    sc = SafetyController(
        isolated=True,
        config={
            "enable_input_arbitration": True,
            "enable_emergency_stop_hook": True,
            "double_escape_seconds": 1.0,
            "user_takeover_enabled": True,
            "require_healthy_input_arbiter_for_native_gui": True,
        },
    )
    # Without active lease, unhealthy hook blocks native GUI at dispatch gate without spurious latch
    sc.update_hook_health(InputHookHealth(status=HookHealthStatus.FAILED, last_error="GetMessageW=-1"))
    auth = sc.authorize_dispatch(task_id="nat1", is_foreground_gui=True, is_native_gui=True)
    assert auth.allowed is False
    assert auth.error_code == "INPUT_ARBITER_UNHEALTHY"

    # When an active foreground native execution lease exists and hooks fail mid-execution -> emergency stop latches!
    sc2 = SafetyController(
        isolated=True,
        config={
            "enable_input_arbitration": True,
            "enable_emergency_stop_hook": True,
            "double_escape_seconds": 1.0,
            "user_takeover_enabled": True,
            "require_healthy_input_arbiter_for_native_gui": True,
        },
    )
    sc2.update_hook_health(InputHookHealth(status=HookHealthStatus.HEALTHY, keyboard_hook_installed=True, mouse_hook_installed=True, thread_alive=True))
    ok, lease, _ = sc2.acquire_execution_lease(task_id="native_active", surface_kind="native_gui", is_foreground_gui=True)
    assert ok and lease is not None
    sc2.update_hook_health(InputHookHealth(status=HookHealthStatus.FAILED, last_error="hook_thread_died"))
    assert sc2.is_emergency_stopped is True


def test_tagged_native_sendinput_held_input_tracking_and_safe_release():
    sc = SafetyController(isolated=True)
    set_safety_controller(sc)
    try:
        disp = TaggedNativeInputDispatcher()
        with patch.object(disp, "_send_win32_input", return_value=True) as mock_send:
            assert disp.send_key_vk(0x11, key_up=False) is True  # VK_CONTROL
            assert disp.mouse_button("left", down=True) is True
            held_vks, held_btns = disp.get_held_inputs()
            assert 0x11 in held_vks
            assert "left" in held_btns

            # Verify tagged dwExtraInfo == SAM_SYNTHETIC_INPUT_TAG on sent structures
            sent_struct = mock_send.call_args_list[0].args[0]
            assert int(sent_struct.ii.ki.dwExtraInfo) == SAM_SYNTHETIC_INPUT_TAG

            # Emergency stop blocks any NEW key down and safe releaser releases ONLY SAM-held keys
            sc.trigger_emergency_stop(source="trusted_ui", reason="test")
            from execution.native_input import SafetyDispatchBlockedError
            with pytest.raises(SafetyDispatchBlockedError):
                disp.send_key_vk(0x41, key_up=False)

            released = disp.release_sam_held_inputs()
            assert released == 2
            assert disp.get_held_inputs() == ((), ())
    finally:
        reset_safety_controller()


def test_trusted_safety_rest_endpoints_auth_origin_and_source_enforcement():
    from server.auth import get_session_token, set_session_token

    prev_tok = get_session_token()
    set_session_token("test_p0c_secret_token")
    sc = SafetyController(isolated=True)
    set_safety_controller(sc)
    try:
        app = create_app()
        with TestClient(app) as client:
            # 1. Missing bearer token rejected (401/403)
            r_unauth = client.get("/api/safety/status")
            assert r_unauth.status_code in (401, 403)

            hdrs = {"Authorization": "Bearer test_p0c_secret_token"}
            r_st = client.get("/api/safety/status", headers=hdrs)
            assert r_st.status_code == 200
            assert r_st.json()["status"]["state"] == SafetyState.NORMAL.value

            # 2. Cross-origin / untrusted source rejected even WITH token
            r_bad_origin = client.post(
                "/api/safety/emergency-stop",
                headers={**hdrs, "Origin": "https://evil.example.com"},
                json={"source": "trusted_ui", "reason": "csrf_probe"},
            )
            assert r_bad_origin.status_code == 403

            r_bad_src = client.post(
                "/api/safety/emergency-stop",
                headers=hdrs,
                json={"source": "webpage", "reason": "untrusted"},
            )
            assert r_bad_src.status_code == 403

            # 3. Trusted UI trigger succeeds
            r_stop = client.post(
                "/api/safety/emergency-stop",
                headers={**hdrs, "Origin": "http://127.0.0.1:1420"},
                json={"source": "trusted_ui", "reason": "Operator clicked STOP"},
            )
            assert r_stop.status_code == 200
            assert r_stop.json()["state"] == SafetyState.EMERGENCY_STOP_LATCHED.value

            # 4. Model / LLM / agent reset via REST rejected (403)
            for bad_src in ("llm", "model", "agent", "webpage"):
                r_bad_reset = client.post(
                    "/api/safety/reset",
                    headers=hdrs,
                    json={"source": bad_src, "authorized_by": "llm"},
                )
                assert r_bad_reset.status_code == 403

            # 5. Trusted human reset succeeds
            r_reset = client.post(
                "/api/safety/reset",
                headers={**hdrs, "Origin": "tauri://localhost"},
                json={"source": "trusted_ui", "authorized_by": "desktop_user", "reason": "Confirmed safe"},
            )
            assert r_reset.status_code == 200
            assert r_reset.json()["state"] == SafetyState.NORMAL.value
    finally:
        set_session_token(prev_tok)
        reset_safety_controller()


def test_input_arbiter_priority_lane_prevents_mouse_move_eviction_of_escape_and_takeover():
    """Saturating the arbiter with mouse moves must NEVER drop Escape or click/key takeover events."""
    import threading
    from contracts.safety import InputActivity, InputActivityKind, InputOrigin

    delivered = []
    slow_gate = threading.Event()

    def _slow_consumer(act: InputActivity):
        if act.kind == InputActivityKind.MOUSE_MOVE and not slow_gate.is_set():
            slow_gate.wait(timeout=0.05)
        delivered.append(act)

    arb = WindowsInputArbiter(
        on_activity=_slow_consumer,
        install_os_hooks=False,
        max_queue_size=32,
    )
    arb.start(timeout_sec=1.0)
    try:
        # Inject critical Escape & takeover events interleaved with massive mouse-move storm
        for i in range(120):
            arb.submit_simulated_event(
                InputActivity(
                    kind=InputActivityKind.MOUSE_MOVE,
                    origin=InputOrigin.USER_PHYSICAL,
                    monotonic_ts=1.0 + i * 0.001,
                    x=i,
                    y=i,
                    delta_px=1.0,
                )
            )
            if i == 10:
                arb.submit_simulated_event(
                    InputActivity(
                        kind=InputActivityKind.MOUSE_DOWN,
                        origin=InputOrigin.USER_PHYSICAL,
                        monotonic_ts=1.01,
                        x=50,
                        y=50,
                    )
                )
            if i in (20, 30):
                arb.submit_simulated_event(
                    InputActivity(
                        kind=InputActivityKind.KEY_DOWN,
                        origin=InputOrigin.USER_PHYSICAL,
                        monotonic_ts=1.02 + i * 0.001,
                        is_escape=True,
                    )
                )
        slow_gate.set()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if sum(1 for d in delivered if d.is_escape) >= 2 and any(
                d.kind == InputActivityKind.MOUSE_DOWN for d in delivered
            ):
                break
            time.sleep(0.01)

        stats = arb.get_stats()
        assert stats["escape_events_dropped"] == 0
        assert stats["critical_events_dropped"] == 0
        assert sum(1 for d in delivered if d.is_escape) == 2
        assert any(d.kind == InputActivityKind.MOUSE_DOWN for d in delivered)
    finally:
        slow_gate.set()
        arb.stop()
        # Post-stop submission must safely no-op (shutdown race safety)
        arb.submit_simulated_event(
            InputActivity(kind=InputActivityKind.KEY_DOWN, origin=InputOrigin.USER_PHYSICAL, monotonic_ts=9.0, is_escape=True)
        )


def test_safety_reset_rejects_impersonation_and_requires_trusted_provenance():
    """Verify reset authority comes from authenticated server/UI provenance, never raw source strings or tools."""
    from bootstrap.capabilities import create_default_tool_registry
    from server.auth import get_session_token, set_session_token

    # 1. Zero model-callable tools may expose safety reset or emergency-stop override
    reg = create_default_tool_registry()
    tool_names = {t.name.lower() for t in reg.list_tools()}
    assert not any("safety" in tn and "reset" in tn for tn in tool_names)

    sc = SafetyController(isolated=True)
    set_safety_controller(sc)
    prev_tok = get_session_token()
    try:
        sc.trigger_emergency_stop(source="trusted_ui", reason="auth_probe")
        gen_before = sc.safety_generation

        # 2. Direct tampered or missing trusted_context fails when required
        ok_no_ctx, _ = sc.reset(authorized_by="desktop_user", source="trusted_ui", require_trusted_context=True)
        assert ok_no_ctx is False
        ok_bad_ctx, _ = sc.reset(
            authorized_by="desktop_user",
            source="trusted_ui",
            trusted_context={"authorized_by": "desktop_user", "signature": "forged", "runtime_id": sc._runtime_id, "safety_generation": gen_before, "expires_monotonic": time.monotonic() + 30.0, "channel": "ui", "nonce": "abc"},
            require_trusted_context=True,
        )
        assert ok_bad_ctx is False

        # 3. Human impersonation strings rejected over HTTP even WITH valid session token & Origin
        set_session_token("tok_impersonate")
        app = create_app()
        with TestClient(app) as client:
            for fake_human in ("llm_operator", "assistant_owner", "agent_human", "webpage_admin"):
                r_imp = client.post(
                    "/api/safety/reset",
                    headers={"Authorization": "Bearer tok_impersonate", "Origin": "tauri://localhost"},
                    json={"source": "trusted_ui", "authorized_by": fake_human},
                )
                assert r_imp.status_code == 403

            # 4. Bare loopback request with NO session token and NO trusted UI Origin rejected
            set_session_token(None)
            r_no_origin = client.post(
                "/api/safety/reset",
                json={"source": "trusted_ui", "authorized_by": "desktop_user"},
            )
            assert r_no_origin.status_code == 403
            assert sc.is_emergency_stopped is True
    finally:
        set_session_token(prev_tok)
        reset_safety_controller()
