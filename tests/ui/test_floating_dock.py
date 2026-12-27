"""Phase V3-A Tests: Floating Dock Contracts, Geometry, PySide6 UI, Capture Exclusion & Live Filter Verification."""

from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock

import pytest

from contracts.dock import (
    ClientMessageDeduplicator,
    DockPreferences,
    DockState,
    MonitorWorkArea,
    clamp_dock_to_work_area,
    compute_default_top_center,
    map_runtime_events_to_dock_state,
    normalize_after_monitor_change,
    sanitize_dock_status_text,
)


def test_all_16_dock_states_mapped():
    assert map_runtime_events_to_dock_state(connected=False)[0] == DockState.DISCONNECTED
    assert map_runtime_events_to_dock_state(connected=True, emergency_stopped=True)[0] == DockState.EMERGENCY_STOPPED
    assert map_runtime_events_to_dock_state(connected=True, reacquiring=True)[0] == DockState.REACQUIRING
    assert map_runtime_events_to_dock_state(connected=True, waiting_for_user=True)[0] == DockState.WAITING_FOR_USER
    assert map_runtime_events_to_dock_state(connected=True, observation_paused=True)[0] == DockState.OBSERVATION_PAUSED
    assert map_runtime_events_to_dock_state(connected=True, voice_state="SPEAKING")[0] == DockState.SPEAKING
    assert map_runtime_events_to_dock_state(connected=True, voice_state="TRANSCRIBING")[0] == DockState.TRANSCRIBING
    assert map_runtime_events_to_dock_state(connected=True, voice_state="LISTENING", mic_capturing=True)[0] == DockState.LISTENING
    assert map_runtime_events_to_dock_state(connected=True, voice_state="LISTENING", mic_capturing=False)[0] == DockState.IDLE
    assert map_runtime_events_to_dock_state(connected=True, active_task_status="THINKING")[0] == DockState.THINKING
    assert map_runtime_events_to_dock_state(connected=True, active_task_status="PLANNING")[0] == DockState.PLANNING
    assert map_runtime_events_to_dock_state(connected=True, active_task_status="EXECUTING")[0] == DockState.EXECUTING
    assert map_runtime_events_to_dock_state(connected=True, active_task_status="VERIFYING")[0] == DockState.VERIFYING
    assert map_runtime_events_to_dock_state(connected=True, last_terminal_status="COMPLETED")[0] == DockState.COMPLETED
    assert map_runtime_events_to_dock_state(connected=True, last_terminal_status="FAILED")[0] == DockState.FAILED
    assert map_runtime_events_to_dock_state(connected=True, last_terminal_status="CANCELLED")[0] == DockState.CANCELLED
    assert map_runtime_events_to_dock_state(connected=True)[0] == DockState.IDLE


def test_dock_sanitization_and_deduplicator():
    assert sanitize_dock_status_text("Enter password for banking") == "Protected interaction"
    assert sanitize_dock_status_text("OTP code 123456") == "Protected interaction"
    assert sanitize_dock_status_text("Bearer secret123") == "Protected interaction"
    assert len(sanitize_dock_status_text("a" * 200, max_len=40)) <= 40

    dedup = ClientMessageDeduplicator(max_entries=16)
    assert dedup.lookup("m1") is None
    dedup.record("m1", "req_1")
    assert dedup.lookup("m1") == "req_1"


def test_multimonitor_negative_coords_dpi_and_disconnect_recovery():
    primary = MonitorWorkArea(name="DISPLAY1", left=0, top=0, right=1920, bottom=1040, dpi_scale=1.25, is_primary=True)
    left_neg = MonitorWorkArea(name="DISPLAY2", left=-1920, top=0, right=0, bottom=1040, dpi_scale=1.0, is_primary=False)
    mons = [primary, left_neg]

    dx, dy, dname = compute_default_top_center(360, 56, mons)
    assert dname == "DISPLAY1"
    assert dx == (1920 - 360) // 2
    assert dy == int(round(18 * 1.25))

    # Negative monitor coordinates preserved & clamped inside DISPLAY2
    nx, ny, nname = clamp_dock_to_work_area(-2200, -50, 360, 56, mons)
    assert nname == "DISPLAY2"
    assert nx == -1920 and ny == 0

    # Disconnected monitor recovers safely to primary top center
    prefs = DockPreferences(x=-1500, y=100, monitor_name="DISPLAY2")
    rx, ry, rname = normalize_after_monitor_change(prefs, 360, 56, [primary])
    assert rname == "DISPLAY1"
    assert rx == dx and ry == dy


