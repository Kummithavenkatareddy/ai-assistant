"""SAM Phase V3-C Lightweight PySide6 Windows System Tray.

Another thin UI interface to SAM's SINGLE backend runtime — NEVER a second runtime.
Reuses existing authenticated `DockBackendClient` and `FloatingDockWindow`.

Safety guarantees:
- Emergency Stop triggers existing `/api/safety/emergency-stop` endpoint.
- Ordinary tray actions NEVER reset the emergency-stop latch.
- Guided Safety Diagnostics NEVER auto-records owner passes from simulated input.
- Hiding the dock or closing dashboard NEVER terminates SAM or cancels active tasks.
"""

from __future__ import annotations

import os
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from contracts.dock import DockPreferences, DockState, DockStatusSnapshot

_SAFETY_CHECKS = [
    ("01", "Physical mouse takeover immediately yields control & clears overlay"),
    ("02", "Physical keyboard takeover immediately yields control"),
    ("03", "Distinct double-Escape latches EMERGENCY_STOP"),
    ("04", "Single Escape does NOT latch EMERGENCY_STOP"),
    ("05", "Held Escape does NOT falsely trigger double-Escape"),
    ("06", "Synthetic input does NOT masquerade as physical user takeover"),
    ("07", "Post-stop dispatch is completely blocked while latched"),
    ("08", "Passive annotations & virtual cursor clear immediately on stop"),
    ("09", "Ordinary resume / tray click does NOT clear EMERGENCY_STOP"),
    ("10", "Trusted explicit reset returns system safely to IDLE"),
    ("11", "Revoking observation consent stops screenshots immediately"),
    ("12", "Normal Windows typing & pointer remain unaffected"),
]


