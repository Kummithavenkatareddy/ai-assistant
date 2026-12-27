"""Phase V3-C Tests: Unified Launcher, Process Ownership, System Tray, Coordinate Spaces & Live Annotation Bridge."""

from __future__ import annotations

import json
import os
import sys
import time

from contracts.dock import (
    CoordinateSpace,
    DockPreferences,
    DockState,
    DockStatusSnapshot,
    annotations_from_visualization_event,
    map_viewport_box_to_screen,
    physical_box_to_qt_logical,
)
from contracts.visualization import (
    ExecutionVisualizationEvent,
    VisualizationActionState,
    VisualizationPreferences,
    VisualizationTargetBounds,
)
from events.bus import EventBus
from execution.visualization.controller import ExecutionVisualizationController
from execution.visualization.event_bus_backend import EventBusVisualizationBackend
from ui.launcher import LauncherProcessLedger, SingleInstanceLock


def test_single_instance_lock_blocks_duplicate_and_recovers_stale(tmp_path):
    lp = tmp_path / "sam.lock"
    l1 = SingleInstanceLock(lp)
    assert l1.acquire() is True
    try:
        # Simulate another live process holding the lock (use PID 4 or current parent PID if alive)
        lp2 = tmp_path / "other_live.lock"
        lp2.write_text(json.dumps({"pid": os.getppid(), "started_at": time.time()}), encoding="utf-8")
        l_dup = SingleInstanceLock(lp2)
        assert l_dup.acquire() is False

        # Stale lock from dead PID self-heals cleanly
        lp_stale = tmp_path / "stale.lock"
        lp_stale.write_text(json.dumps({"pid": 999999, "started_at": time.time() - 60}), encoding="utf-8")
        l_stale = SingleInstanceLock(lp_stale)
        assert l_stale.acquire() is True
        l_stale.release()
        assert not lp_stale.exists()
    finally:
        l1.release()
        assert not lp.exists()


def test_process_ledger_preserves_external_processes_on_shutdown(tmp_path):
    ledger = LauncherProcessLedger(tmp_path / "ledger.json")
    ledger.record("ovms", pid=12345, endpoint="http://127.0.0.1:8101/v1", owned=False, reused=True, role="vision")
    ledger.record("backend", pid=54321, endpoint="http://127.0.0.1:8765", owned=False, reused=True)
    assert ledger.get_owned_names() == []
    res = ledger.shutdown_owned(model_runtime_dir=tmp_path)
    assert res["ovms"] == "preserved_external"
    assert res["backend"] == "preserved_external"


def test_startup_preferences_opt_in_and_safe_defaults():
    p = DockPreferences()
    assert p.launch_at_login is False
    assert p.show_dock_on_startup is True
    assert p.restore_dock_position is True
    assert p.open_dashboard_on_demand is True
    assert p.auto_start_mic is False
    assert p.auto_start_observation is False

    rt = DockPreferences.from_dict({"launch_at_login": True, "auto_start_mic": False, "auto_start_observation": False})
    assert rt.launch_at_login is True
    assert rt.auto_start_mic is False
    assert rt.auto_start_observation is False


def test_coordinate_spaces_no_scroll_subtraction_on_viewport_and_no_double_scale():
    # 1. VIEWPORT_CSS MUST NOT subtract scroll_y=240!
    vp_unscrolled = map_viewport_box_to_screen(
        (100, 200, 180, 40),
        window_rect=(0, 0, 1280, 800),
        chrome_top_offset_px=80,
        dpi_scale=1.25,
        zoom_factor=1.0,
        scroll_y=0.0,
        source_space=CoordinateSpace.VIEWPORT_CSS,
    )
    vp_scrolled = map_viewport_box_to_screen(
        (100, 200, 180, 40),
        window_rect=(0, 0, 1280, 800),
        chrome_top_offset_px=80,
        dpi_scale=1.25,
        zoom_factor=1.0,
        scroll_y=240.0,
        source_space=CoordinateSpace.VIEWPORT_CSS,
    )
    assert vp_unscrolled == vp_scrolled == (125, 330, 225, 50)

    # 2. DOCUMENT_CSS subtracts scroll_y=120 ONCE before scaling
    doc_box = map_viewport_box_to_screen(
        (100, 200, 180, 40),
        window_rect=(-1920, 40, 0, 1080),
        chrome_top_offset_px=80,
        dpi_scale=1.25,
        zoom_factor=1.0,
        scroll_y=120.0,
        source_space=CoordinateSpace.DOCUMENT_CSS,
    )
    assert doc_box == (-1920 + 125, 40 + 80 + 100, 225, 50)

    # 3. SCREEN_PHYSICAL never double-multiplies DPR or zoom
    sp = map_viewport_box_to_screen(
        (300, 400, 120, 50),
        window_rect=(0, 0, 1920, 1080),
        dpi_scale=2.0,
        zoom_factor=1.5,
        source_space=CoordinateSpace.SCREEN_PHYSICAL,
    )
    assert sp == (300, 400, 120, 50)

    # 4. QT_LOGICAL multiplies by dpi_scale ONCE (ignores zoom)
    qt = map_viewport_box_to_screen(
        (100, 200, 100, 40),
        window_rect=(0, 0, 1920, 1080),
        dpi_scale=1.5,
        zoom_factor=2.0,
        source_space=CoordinateSpace.QT_LOGICAL,
    )
    assert qt == (150, 300, 150, 60)
    assert physical_box_to_qt_logical(qt, dpi_scale=1.5) == (100, 200, 100, 40)

    # 5. host_client_origin_xy (Win32 ClientToScreen) overrides assumed chrome offset
    measured = map_viewport_box_to_screen(
        (10, 20, 100, 30),
        window_rect=(0, 0, 1280, 800),
        chrome_top_offset_px=999,
        dpi_scale=1.0,
        zoom_factor=1.0,
        source_space=CoordinateSpace.VIEWPORT_CSS,
        host_client_origin_xy=(50, 140),
    )
    assert measured == (60, 160, 100, 30)


