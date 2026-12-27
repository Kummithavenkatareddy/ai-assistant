"""Windows desktop integration & local OVMS Profile B perception tests (Phase P0-B).

Spawns a separate clean child GUI process (so Tk/Tcl DLLs never collide with
pytest teardown threads on Python 3.14 Windows) displaying a synthetic
non-sensitive control window, then verifies MssCaptureBackend PrintWindow/MSS,
WDA_EXCLUDEFROMCAPTURE virtual cursor exclusion, minimize/move/resize, privacy
blocking, and optional live OVMS 127.0.0.1:8101/v1 visual inference.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import textwrap
import time
from typing import Optional

import numpy as np
import pytest

from contracts.perception import (
    CaptureFailureReason,
    CaptureScope,
    CaptureScopeKind,
    FrameAccessRequest,
    ObservationConsent,
    PerceptionLifecycleState,
)
from contracts.visualization import (
    ExecutionVisualizationEvent,
    VisualizationActionState,
    VisualizationPreferences,
    VisualizationTargetBounds,
)
from perception.capture import MssCaptureBackend, inspect_win32_window
from perception.privacy import WindowSurfaceInfo
from perception.service import PerceptionService

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only desktop perception integration")


_TK_SUBPROCESS_SCRIPT = textwrap.dedent(
    """
    import ctypes
    import queue
    import sys
    import threading
    import tkinter as tk

    title = sys.argv[1] if len(sys.argv) > 1 else "SAM P0B Test Harness Window"
    root = tk.Tk()
    root.title(title)
    root.geometry("680x420+120+120")
    root.configure(bg="#F8FAFC")

    var = tk.StringVar(value="Status: Ready for Checkout")
    lbl = tk.Label(root, textvariable=var, font=("Segoe UI", 18, "bold"), bg="#F8FAFC", fg="#0F172A")
    lbl.pack(pady=16)
    tk.Button(root, text="Submit Order", font=("Segoe UI", 14), bg="#2563EB", fg="white", width=18).pack(pady=8)
    tk.Button(root, text="Cancel Request", font=("Segoe UI", 14), bg="#E2E8F0", fg="#0F172A", width=18).pack(pady=8)

    root.update()
    root.lift()
    inner_hwnd = int(root.winfo_id())
    root_hwnd = int(ctypes.windll.user32.GetAncestor(ctypes.c_void_p(inner_hwnd), 2) or 0)
    hwnd = root_hwnd or int(ctypes.windll.user32.GetParent(ctypes.c_void_p(inner_hwnd)) or 0) or inner_hwnd
    print(f"HWND={hwnd}", flush=True)

    cmd_q: queue.Queue[str] = queue.Queue()

    def _stdin_reader():
        for raw in sys.stdin:
            cmd_q.put(raw.strip())

    def _drain_cmds():
        while not cmd_q.empty():
            cmd = cmd_q.get_nowait()
            if cmd == "QUIT":
                root.destroy()
                return
            elif cmd.startswith("BANNER "):
                parts = cmd.split("|", 2)
                txt = parts[0][7:]
                bg = parts[1] if len(parts) > 1 else "#DC2626"
                fg = parts[2] if len(parts) > 2 else "#FFFFFF"
                var.set(txt)
                root.configure(bg=bg)
                lbl.configure(bg=bg, fg=fg)
                root.update()
            elif cmd == "MINIMIZE":
                ctypes.windll.user32.ShowWindow(ctypes.c_void_p(hwnd), 6)
                root.update_idletasks()
            elif cmd == "RESTORE":
                ctypes.windll.user32.ShowWindow(ctypes.c_void_p(hwnd), 9)
                root.lift()
                root.update_idletasks()
            elif cmd.startswith("RESIZE "):
                root.geometry(cmd[7:])
                root.update()
        root.after(25, _drain_cmds)

    threading.Thread(target=_stdin_reader, daemon=True).start()
    root.after(25, _drain_cmds)
    root.mainloop()
    """
)


class _SyntheticDesktopHarness:
    """Out-of-process visible Win32 Tkinter window."""

    def __init__(self, title: str = "SAM P0B Test Harness Window") -> None:
        self.title = title
        self._proc: Optional[subprocess.Popen[str]] = None
        self._hwnd: int = 0

    def start(self) -> int:
        self._proc = subprocess.Popen(
            [sys.executable, "-c", _TK_SUBPROCESS_SCRIPT, self.title],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert self._proc.stdout is not None
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            line = self._proc.stdout.readline().strip()
            if line.startswith("HWND="):
                self._hwnd = int(line.split("=", 1)[1])
                break
        assert self._hwnd > 0, "Subprocess test window failed to report HWND"
        time.sleep(0.25)
        return self._hwnd

    def _send(self, cmd: str) -> None:
        if self._proc and self._proc.stdin and self._proc.poll() is None:
            self._proc.stdin.write(cmd + "\n")
            self._proc.stdin.flush()

    def set_banner(self, text: str, bg: str = "#DC2626", fg: str = "#FFFFFF") -> None:
        self._send(f"BANNER {text}|{bg}|{fg}")
        time.sleep(0.2)

    def minimize(self) -> None:
        if self._hwnd:
            import ctypes
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(self._hwnd), 6)
        self._send("MINIMIZE")
        time.sleep(0.1)

    def restore(self) -> None:
        if self._hwnd:
            import ctypes
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(self._hwnd), 9)
        self._send("RESTORE")
        time.sleep(0.1)

    def move_resize(self, geom: str) -> None:
        self._send(f"RESIZE {geom}")
        time.sleep(0.2)

    def stop(self) -> None:
        if self._proc is None:
            return
        try:
            self._send("QUIT")
            self._proc.wait(timeout=3.0)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass
        self._proc = None


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


def test_real_win32_window_capture_minimize_move_resize_and_overlay_exclusion():
    harness = _SyntheticDesktopHarness()
    hwnd = harness.start()
    backend = MssCaptureBackend()
    svc: Optional[PerceptionService] = None
    overlay = None
    try:
        surf = inspect_win32_window(hwnd)
        assert surf is not None and surf.hwnd == hwnd

        fg_state = {"surface": surf}
        svc = PerceptionService(
            config={"enabled": True, "heartbeat_seconds": 3.0, "change_threshold": 1.5},
            backend=backend,
            foreground_inspector=lambda: fg_state["surface"],
            window_inspector=lambda h: inspect_win32_window(h),
            visible_windows_inspector=lambda: [fg_state["surface"]],
        )
        consent = ObservationConsent(
            consent_id="win_test",
            consent_generation=1,
            granted_by="integration_test",
            allowed_scope=CaptureScope(kind=CaptureScopeKind.WINDOW, target_hwnd=hwnd),
            granted_monotonic=time.monotonic(),
        )
        from unittest.mock import patch
        with patch.object(svc, "_ensure_worker_started_locked", lambda: None):
            assert svc.start_observation(consent)[0] is True
            assert svc.run_single_tick_for_test() == CaptureFailureReason.NONE
            assert svc.run_single_tick_for_test() == CaptureFailureReason.NONE
            m1 = svc.get_metrics()
            assert m1["retained_frames"] == 1
            assert m1["duplicates_suppressed"] == 1

            # Dynamic banner/color update -> detected cleanly
            harness.set_banner("Error: Invalid Payment Card", bg="#DC2626", fg="#FFFFFF")
            assert svc.run_single_tick_for_test() == CaptureFailureReason.NONE
            assert svc.get_metrics()["retained_frames"] == 2

            # Resize / move updates geometry cleanly
            harness.move_resize("820x500+160+140")
            assert svc.run_single_tick_for_test() == CaptureFailureReason.NONE
            obs_resized = svc.get_observation(FrameAccessRequest(consumer_id="geom_chk", include_image_bytes=True))
            assert obs_resized.available and obs_resized.metadata is not None
            assert obs_resized.metadata.geometry.dpi_scale > 0.0

            # Minimized window returns explicit MINIMIZED_WINDOW (never silent monitor fallback)
            harness.minimize()
            deadline = time.monotonic() + 5.0
            min_confirmed = False
            while time.monotonic() < deadline:
                s_chk = inspect_win32_window(hwnd)
                if s_chk is not None and s_chk.is_minimized:
                    min_confirmed = True
                    break
                time.sleep(0.05)
            assert min_confirmed, "Disposable Win32 harness window did not reach minimized state within 5.0s"
            r_min = svc.run_single_tick_for_test()
            assert r_min == CaptureFailureReason.MINIMIZED_WINDOW
            harness.restore()
            deadline = time.monotonic() + 5.0
            restored_confirmed = False
            while time.monotonic() < deadline:
                s_chk = inspect_win32_window(hwnd)
                if s_chk is not None and not s_chk.is_minimized:
                    restored_confirmed = True
                    break
                time.sleep(0.05)
            assert restored_confirmed, "Disposable Win32 harness window did not restore within 5.0s"

            # Sensitive foreground switch -> PRIVACY_BLOCKED + buffer purge
            fg_state["surface"] = WindowSurfaceInfo(
                hwnd=999999, pid=999, app_name="keepassxc.exe", window_title="KeePassXC",
                is_visible=True, rect=(0, 0, 800, 600),
            )
            r_priv = svc.run_single_tick_for_test()
            assert r_priv == CaptureFailureReason.PRIVACY_BLOCKED
            assert svc.state == PerceptionLifecycleState.PRIVACY_BLOCKED
            assert svc.get_metrics()["ring_retained_frames"] == 0

        # Real WindowsCursorOverlayBackend WDA_EXCLUDEFROMCAPTURE verification
        from capabilities.browser.drivers.windows_cursor_overlay import WindowsCursorOverlayBackend
        overlay = WindowsCursorOverlayBackend(allow_win32_window=True)
        prefs = VisualizationPreferences(show_virtual_cursor=True, highlight_active_elements=True, show_action_descriptions=True)
        surf_after = inspect_win32_window(hwnd)
        assert surf_after is not None and surf_after.rect is not None
        wl, wt, wr, wb = surf_after.rect

        fg_state["surface"] = surf_after
        clean_acq = backend.grab(CaptureScope(kind=CaptureScopeKind.WINDOW, target_hwnd=hwnd))
        assert clean_acq.available and clean_acq.rgb_bytes
        clean_arr = np.frombuffer(clean_acq.rgb_bytes, dtype=np.uint8).reshape(clean_acq.image_height, clean_acq.image_width, 3)

        overlay.emit(
            ExecutionVisualizationEvent(
                task_id="t_vis",
                state=VisualizationActionState.CLICKING,
                action_label="Click Submit Order",
                target_label="Submit Order",
                target_hwnd=hwnd,
                is_coordinate_backed=True,
                bounds=VisualizationTargetBounds(
                    x=wl + 150,
                    y=wt + 120,
                    width=140,
                    height=40,
                    click_x=wl + 180,
                    click_y=wt + 140,
                    window_x=wl,
                    window_y=wt,
                    window_width=wr - wl,
                    window_height=wb - wt,
                    coordinate_space="screen",
                ),
            ),
            prefs,
        )
        time.sleep(0.35)
        ov_metrics = overlay.get_metrics()
        assert ov_metrics["hwnd"] > 0
        assert ov_metrics["capture_affinity_attempted"] is True
        assert ov_metrics["capture_excluded"] is True

        pw_acq = backend.grab(CaptureScope(kind=CaptureScopeKind.WINDOW, target_hwnd=hwnd))
        assert pw_acq.available and pw_acq.rgb_bytes
        pw_arr = np.frombuffer(pw_acq.rgb_bytes, dtype=np.uint8).reshape(pw_acq.image_height, pw_acq.image_width, 3)
        if pw_arr.shape == clean_arr.shape:
            assert float(np.mean(np.abs(pw_arr.astype(np.float32) - clean_arr.astype(np.float32)))) < 2.0

        mss_acq = backend.grab(
            CaptureScope(kind=CaptureScopeKind.REGION, region_bounds=(wl + 10, wt + 10, wr - 10, wb - 10))
        )
        assert mss_acq.available and mss_acq.rgb_bytes
        mss_arr = np.frombuffer(mss_acq.rgb_bytes, dtype=np.uint8).reshape(mss_acq.image_height, mss_acq.image_width, 3)
        blue_mask = (np.abs(mss_arr[:, :, 0].astype(int) - 59) < 12) & (np.abs(mss_arr[:, :, 1].astype(int) - 130) < 12) & (np.abs(mss_arr[:, :, 2].astype(int) - 246) < 12)
        assert int(np.sum(blue_mask)) < 25
    finally:
        if overlay is not None:
            overlay.shutdown()
        if svc is not None:
            svc.shutdown()
        backend.close()
        harness.stop()


def test_live_ovms_profile_b_vision_manager_query(monkeypatch):
    if not _port_open("127.0.0.1", 8101):
        pytest.skip("OVMS unified Profile B (127.0.0.1:8101) not running in this test invocation")

    monkeypatch.setenv("SAM_MODEL_PROFILE", "UNIFIED_MULTIMODAL")
    monkeypatch.setenv("SAM_EXTERNAL_LOCAL_ENDPOINT", "1")
    monkeypatch.setenv("SAM_VISION_PROVIDER", "local_1")
    monkeypatch.setenv("SAM_VISION_BASE_URL", "http://127.0.0.1:8101/v1")
    monkeypatch.setenv("SAM_VISION_MODEL", "Qwen3-VL-4B-Instruct")
    monkeypatch.setenv("LOCAL_LLM_ENDPOINT", "http://127.0.0.1:8101/v1")
    monkeypatch.setenv("LOCAL_LLM_MODEL", "Qwen3-VL-4B-Instruct")
    monkeypatch.setenv("SAM_ALLOW_CLOUD_INFERENCE", "0")

    harness = _SyntheticDesktopHarness(title="SAM P0B Live OVMS Verification")
    hwnd = harness.start()
    backend = MssCaptureBackend()
    svc: Optional[PerceptionService] = None
    try:
        surf = inspect_win32_window(hwnd)
        assert surf is not None
        svc = PerceptionService(
            config={"enabled": True},
            backend=backend,
            foreground_inspector=lambda: surf,
            window_inspector=lambda h: inspect_win32_window(h),
            visible_windows_inspector=lambda: [surf],
        )
        consent = ObservationConsent(
            consent_id="live_ovms_p0b",
            consent_generation=1,
            granted_by="live_test",
            allowed_scope=CaptureScope(kind=CaptureScopeKind.WINDOW, target_hwnd=hwnd),
            granted_monotonic=time.monotonic(),
        )
        from unittest.mock import patch
        with patch.object(svc, "_ensure_worker_started_locked", lambda: None):
            assert svc.start_observation(consent)[0] is True
            assert svc.run_single_tick_for_test() == CaptureFailureReason.NONE

        from core.vision_manager import VisionManager
        vm = VisionManager()
        res = vm.analyze_recent_observation(
            "List the visible buttons and status text shown in this window.",
            perception_service=svc,
            allow_cloud_fallback=False,
        )
        assert res["available"] is True and res["success"] is True
        text_low = res["text"].lower()
        assert ("submit" in text_low) or ("cancel" in text_low) or ("checkout" in text_low) or ("ready" in text_low)
    finally:
        if svc is not None:
            svc.shutdown()
        backend.close()
        harness.stop()