def test_floating_dock_widget_ui_draft_waveform_and_capture_exclusion():
    from PySide6 import QtCore, QtWidgets
    from ui.floating_dock import FloatingDockWindow

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    client = MagicMock()
    client.send_ws.return_value = True
    win = FloatingDockWindow(client=client)
    try:
        win.show()
        app.processEvents()

        # On real Windows desktop, WDA_EXCLUDEFROMCAPTURE must be applied!
        if sys.platform == "win32":
            assert win.is_capture_excluded() is True

        # Empty submission rejected
        win.set_text_panel_open(True)
        assert win.submit_text_command() is False
        client.send_ws.assert_not_called()

        # Draft preserved if closed accidentally
        win.text_edit.setPlainText("Search buses tomorrow")
        win.set_text_panel_open(False)
        win.set_text_panel_open(True)
        assert win.text_edit.toPlainText() == "Search buses tomorrow"

        # Submit sends once & locks duplicate until ACK
        assert win.submit_text_command() is True
        assert win.submit_text_command() is False
        assert client.send_ws.call_count == 1
        sent_msg = client.send_ws.call_args[0][0]
        assert sent_msg["type"] == "SUBMIT_COMMAND"
        assert sent_msg["metadata"]["source"] == "FLOATING_DOCK"

        # ACK clears draft, unlocks, and collapses panel
        win._on_command_acked(sent_msg["client_message_id"], "req_123")
        assert win.text_edit.toPlainText() == ""
        assert win.input_panel.isVisible() is False

        # Waveform stays inactive when mic is DENIED/UNAVAILABLE
        win.update_from_dict({
            "state": "LISTENING", "label": "Listening",
            "mic_status": "DENIED", "mic_capturing": False, "mic_rms": 0.9, "connected": True,
        })
        assert win.waveform._active is False
        assert win.mic_btn.isEnabled() is False

        # Waveform active ONLY when backend actually captures
        win.update_from_dict({
            "state": "LISTENING", "label": "Listening",
            "mic_status": "ON", "mic_capturing": True, "mic_rms": 0.4, "connected": True,
        })
        assert win.waveform._active is True

        # Human handoff buttons visible strictly in WAITING_FOR_USER
        win.update_from_dict({
            "state": "WAITING_FOR_USER", "label": "Waiting for you",
            "detail": "Sign in required", "pending_interaction_id": "pi_1",
            "active_task_id": "t_1", "connected": True,
        })
        assert win.status_card.isVisible() is True
        assert win.resume_btn.isVisible() is True
        assert win.bring_btn.isVisible() is True

        win.update_from_dict({"state": "IDLE", "label": "Ready", "connected": True})
        assert win.resume_btn.isVisible() is False

        # Reset position returns top-center
        rx, ry, _ = win.reset_position()
        assert win.x() == rx and win.y() == ry
    finally:
        win.close()


def test_filter_committed_uses_live_dom_checked_property():
    from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer
    from capabilities.browser.verification import BrowserVerifier

    # Serialized HTML omits `checked` attribute (simulating Playwright `page.check()`!)
    obs = DOMAnalyzer().analyze_observation(
        "<html><body><label><input type='checkbox' id='flt-x'/> Free Cancellation</label><p>Garden Residency</p></body></html>",
        url="http://127.0.0.1/stay", title="Stay", obs_id="f1",
    )
    pc = {"kind": "filter_committed", "filter_label": "Free Cancellation", "excluded_substrings": ["Non-refundable"]}

    # Without live JS state -> honestly fails!
    ok_attr, _, _ = BrowserVerifier.verify_milestone_goal_aware("FILTER", obs, expected_postcondition=pc, force_enabled=True)
    assert ok_attr is False

    # With live JS property state -> verifies cleanly!
    live = [{"id": "flt-x", "name": "", "label": "Free Cancellation", "checked": True, "selected": False, "role": "checkbox"}]
    ok_live, msg_live, det_live = BrowserVerifier.verify_milestone_goal_aware(
        "FILTER", obs, expected_postcondition=pc, live_control_states=live, force_enabled=True,
    )
    assert ok_live is True and det_live["checked_source"] == "live_dom_property"
    assert "live_dom_property" in msg_live