def test_event_bus_visualization_backend_and_planned_coord_rejection():
    bus = EventBus()
    received = []
    bus.subscribe("VISUALIZATION_UPDATE", lambda ev, data: received.append(("UPDATE", data)), owner_id="test_v3c", non_blocking=False)
    bus.subscribe("VISUALIZATION_CLEAR", lambda ev, data: received.append(("CLEAR", data)), owner_id="test_v3c", non_blocking=False)

    ctrl = ExecutionVisualizationController(max_queue_size=8)
    be = EventBusVisualizationBackend(event_bus=bus)
    ctrl.register_backend("event_bus_annotations", be)

    try:
        bounds = VisualizationTargetBounds(x=100, y=150, width=180, height=40, click_x=190, click_y=170)
        # 1. Planned coordinates MUST be stripped & produce zero annotations!
        ctrl.emit(
            task_id="t_vis", state=VisualizationActionState.CLICKING,
            target_label="Search", status="planned", bounds=bounds, sync_for_test=True,
        )
        assert len(received) == 1 and received[0][0] == "UPDATE"
        assert received[0][1]["bounds"] is None
        assert annotations_from_visualization_event(received[0][1]) == []

        # 2. Validated executing click produces CLICK_INDICATOR + TARGET_OUTLINE + CONTEXT_CARD
        ctrl.emit(
            task_id="t_vis", state=VisualizationActionState.CLICKING,
            target_label="Search", status="executing", bounds=bounds, is_coordinate_backed=True, sync_for_test=True,
        )
        assert len(received) == 2
        anns = annotations_from_visualization_event(received[1][1])
        kinds = {a.kind.value for a in anns}
        assert kinds == {"click_indicator", "target_outline", "context_card"}

        # 3. Clear clears immediately
        ctrl.clear(task_id="t_vis", reason="task_completed", sync_for_test=True)
        assert received[-1][0] == "CLEAR" and received[-1][1]["reason"] == "task_completed"
    finally:
        ctrl.shutdown()
        bus.unsubscribe_all()


def test_system_tray_menu_items_and_safety_diagnostics_unchecked():
    from PySide6 import QtWidgets
    from ui.floating_dock import FloatingDockWindow
    from ui.system_tray import SamSystemTray, _SafetyDiagnosticsDialog

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dock = FloatingDockWindow()
    tray = SamSystemTray(dock=dock)
    try:
        labels = [a.text() for a in tray._menu.actions() if not a.isSeparator()]
        expected_prefixes = [
            "Show / Hide Dock",
            "Open Dashboard",
            "Pending Requests",
            "Microphone Settings",
            "Runtime Status",
            "Run Safety Diagnostics",
            "Preferences",
            "Emergency Stop",
            "Quit SAM",
        ]
        for pref in expected_prefixes:
            assert any(lbl.startswith(pref) for lbl in labels), f"Missing tray menu item: {pref} in {labels}"

        tray.update_snapshot(DockStatusSnapshot(state=DockState.WAITING_FOR_USER, label="Waiting for you", pending_count=3))
        assert "Pending Requests (3)" in [a.text() for a in tray._menu.actions()]

        dlg = _SafetyDiagnosticsDialog(client=None)
        assert len(dlg._checkboxes) == 12
        assert all(not cb.isChecked() for cb in dlg._checkboxes)
        dlg.close()
    finally:
        tray.hide()
        dock.close()
        app.processEvents()