def _make_sam_tray_icon(color_hex: str = "#2563EB") -> QtGui.QIcon:
    pm = QtGui.QPixmap(32, 32)
    pm.fill(QtCore.Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    p.setBrush(QtGui.QColor(color_hex))
    p.setPen(QtCore.Qt.PenStyle.NoPen)
    p.drawEllipse(2, 2, 28, 28)
    p.setPen(QtGui.QColor("#FFFFFF"))
    p.setFont(QtGui.QFont("Segoe UI", 16, QtGui.QFont.Weight.Bold))
    p.drawText(pm.rect(), QtCore.Qt.AlignmentFlag.AlignCenter, "S")
    p.end()
    return QtGui.QIcon(pm)


class _SafetyDiagnosticsDialog(QtWidgets.QDialog):
    """Guided 12-check physical owner safety diagnostic checklist (read-only live status + manual confirmation)."""

    def __init__(self, *, client: Optional[Any] = None, fixture_path: Optional[Path] = None, parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self._client = client
        self._fixture_path = fixture_path or (Path(__file__).resolve().parents[1] / "scratch" / "physical_safety_fixture.html")
        self.setWindowTitle("SAM — Guided Physical Safety Diagnostics")
        self.resize(560, 520)

        lay = QtWidgets.QVBoxLayout(self)
        self._status_lbl = QtWidgets.QLabel("Status: loading live backend safety state...", self)
        self._status_lbl.setWordWrap(True)
        lay.addWidget(self._status_lbl)

        open_btn = QtWidgets.QPushButton("Open Harmless Test Fixture (Counter & Toggle Box)", self)
        open_btn.clicked.connect(self._open_fixture)
        lay.addWidget(open_btn)

        scroll = QtWidgets.QScrollArea(self)
        scroll.setWidgetResizable(True)
        host = QtWidgets.QWidget(scroll)
        hl = QtWidgets.QVBoxLayout(host)
        self._checkboxes = []
        for code, desc in _SAFETY_CHECKS:
            cb = QtWidgets.QCheckBox(f"[{code}] {desc}", host)
            cb.setChecked(False)  # NEVER pre-checked or auto-passed!
            hl.addWidget(cb)
            self._checkboxes.append(cb)
        hl.addStretch(1)
        scroll.setWidget(host)
        lay.addWidget(scroll, 1)

        note = QtWidgets.QLabel(
            "Owner notice: Perform each check physically with your real mouse & keyboard. "
            "Checks are NOT auto-saved as passed; do not sign off simulated results.",
            self,
        )
        note.setWordWrap(True)
        lay.addWidget(note)

        row = QtWidgets.QHBoxLayout()
        refresh_btn = QtWidgets.QPushButton("Refresh Live Safety State", self)
        refresh_btn.clicked.connect(self.refresh_state)
        close_btn = QtWidgets.QPushButton("Close", self)
        close_btn.clicked.connect(self.accept)
        row.addWidget(refresh_btn)
        row.addStretch(1)
        row.addWidget(close_btn)
        lay.addLayout(row)
        self.refresh_state()

    def _open_fixture(self) -> None:
        if self._fixture_path.exists():
            webbrowser.open(self._fixture_path.as_uri())

    def refresh_state(self) -> None:
        if self._client is None:
            self._status_lbl.setText("Status: disconnected from backend (launch SAM backend for live hook telemetry).")
            return
        try:
            import httpx
            r = httpx.get(f"{self._client.base_url}/api/safety/status", headers=self._client._headers(), timeout=2.5)
            if r.status_code == 200:
                d = r.json()
                self._status_lbl.setText(
                    f"State: {d.get('state', 'UNKNOWN')} | Safety Gen: {d.get('safety_generation', '?')} | "
                    f"Hooks healthy: {d.get('hooks_healthy', '?')} | Owner: {d.get('execution_owner', 'none')} | "
                    f"Consent active: {d.get('observation_consent_active', False)}"
                )
            else:
                self._status_lbl.setText(f"Status: backend returned HTTP {r.status_code}.")
        except Exception as exc:
            self._status_lbl.setText(f"Status: unable to query safety state ({exc}).")


class _PreferencesDialog(QtWidgets.QDialog):
    """Startup & passive display preferences (opt-in login startup; never enables mic/observation)."""

    def __init__(self, prefs: DockPreferences, *, on_save: Callable[[DockPreferences], None], parent: Optional[QtWidgets.QWidget] = None) -> None:
        super().__init__(parent)
        self._prefs = prefs
        self._on_save = on_save
        self.setWindowTitle("SAM — Startup & Display Preferences")
        self.resize(400, 320)

        lay = QtWidgets.QVBoxLayout(self)
        self._cb_login = QtWidgets.QCheckBox("Launch SAM at Windows login (opt-in)", self)
        self._cb_login.setChecked(bool(prefs.launch_at_login))
        self._cb_show_dock = QtWidgets.QCheckBox("Show floating dock on startup", self)
        self._cb_show_dock.setChecked(bool(prefs.show_dock_on_startup))
        self._cb_restore_pos = QtWidgets.QCheckBox("Restore saved dock position", self)
        self._cb_restore_pos.setChecked(bool(prefs.restore_dock_position))
        self._cb_cursor = QtWidgets.QCheckBox("Show virtual cursor", self)
        self._cb_cursor.setChecked(bool(prefs.show_virtual_cursor))
        self._cb_hl = QtWidgets.QCheckBox("Show target highlights", self)
        self._cb_hl.setChecked(bool(prefs.show_target_highlights))
        self._cb_ctx = QtWidgets.QCheckBox("Show contextual feedback", self)
        self._cb_ctx.setChecked(bool(prefs.show_contextual_feedback))
        self._cb_dash = QtWidgets.QCheckBox("Open React dashboard on demand only", self)
        self._cb_dash.setChecked(bool(prefs.open_dashboard_on_demand))

        for w in (self._cb_login, self._cb_show_dock, self._cb_restore_pos, self._cb_cursor, self._cb_hl, self._cb_ctx, self._cb_dash):
            lay.addWidget(w)

        privacy_note = QtWidgets.QLabel(
            "Privacy guarantee: Startup preferences NEVER automatically enable microphone listening, "
            "screen observation, or persistent permission grants.",
            self,
        )
        privacy_note.setWordWrap(True)
        lay.addWidget(privacy_note)

        btns = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Save | QtWidgets.QDialogButtonBox.StandardButton.Cancel, self)
        btns.accepted.connect(self._save)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _save(self) -> None:
        updated = DockPreferences.from_dict({
            **self._prefs.to_dict(),
            "launch_at_login": self._cb_login.isChecked(),
            "show_dock_on_startup": self._cb_show_dock.isChecked(),
            "restore_dock_position": self._cb_restore_pos.isChecked(),
            "open_dashboard_on_demand": self._cb_dash.isChecked(),
            "show_virtual_cursor": self._cb_cursor.isChecked(),
            "show_target_highlights": self._cb_hl.isChecked(),
            "show_contextual_feedback": self._cb_ctx.isChecked(),
            # Strictly preserve fail-safe defaults: never auto-enable mic/observation on startup!
            "auto_start_mic": False,
            "auto_start_observation": False,
        })
        self._on_save(updated)
        self.accept()


class _AudioDiagnosticsDialog(QtWidgets.QDialog):
    """Native Qt Multimedia audio settings & live hardware diagnostics (works standalone without OVMS!)."""

    def __init__(
        self,
        *,
        client: Optional[Any] = None,
        dock_mic: Optional[Any] = None,
        dock_speaker: Optional[Any] = None,
        device_manager: Optional[Any] = None,
        parent: Optional[QtWidgets.QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._dock_mic = dock_mic
        self._dock_speaker = dock_speaker
        self._dev_mgr = device_manager
        self._testing_mic = False
        self._last_wake_diag: Dict[str, Any] = {}
        self.setWindowTitle("SAM — Native Audio Devices & Diagnostics (Qt Multimedia)")
        self.resize(560, 480)

        lay = QtWidgets.QVBoxLayout(self)

        # Device selectors (Follow Windows Default + available endpoints)
        form = QtWidgets.QFormLayout()
        self._in_combo = QtWidgets.QComboBox(self)
        self._out_combo = QtWidgets.QComboBox(self)
        form.addRow("Microphone:", self._in_combo)
        form.addRow("Speaker / Headphones:", self._out_combo)
        lay.addLayout(form)

        self._info = QtWidgets.QLabel("Loading Windows default audio endpoints...", self)
        self._info.setWordWrap(True)
        lay.addWidget(self._info)

        self._meter = QtWidgets.QProgressBar(self)
        self._meter.setRange(0, 100)
        self._meter.setValue(0)
        self._meter.setFormat("Live Input Level: %p%")
        lay.addWidget(self._meter)

        self._wake_meter = QtWidgets.QProgressBar(self)
        self._wake_meter.setRange(0, 100)
        self._wake_meter.setValue(0)
        self._wake_meter.setFormat("Hey SAM Wake Confidence: %p%")
        lay.addWidget(self._wake_meter)

        self._wake_info = QtWidgets.QLabel("Wake detector: waiting for WAKE_FRAME_DIAGNOSTIC (enable Hands-Free on dock)...", self)
        self._wake_info.setWordWrap(True)
        lay.addWidget(self._wake_info)

        if self._client is not None and hasattr(self._client, "wake_diagnostic"):
            try:
                self._client.wake_diagnostic.connect(self._on_wake_diag)
            except Exception:
                pass

        self._result = QtWidgets.QLabel("Last hardware test: none", self)
        self._result.setWordWrap(True)
        lay.addWidget(self._result)

        row = QtWidgets.QHBoxLayout()
        self._btn_mic = QtWidgets.QPushButton("Test Microphone", self)
        self._btn_mic.clicked.connect(self._toggle_mic_test)
        btn_tone = QtWidgets.QPushButton("Test Speaker (Tone)", self)
        btn_tone.clicked.connect(self._run_tone_test)
        btn_voice = QtWidgets.QPushButton("Test SAM Voice", self)
        btn_voice.clicked.connect(self._run_voice_test)
        btn_def = QtWidgets.QPushButton("Restore Defaults", self)
        btn_def.clicked.connect(self._restore_defaults)
        row.addWidget(self._btn_mic)
        row.addWidget(btn_tone)
        row.addWidget(btn_voice)
        row.addWidget(btn_def)
        lay.addLayout(row)

        close_btn = QtWidgets.QPushButton("Close", self)
        close_btn.clicked.connect(self.accept)
        lay.addWidget(close_btn)

        self._populate_devices()
        self._in_combo.currentIndexChanged.connect(self._on_in_selected)
        self._out_combo.currentIndexChanged.connect(self._on_out_selected)

        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    def _populate_devices(self) -> None:
        if self._dev_mgr is None:
            return
        self._in_combo.blockSignals(True)
        self._out_combo.blockSignals(True)
        self._in_combo.clear()
        self._out_combo.clear()
        self._in_combo.addItem(f"Follow Windows Default ({self._dev_mgr.default_input_name()})", "FOLLOW_SYSTEM_DEFAULT")
        for d in self._dev_mgr.list_inputs():
            self._in_combo.addItem(d["name"], d["id"])
        self._out_combo.addItem(f"Follow Windows Default ({self._dev_mgr.default_output_name()})", "FOLLOW_SYSTEM_DEFAULT")
        for d in self._dev_mgr.list_outputs():
            self._out_combo.addItem(d["name"], d["id"])
        self._in_combo.setCurrentIndex(max(0, self._in_combo.findData(self._dev_mgr.input_policy)))
        self._out_combo.setCurrentIndex(max(0, self._out_combo.findData(self._dev_mgr.output_policy)))
        self._in_combo.blockSignals(False)
        self._out_combo.blockSignals(False)

    def _on_in_selected(self) -> None:
        if self._dev_mgr is None:
            return
        self._dev_mgr.set_input_policy(str(self._in_combo.currentData() or "FOLLOW_SYSTEM_DEFAULT"))
        if self._dock_mic is not None and self._dock_mic.is_running:
            self._dock_mic.switch_device_if_active()

    def _on_out_selected(self) -> None:
        if self._dev_mgr is None:
            return
        self._dev_mgr.set_output_policy(str(self._out_combo.currentData() or "FOLLOW_SYSTEM_DEFAULT"))

    def _restore_defaults(self) -> None:
        if self._dev_mgr is not None:
            self._dev_mgr.restore_defaults()
            self._populate_devices()
            self._result.setText("Restored Follow Windows Default for input & output.")

    def _toggle_mic_test(self) -> None:
        if self._dock_mic is None:
            self._result.setText("No dock microphone adapter attached.")
            return
        if not self._testing_mic:
            ok = self._dock_mic.start("local_diag_mic_test")
            self._testing_mic = bool(ok)
            self._btn_mic.setText("Stop Mic Test" if ok else "Test Microphone")
            self._result.setText("Live mic test running (speak or stay silent to verify freshness)..." if ok else "Failed to open mic.")
        else:
            st = self._dock_mic.get_stats()
            self._dock_mic.stop()
            self._testing_mic = False
            self._btn_mic.setText("Test Microphone")
            self._result.setText(
                f"Mic test stopped: frames={st.get('total_frames_emitted')} dup_frames={st.get('duplicate_frames')} "
                f"samples={st.get('total_samples_captured')} elapsed={st.get('elapsed_sec')}s"
            )

    def _run_tone_test(self) -> None:
        if self._dock_speaker is not None:
            res = self._dock_speaker.play_local_tone()
            self._result.setText(f"Tone queued via QAudioSink -> {res.get('device')} (confirm audibility physically!)")
            return
        self._result.setText("No dock speaker adapter attached.")

    def _run_voice_test(self) -> None:
        if self._client is None:
            self._result.setText("Backend offline — use 'Test Speaker (Tone)' for standalone hardware check.")
            return
        res = self._client.post_json("/api/audio/test-speaker", {"mode": "voice"})
        self._result.setText(f"Voice test: {res}")

    def closeEvent(self, evt: QtGui.QCloseEvent) -> None:  # noqa: N802
        self._timer.stop()
        if self._testing_mic and self._dock_mic is not None:
            self._dock_mic.stop()
            self._testing_mic = False
        super().closeEvent(evt)

    def _on_wake_diag(self, data: Dict[str, Any]) -> None:
        self._last_wake_diag = dict(data or {})
        sc = float(self._last_wake_diag.get("latest_score") or 0.0)
        th = float(self._last_wake_diag.get("threshold") or 0.38)
        self._wake_meter.setValue(min(100, max(0, int(round(sc * 100.0)))))
        self._wake_info.setText(
            f"Wake: score={sc:.3f} / thresh={th:.3f} | decision={self._last_wake_diag.get('decision', '—')} | "
            f"frames={self._last_wake_diag.get('total_frames', 0)} | "
            f"cand={self._last_wake_diag.get('candidate_count', 0)} conf={self._last_wake_diag.get('confirmed_count', 0)} | "
            f"cooldown={self._last_wake_diag.get('cooldown_active', False)}"
        )

    def refresh(self) -> None:
        lines = []
        if self._dev_mgr is not None:
            lines.append(f"Windows default input: {self._dev_mgr.default_input_name() or '—'} (policy={self._dev_mgr.input_policy[:16]})")
            lines.append(f"Windows default output: {self._dev_mgr.default_output_name() or '—'} (policy={self._dev_mgr.output_policy[:16]})")
        if self._dock_mic is not None:
            st = self._dock_mic.get_stats()
            rms = float(st.get("last_rms") or 0.0)
            self._meter.setValue(min(100, int(round(rms * 400))))
            lines.append(
                f"Adapter: {st.get('adapter')} | running={st.get('running')} gen={st.get('generation')} | "
                f"frames={st.get('total_frames_emitted')} dup={st.get('duplicate_frames')} rms={rms:.5f} peak={float(st.get('last_peak') or 0.0):.5f}"
            )
        if self._dock_speaker is not None:
            lpb = self._dock_speaker.get_last_result()
            if lpb:
                lines.append(f"Last playback: {lpb.get('status')} on {lpb.get('device_name')} ({lpb.get('elapsed_sec', '?')}s / {lpb.get('expected_sec', '?')}s)")
        self._info.setText("\n".join(lines) if lines else "No local audio adapter attached.")


class SamSystemTray(QtWidgets.QSystemTrayIcon):
    """Lightweight Windows system tray providing unified access to SAM's single runtime."""

    def __init__(
        self,
        *,
        dock: Any,
        client: Optional[Any] = None,
        on_quit_sam: Optional[Callable[[], None]] = None,
        on_prefs_saved: Optional[Callable[[DockPreferences], None]] = None,
        status_provider: Optional[Callable[[], str]] = None,
        parent: Optional[QtCore.QObject] = None,
    ) -> None:
        super().__init__(_make_sam_tray_icon("#2563EB"), parent)
        self._dock = dock
        self._client = client
        self._on_quit_sam = on_quit_sam
        self._on_prefs_saved = on_prefs_saved
        self._status_provider = status_provider
        self.setToolTip("SAM AI Assistant")

        self._menu = QtWidgets.QMenu()
        self.act_toggle_dock = self._menu.addAction("Show / Hide Dock", self._toggle_dock)
        self.act_open_dash = self._menu.addAction("Open Dashboard", self._open_dashboard)
        self.act_pending = self._menu.addAction("Pending Requests (0)", self._open_pending_requests)
        self.act_mic_settings = self._menu.addAction("Microphone Settings", self._open_mic_settings)
        self._menu.addSeparator()
        self.act_status = self._menu.addAction("Runtime Status", self._show_runtime_status)
        self.act_diag = self._menu.addAction("Run Safety Diagnostics", self._open_safety_diagnostics)
        self.act_prefs = self._menu.addAction("Preferences", self._open_preferences)
        self._menu.addSeparator()
        self.act_estop = self._menu.addAction("Emergency Stop", self._trigger_emergency_stop)
        self.act_quit = self._menu.addAction("Quit SAM", self._quit_sam)
        self.setContextMenu(self._menu)
        self.activated.connect(self._on_activated)

    def _on_activated(self, reason: QtWidgets.QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QtWidgets.QSystemTrayIcon.ActivationReason.Trigger, QtWidgets.QSystemTrayIcon.ActivationReason.DoubleClick):
            self._toggle_dock()

    def update_snapshot(self, snap: DockStatusSnapshot) -> None:
        cnt = int(snap.pending_count or 0)
        self.act_pending.setText(f"Pending Requests ({cnt})")
        self.setToolTip(f"SAM — {snap.label}" + (f" ({cnt} pending)" if cnt > 0 else ""))
        icon_col = "#EF4444" if snap.emergency_stopped else ("#F59E0B" if cnt > 0 or snap.state == DockState.WAITING_FOR_USER else "#2563EB")
        self.setIcon(_make_sam_tray_icon(icon_col))

    def _toggle_dock(self) -> None:
        if self._dock is None:
            return
        if self._dock.isVisible():
            self._dock.hide()
        else:
            self._dock.show()
            self._dock.raise_()

    def _open_dashboard(self) -> None:
        if self._dock is not None and hasattr(self._dock, "open_dashboard"):
            self._dock.open_dashboard()
        else:
            webbrowser.open("http://127.0.0.1:5173")

    def _open_pending_requests(self) -> None:
        if self._dock is not None:
            self._dock.show()
            self._dock.raise_()
            if hasattr(self._dock, "set_permission_centre_open"):
                self._dock.set_permission_centre_open(True)

    def _open_mic_settings(self) -> None:
        dlg = _AudioDiagnosticsDialog(
            client=self._client,
            dock_mic=getattr(self._dock, "_dock_mic", None),
            dock_speaker=getattr(self._dock, "_dock_speaker", None),
            device_manager=getattr(self._dock, "_dock_dev_mgr", None),
        )
        dlg.exec()

    def _show_runtime_status(self) -> None:
        msg = self._status_provider() if self._status_provider is not None else "Connected state unavailable."
        QtWidgets.QMessageBox.information(None, "SAM — Runtime Status", msg)

    def _open_safety_diagnostics(self) -> None:
        dlg = _SafetyDiagnosticsDialog(client=self._client)
        dlg.exec()

    def _open_preferences(self) -> None:
        prefs = getattr(self._dock, "_prefs", None) or DockPreferences()
        def _apply(updated: DockPreferences) -> None:
            if self._dock is not None:
                self._dock._prefs = updated
                if hasattr(self._dock, "_sync_overlay_prefs"):
                    self._dock._sync_overlay_prefs()
                if hasattr(self._dock, "_save_timer"):
                    self._dock._save_timer.start()
            if self._on_prefs_saved is not None:
                self._on_prefs_saved(updated)
        dlg = _PreferencesDialog(prefs, on_save=_apply)
        dlg.exec()

    def _trigger_emergency_stop(self) -> None:
        # Strictly triggers existing deterministic emergency-stop; NEVER resets latch!
        if self._client is not None:
            self._client.post_json("/api/safety/emergency-stop", {"source": "system_tray", "reason": "Tray Emergency Stop"})

    def _quit_sam(self) -> None:
        if self._on_quit_sam is not None:
            self._on_quit_sam()
