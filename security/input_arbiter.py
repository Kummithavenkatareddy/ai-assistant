"""Windows low-level input observation arbiter (Phase P0-C).

Non-keylogging design:
- Registers WH_KEYBOARD_LL (13) and WH_MOUSE_LL (14) on a dedicated Win32 message-pump thread.
- Hook callbacks are non-blocking: extract ONLY origin tag (dwExtraInfo), event kind,
  monotonic timestamp, boolean `is_escape`, auto-repeat state, and screen coordinates
  into a bounded ring queue; ALWAYS call CallNextHookEx so ordinary user input is
  never swallowed or delayed.
- NEVER logs, stores, buffers, or transmits typed characters, passwords, vk/scan codes
  (other than `vkCode == 0x1B`), clipboard content, or full keystroke sequences.
- Separates the OS hook pump thread from the dispatcher thread that notifies SafetyController.
- Adapted pump error & fail-safe pattern from Freefall `clients/windows/src/hooks.rs` &
  `clients/windows/src/win/monitor.rs` (MIT License).
"""

from __future__ import annotations

import collections
import ctypes
import ctypes.wintypes as wt
import math
import sys
import threading
import time
from typing import Callable, Deque, Optional

from contracts.safety import (
    SAM_SYNTHETIC_INPUT_TAG,
    HookHealthStatus,
    InputActivity,
    InputActivityKind,
    InputHookHealth,
    InputOrigin,
)
from logs.logger import logger


_WH_KEYBOARD_LL = 13
_WH_MOUSE_LL = 14
_HC_ACTION = 0
_WM_QUIT = 0x0012
_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_WM_SYSKEYDOWN = 0x0104
_WM_SYSKEYUP = 0x0105
_WM_MOUSEMOVE = 0x0200
_WM_LBUTTONDOWN = 0x0201
_WM_LBUTTONUP = 0x0202
_WM_RBUTTONDOWN = 0x0204
_WM_RBUTTONUP = 0x0205
_WM_MBUTTONDOWN = 0x0207
_WM_MBUTTONUP = 0x0208
_WM_MOUSEWHEEL = 0x020A
_WM_XBUTTONDOWN = 0x020B
_WM_XBUTTONUP = 0x020C
_WM_MOUSEHWHEEL = 0x020E
_VK_ESCAPE = 0x1B
_LLKHF_INJECTED = 0x10
_LLKHF_LOWER_IL_INJECTED = 0x02
_LLMHF_INJECTED = 0x01
_LLMHF_LOWER_IL_INJECTED = 0x02


if sys.platform == "win32":
    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class _KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wt.DWORD),
            ("scanCode", wt.DWORD),
            ("flags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", _POINT),
            ("mouseData", wt.DWORD),
            ("flags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    _HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)
else:
    _KBDLLHOOKSTRUCT = None
    _MSLLHOOKSTRUCT = None
    _HOOKPROC = None


def classify_event_origin(dw_extra_info: int, injected_flag: bool) -> InputOrigin:
    """Classify low-level hook input origin without treating marker as auth."""
    if int(dw_extra_info or 0) == SAM_SYNTHETIC_INPUT_TAG:
        return InputOrigin.SAM_SYNTHETIC
    if injected_flag or int(dw_extra_info or 0) != 0:
        return InputOrigin.FOREIGN_INJECTED
    return InputOrigin.USER_PHYSICAL


def interpret_keyboard_event(
    *,
    wparam: int,
    vk_code: int,
    flags: int,
    dw_extra_info: int,
    monotonic_ts: float,
    was_escape_held: bool,
) -> tuple[Optional[InputActivity], bool]:
    """Pure conversion from Win32 KBDLLHOOKSTRUCT fields to sanitized InputActivity.

    Returns ``(activity_or_none, next_escape_held_state)`` without retaining non-Escape keys.
    """
    is_esc = int(vk_code) == _VK_ESCAPE
    injected = bool(int(flags) & (_LLKHF_INJECTED | _LLKHF_LOWER_IL_INJECTED))
    origin = classify_event_origin(dw_extra_info, injected)

    if wparam in (_WM_KEYDOWN, _WM_SYSKEYDOWN):
        is_repeat = bool(is_esc and was_escape_held and origin != InputOrigin.SAM_SYNTHETIC)
        next_esc_held = True if (is_esc and origin != InputOrigin.SAM_SYNTHETIC) else was_escape_held
        return (
            InputActivity(
                kind=InputActivityKind.KEY_DOWN,
                origin=origin,
                monotonic_ts=monotonic_ts,
                is_escape=is_esc,
                is_repeat=is_repeat,
                dw_extra_info=int(dw_extra_info or 0),
            ),
            next_esc_held,
        )
    if wparam in (_WM_KEYUP, _WM_SYSKEYUP):
        next_esc_held = False if (is_esc and origin != InputOrigin.SAM_SYNTHETIC) else was_escape_held
        return (
            InputActivity(
                kind=InputActivityKind.KEY_UP,
                origin=origin,
                monotonic_ts=monotonic_ts,
                is_escape=is_esc,
                is_repeat=False,
                dw_extra_info=int(dw_extra_info or 0),
            ),
            next_esc_held,
        )
    return None, was_escape_held


def interpret_mouse_event(
    *,
    wparam: int,
    flags: int,
    dw_extra_info: int,
    x: int,
    y: int,
    prev_x: Optional[int],
    prev_y: Optional[int],
    monotonic_ts: float,
) -> Optional[InputActivity]:
    """Pure conversion from Win32 MSLLHOOKSTRUCT fields to sanitized InputActivity."""
    injected = bool(int(flags) & (_LLMHF_INJECTED | _LLMHF_LOWER_IL_INJECTED))
    origin = classify_event_origin(dw_extra_info, injected)

    if wparam == _WM_MOUSEMOVE:
        delta = math.hypot(x - prev_x, y - prev_y) if (prev_x is not None and prev_y is not None) else 0.0
        return InputActivity(
            kind=InputActivityKind.MOUSE_MOVE,
            origin=origin,
            monotonic_ts=monotonic_ts,
            delta_px=delta,
            x=int(x),
            y=int(y),
            dw_extra_info=int(dw_extra_info or 0),
        )
    if wparam in (_WM_LBUTTONDOWN, _WM_RBUTTONDOWN, _WM_MBUTTONDOWN, _WM_XBUTTONDOWN):
        return InputActivity(
            kind=InputActivityKind.MOUSE_DOWN,
            origin=origin,
            monotonic_ts=monotonic_ts,
            x=int(x),
            y=int(y),
            dw_extra_info=int(dw_extra_info or 0),
        )
    if wparam in (_WM_LBUTTONUP, _WM_RBUTTONUP, _WM_MBUTTONUP, _WM_XBUTTONUP):
        return InputActivity(
            kind=InputActivityKind.MOUSE_UP,
            origin=origin,
            monotonic_ts=monotonic_ts,
            x=int(x),
            y=int(y),
            dw_extra_info=int(dw_extra_info or 0),
        )
    if wparam in (_WM_MOUSEWHEEL, _WM_MOUSEHWHEEL):
        return InputActivity(
            kind=InputActivityKind.MOUSE_WHEEL,
            origin=origin,
            monotonic_ts=monotonic_ts,
            x=int(x),
            y=int(y),
            dw_extra_info=int(dw_extra_info or 0),
        )
    return None


# Single process-wide owner guard so isolated runtimes never register duplicate global LL hooks
_GLOBAL_HOOK_OWNER_LOCK = threading.Lock()
_ACTIVE_GLOBAL_ARBITER: Optional["WindowsInputArbiter"] = None


class WindowsInputArbiter:
    """Thread-isolated Windows LL hook arbiter forwarding minimal activity to SafetyController."""

    def __init__(
        self,
        *,
        on_activity: Optional[Callable[[InputActivity], None]] = None,
        on_health_change: Optional[Callable[[InputHookHealth], None]] = None,
        install_os_hooks: bool = True,
        max_queue_size: int = 256,
    ) -> None:
        self._on_activity = on_activity
        self._on_health_change = on_health_change
        self._install_os_hooks = bool(install_os_hooks) and (sys.platform == "win32")

        q_cap = max(32, int(max_queue_size))
        self._lock = threading.RLock()
        self._escape_queue: Deque[InputActivity] = collections.deque(maxlen=max(16, q_cap // 4))
        self._critical_queue: Deque[InputActivity] = collections.deque(maxlen=q_cap)
        self._move_queue: Deque[InputActivity] = collections.deque(maxlen=max(16, q_cap // 2))
        self._queue: Deque[InputActivity] = self._critical_queue
        self._queue_event = threading.Event()
        self._stop_event = threading.Event()

        self._pump_thread: Optional[threading.Thread] = None
        self._consumer_thread: Optional[threading.Thread] = None
        self._ready_event = threading.Event()
        self._start_error: str = ""
        self._pump_tid: int = 0
        self._kb_hook: int = 0
        self._ms_hook: int = 0
        self._kb_proc_ref = None
        self._ms_proc_ref = None

        self._esc_held = False
        self._prev_mouse_xy: Optional[tuple[int, int]] = None
        self._last_pump_monotonic: float = 0.0
        self._events_observed: int = 0
        self._events_dropped: int = 0
        self._escape_events_dropped: int = 0
        self._critical_events_dropped: int = 0
        self._move_events_dropped: int = 0
        self._health = InputHookHealth(
            status=HookHealthStatus.DISABLED if not self._install_os_hooks else HookHealthStatus.STOPPED
        )

    def get_health(self) -> InputHookHealth:
        with self._lock:
            pump_alive = self._pump_thread is not None and self._pump_thread.is_alive()
            if (
                self._install_os_hooks
                and self._health.status == HookHealthStatus.HEALTHY
                and not pump_alive
            ):
                return InputHookHealth(
                    status=HookHealthStatus.FAILED,
                    keyboard_hook_installed=False,
                    mouse_hook_installed=False,
                    thread_alive=False,
                    last_pump_monotonic=self._last_pump_monotonic,
                    last_error="hook_pump_thread_died",
                )
            return self._health

    def get_stats(self) -> dict:
        with self._lock:
            esc_d = len(self._escape_queue)
            crit_d = len(self._critical_queue)
            move_d = len(self._move_queue)
            return {
                "install_os_hooks": self._install_os_hooks,
                "events_observed": self._events_observed,
                "events_dropped": self._events_dropped,
                "escape_events_dropped": self._escape_events_dropped,
                "critical_events_dropped": self._critical_events_dropped,
                "move_events_dropped": self._move_events_dropped,
                "queue_depth": esc_d + crit_d + move_d,
                "escape_queue_depth": esc_d,
                "critical_queue_depth": crit_d,
                "move_queue_depth": move_d,
                "health": self.get_health().to_public_dict(),
            }

    def start(self, timeout_sec: float = 3.0) -> InputHookHealth:
        """Install global Win32 LL hooks cleanly (at most one active global owner per process)."""
        if not self._install_os_hooks:
            with self._lock:
                self._stop_event.clear()
                if self._consumer_thread is None or not self._consumer_thread.is_alive():
                    self._consumer_thread = threading.Thread(
                        target=self._consumer_loop,
                        name="sam-input-arbiter-consumer",
                        daemon=True,
                    )
                    self._consumer_thread.start()
            h = InputHookHealth(status=HookHealthStatus.DISABLED)
            self._set_health(h)
            return h

        global _ACTIVE_GLOBAL_ARBITER
        with _GLOBAL_HOOK_OWNER_LOCK:
            if _ACTIVE_GLOBAL_ARBITER is not None and _ACTIVE_GLOBAL_ARBITER is not self:
                h = InputHookHealth(
                    status=HookHealthStatus.DISABLED,
                    last_error="duplicate_global_hook_prevented",
                )
                self._set_health(h)
                return h
            _ACTIVE_GLOBAL_ARBITER = self

        with self._lock:
            if self._pump_thread is not None and self._pump_thread.is_alive():
                return self.get_health()
            self._stop_event.clear()
            self._ready_event.clear()
            self._start_error = ""
            self._set_health(InputHookHealth(status=HookHealthStatus.STARTING))

            self._consumer_thread = threading.Thread(
                target=self._consumer_loop,
                name="sam-input-arbiter-consumer",
                daemon=True,
            )
            self._consumer_thread.start()

            self._pump_thread = threading.Thread(
                target=self._win32_pump_loop,
                name="sam-input-hook-pump",
                daemon=True,
            )
            self._pump_thread.start()

        if not self._ready_event.wait(timeout=max(0.5, float(timeout_sec))):
            self._start_error = "hook_thread_start_timeout"
            h = InputHookHealth(status=HookHealthStatus.FAILED, last_error=self._start_error)
            self._set_health(h)
            self.stop()
            return h

        return self.get_health()

    def stop(self) -> None:
        """Unhook WH_KEYBOARD_LL/WH_MOUSE_LL cleanly and stop worker threads."""
        global _ACTIVE_GLOBAL_ARBITER
        self._stop_event.set()
        self._queue_event.set()

        tid = 0
        with self._lock:
            tid = self._pump_tid

        if sys.platform == "win32" and tid:
            try:
                u32 = ctypes.WinDLL("user32", use_last_error=True)
                u32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
                u32.PostThreadMessageW.restype = wt.BOOL
                u32.PostThreadMessageW(tid, _WM_QUIT, 0, 0)
            except Exception:
                pass

        pump = self._pump_thread
        consumer = self._consumer_thread
        if pump is not None and pump is not threading.current_thread():
            pump.join(timeout=2.0)
        if consumer is not None and consumer is not threading.current_thread():
            consumer.join(timeout=1.5)

        with self._lock:
            self._pump_thread = None
            self._consumer_thread = None
            self._pump_tid = 0
            self._kb_proc_ref = None
            self._ms_proc_ref = None
            self._escape_queue.clear()
            self._critical_queue.clear()
            self._move_queue.clear()

        with _GLOBAL_HOOK_OWNER_LOCK:
            if _ACTIVE_GLOBAL_ARBITER is self:
                _ACTIVE_GLOBAL_ARBITER = None

        self._set_health(
            InputHookHealth(
                status=HookHealthStatus.DISABLED if not self._install_os_hooks else HookHealthStatus.STOPPED
            )
        )

    def submit_simulated_event(self, activity: InputActivity) -> None:
        """Deterministic test injection bypassing Win32 LL hook registration."""
        self._enqueue_nonblocking(activity)

    def _enqueue_nonblocking(self, activity: InputActivity) -> None:
        # Must remain lock-free/fast with bounded O(1) priority isolation:
        # mouse_move storms drop oldest move samples cleanly and NEVER displace
        # Escape kill-switch or physical takeover (click/wheel/key) events.
        if self._stop_event.is_set():
            return
        if activity.is_escape:
            if len(self._escape_queue) >= (self._escape_queue.maxlen or 16):
                self._escape_events_dropped += 1
                self._events_dropped += 1
            self._escape_queue.append(activity)
        elif activity.kind != InputActivityKind.MOUSE_MOVE:
            if len(self._critical_queue) >= (self._critical_queue.maxlen or 256):
                self._critical_events_dropped += 1
                self._events_dropped += 1
            self._critical_queue.append(activity)
        else:
            if len(self._move_queue) >= (self._move_queue.maxlen or 16):
                self._move_events_dropped += 1
                self._events_dropped += 1
            self._move_queue.append(activity)
        self._events_observed += 1
        self._queue_event.set()

    def _pop_next_priority_activity(self) -> Optional[InputActivity]:
        for q in (self._escape_queue, self._critical_queue, self._move_queue):
            try:
                return q.popleft()
            except IndexError:
                continue
        return None

    def _set_health(self, h: InputHookHealth) -> None:
        with self._lock:
            self._health = h
        if self._on_health_change is not None:
            try:
                self._on_health_change(h)
            except Exception as exc:
                logger.debug(f"[WindowsInputArbiter] Health callback warning: {exc}")

    def _consumer_loop(self) -> None:
        while not self._stop_event.is_set():
            self._queue_event.wait(timeout=0.5)
            # Clear before draining so an enqueue arriving during drain triggers next wake
            self._queue_event.clear()
            while not self._stop_event.is_set():
                item = self._pop_next_priority_activity()
                if item is None:
                    break
                if self._on_activity is not None:
                    try:
                        self._on_activity(item)
                    except Exception as exc:
                        logger.debug(f"[WindowsInputArbiter] Activity dispatch notice: {exc}")

    def _win32_pump_loop(self) -> None:  # pragma: no cover - OS Win32 message pump
        if sys.platform != "win32":
            self._ready_event.set()
            return
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentThreadId.argtypes = []
        k32.GetCurrentThreadId.restype = wt.DWORD
        k32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        k32.GetModuleHandleW.restype = ctypes.c_void_p
        u32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, ctypes.c_void_p, wt.DWORD]
        u32.SetWindowsHookExW.restype = ctypes.c_void_p
        u32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        u32.UnhookWindowsHookEx.restype = wt.BOOL
        u32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t]
        u32.CallNextHookEx.restype = ctypes.c_ssize_t
        u32.GetMessageW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.UINT, wt.UINT]
        u32.GetMessageW.restype = ctypes.c_int
        u32.PeekMessageW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.UINT, wt.UINT, wt.UINT]
        u32.PeekMessageW.restype = wt.BOOL
        u32.SetTimer.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
        u32.SetTimer.restype = ctypes.c_size_t
        u32.KillTimer.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        u32.KillTimer.restype = wt.BOOL
        u32.TranslateMessage.argtypes = [ctypes.c_void_p]
        u32.DispatchMessageW.argtypes = [ctypes.c_void_p]

        def _kb_proc(code: int, wparam: int, lparam: int) -> int:
            if code == _HC_ACTION and lparam:
                try:
                    kb = ctypes.cast(lparam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                    act, self._esc_held = interpret_keyboard_event(
                        wparam=int(wparam),
                        vk_code=int(kb.vkCode),
                        flags=int(kb.flags),
                        dw_extra_info=int(kb.dwExtraInfo),
                        monotonic_ts=time.monotonic(),
                        was_escape_held=self._esc_held,
                    )
                    self._last_pump_monotonic = time.monotonic()
                    if act is not None:
                        self._enqueue_nonblocking(act)
                except Exception:
                    pass
            return u32.CallNextHookEx(None, code, wparam, lparam)

        def _ms_proc(code: int, wparam: int, lparam: int) -> int:
            if code == _HC_ACTION and lparam:
                try:
                    ms = ctypes.cast(lparam, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                    px, py = (self._prev_mouse_xy if self._prev_mouse_xy else (None, None))
                    act = interpret_mouse_event(
                        wparam=int(wparam),
                        flags=int(ms.flags),
                        dw_extra_info=int(ms.dwExtraInfo),
                        x=int(ms.pt.x),
                        y=int(ms.pt.y),
                        prev_x=px,
                        prev_y=py,
                        monotonic_ts=time.monotonic(),
                    )
                    self._prev_mouse_xy = (int(ms.pt.x), int(ms.pt.y))
                    self._last_pump_monotonic = time.monotonic()
                    if act is not None:
                        self._enqueue_nonblocking(act)
                except Exception:
                    pass
            return u32.CallNextHookEx(None, code, wparam, lparam)

        self._kb_proc_ref = _HOOKPROC(_kb_proc)
        self._ms_proc_ref = _HOOKPROC(_ms_proc)

        h_mod = k32.GetModuleHandleW(None)
        kb_h = u32.SetWindowsHookExW(_WH_KEYBOARD_LL, self._kb_proc_ref, h_mod, 0)
        ms_h = u32.SetWindowsHookExW(_WH_MOUSE_LL, self._ms_proc_ref, h_mod, 0)

        if not kb_h or not ms_h:
            err_code = ctypes.get_last_error()
            if kb_h:
                try:
                    u32.UnhookWindowsHookEx(kb_h)
                except Exception:
                    pass
            if ms_h:
                try:
                    u32.UnhookWindowsHookEx(ms_h)
                except Exception:
                    pass
            self._set_health(
                InputHookHealth(
                    status=HookHealthStatus.FAILED,
                    keyboard_hook_installed=bool(kb_h),
                    mouse_hook_installed=bool(ms_h),
                    thread_alive=False,
                    last_error=f"SetWindowsHookExW_failed:{err_code}",
                )
            )
            self._ready_event.set()
            return

        with self._lock:
            self._kb_hook = int(kb_h)
            self._ms_hook = int(ms_h)
            self._pump_tid = int(k32.GetCurrentThreadId())
            self._last_pump_monotonic = time.monotonic()

        msg = wt.MSG()
        # Ensure thread message queue exists BEFORE signaling readiness or waiting on GetMessageW
        u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        timer_id = u32.SetTimer(None, 0, 50, None)

        self._set_health(
            InputHookHealth(
                status=HookHealthStatus.HEALTHY,
                keyboard_hook_installed=True,
                mouse_hook_installed=True,
                thread_alive=True,
                last_pump_monotonic=self._last_pump_monotonic,
            )
        )
        self._ready_event.set()

        msg_failed = False
        while not self._stop_event.is_set():
            res = u32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if res == 0:
                break
            if res == -1:
                msg_failed = True
                break
            self._last_pump_monotonic = time.monotonic()
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))

        if timer_id:
            try:
                u32.KillTimer(None, timer_id)
            except Exception:
                pass

        try:
            if kb_h:
                u32.UnhookWindowsHookEx(kb_h)
        except Exception:
            pass
        try:
            if ms_h:
                u32.UnhookWindowsHookEx(ms_h)
        except Exception:
            pass

        with self._lock:
            self._kb_hook = 0
            self._ms_hook = 0

        if msg_failed or not self._stop_event.is_set():
            # Unexpected message-pump exit triggers fail-safe suspension/stop
            self._set_health(
                InputHookHealth(
                    status=HookHealthStatus.FAILED,
                    keyboard_hook_installed=False,
                    mouse_hook_installed=False,
                    thread_alive=False,
                    last_pump_monotonic=self._last_pump_monotonic,
                    last_error="hook_message_loop_failed_or_exited",
                )
            )


__all__ = [
    "WindowsInputArbiter",
    "classify_event_origin",
    "interpret_keyboard_event",
    "interpret_mouse_event",
]
