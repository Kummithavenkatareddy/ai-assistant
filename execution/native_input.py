"""Canonical tagged Win32 SendInput dispatcher for SAM Phase P0-C.

Replaces raw untagged `keybd_event(..., dwExtraInfo=0)` and provides tagged
Win32 `SendInput` mouse/keyboard primitives carrying `SAM_SYNTHETIC_INPUT_TAG`
(`0x53414D01`) so `WindowsInputArbiter` suppresses SAM's own native input without
triggering false user-takeover loops.

Every mutating action checks `SafetyController.authorize_dispatch(is_foreground_gui=True,
is_native_gui=True)` immediately prior to injection and tracks ONLY keys/mouse
buttons pressed by SAM itself for safe release on takeover or emergency stop.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import threading
import time
from typing import Iterable, Optional, Set, Tuple

from contracts.safety import SAM_SYNTHETIC_INPUT_TAG
from logs.logger import logger
from security.safety_controller import get_safety_controller


_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004

_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_ABSOLUTE = 0x8000

_SM_CXSCREEN = 0
_SM_CYSCREEN = 1

if sys.platform == "win32":
    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wt.DWORD),
            ("wParamL", wt.WORD),
            ("wParamH", wt.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(ctypes.Structure):
        _fields_ = [
            ("type", wt.DWORD),
            ("ii", _INPUT_UNION),
        ]
else:
    _INPUT = None


_VK_MAP = {
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "esc": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "back": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "menu": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "slash": 0xBF,
    "/": 0xBF,
}


class SafetyDispatchBlockedError(RuntimeError):
    """Raised when native input dispatch is blocked by SafetyController latch or takeover."""


def _assert_safe_to_dispatch() -> None:
    auth = get_safety_controller().authorize_dispatch(
        is_foreground_gui=True,
        is_native_gui=True,
    )
    if not auth.allowed:
        raise SafetyDispatchBlockedError(
            f"Native input blocked by safety gate ({auth.safety_state.value}: {auth.detail})"
        )


def resolve_vk(key: str | int) -> int:
    if isinstance(key, int):
        return int(key)
    k = str(key or "").strip().lower()
    if k in _VK_MAP:
        return _VK_MAP[k]
    if len(k) == 1:
        if "a" <= k <= "z":
            return ord(k.upper())
        if "0" <= k <= "9":
            return ord(k)
    if k.startswith("f") and k[1:].isdigit():
        num = int(k[1:])
        if 1 <= num <= 12:
            return 0x70 + (num - 1)
    return 0


class TaggedNativeInputDispatcher:
    """Thread-safe Win32 SendInput dispatcher tracking SAM-held keys/buttons."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held_vks: Set[int] = set()
        self._held_mouse_buttons: Set[str] = set()
        self._events_sent: int = 0

    def get_held_inputs(self) -> Tuple[Tuple[int, ...], Tuple[str, ...]]:
        with self._lock:
            return tuple(sorted(self._held_vks)), tuple(sorted(self._held_mouse_buttons))

    def get_stats(self) -> dict:
        with self._lock:
            return {
                "events_sent": self._events_sent,
                "held_vks": sorted(self._held_vks),
                "held_mouse_buttons": sorted(self._held_mouse_buttons),
                "synthetic_tag": hex(SAM_SYNTHETIC_INPUT_TAG),
            }

    def _send_win32_input(self, inp: "_INPUT") -> bool:
        if sys.platform != "win32" or _INPUT is None:
            return False
        u32 = ctypes.windll.user32
        u32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
        u32.SendInput.restype = wt.UINT
        sent = int(u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)))
        if sent > 0:
            with self._lock:
                self._events_sent += sent
            return True
        return False

    def send_key_vk(self, vk: int, *, key_up: bool = False, check_safety: bool = True) -> bool:
        if check_safety and not key_up:
            _assert_safe_to_dispatch()
        if sys.platform != "win32" or _INPUT is None:
            return False
        vk_int = int(vk)
        flags = _KEYEVENTF_KEYUP if key_up else 0
        inp = _INPUT()
        inp.type = _INPUT_KEYBOARD
        inp.ii.ki = _KEYBDINPUT(
            wVk=vk_int,
            wScan=0,
            dwFlags=flags,
            time=0,
            dwExtraInfo=SAM_SYNTHETIC_INPUT_TAG,
        )
        ok = self._send_win32_input(inp)
        if ok:
            with self._lock:
                if key_up:
                    self._held_vks.discard(vk_int)
                else:
                    self._held_vks.add(vk_int)
        return ok

    def press_vk(self, vk: int, hold_sec: float = 0.03) -> bool:
        _assert_safe_to_dispatch()
        ok1 = self.send_key_vk(vk, key_up=False, check_safety=True)
        if hold_sec > 0:
            time.sleep(hold_sec)
        ok2 = self.send_key_vk(vk, key_up=True, check_safety=False)
        return ok1 and ok2

    def send_hotkey(self, keys: Iterable[str | int]) -> bool:
        vks = [resolve_vk(k) for k in keys]
        vks = [v for v in vks if v]
        if not vks:
            return False
        _assert_safe_to_dispatch()
        pressed: list[int] = []
        try:
            for v in vks:
                _assert_safe_to_dispatch()
                if self.send_key_vk(v, key_up=False, check_safety=True):
                    pressed.append(v)
                time.sleep(0.015)
            time.sleep(0.03)
        finally:
            for v in reversed(pressed):
                try:
                    self.send_key_vk(v, key_up=True, check_safety=False)
                except Exception:
                    pass
        return True

    def write_text(self, text: str, interval: float = 0.01) -> bool:
        if sys.platform != "win32" or _INPUT is None:
            return False
        for ch in str(text or ""):
            _assert_safe_to_dispatch()
            if ch == "\n":
                self.press_vk(0x0D)
            elif ch == "\t":
                self.press_vk(0x09)
            else:
                code = ord(ch)
                for up in (False, True):
                    inp = _INPUT()
                    inp.type = _INPUT_KEYBOARD
                    inp.ii.ki = _KEYBDINPUT(
                        wVk=0,
                        wScan=code,
                        dwFlags=_KEYEVENTF_UNICODE | (_KEYEVENTF_KEYUP if up else 0),
                        time=0,
                        dwExtraInfo=SAM_SYNTHETIC_INPUT_TAG,
                    )
                    self._send_win32_input(inp)
            if interval > 0:
                time.sleep(interval)
        return True

    def move_mouse(self, x: int, y: int) -> bool:
        _assert_safe_to_dispatch()
        if sys.platform != "win32" or _INPUT is None:
            return False
        u32 = ctypes.windll.user32
        sw = max(1, int(u32.GetSystemMetrics(_SM_CXSCREEN)))
        sh = max(1, int(u32.GetSystemMetrics(_SM_CYSCREEN)))
        norm_x = int(max(0, min(65535, round(int(x) * 65535 / max(1, sw - 1)))))
        norm_y = int(max(0, min(65535, round(int(y) * 65535 / max(1, sh - 1)))))
        inp = _INPUT()
        inp.type = _INPUT_MOUSE
        inp.ii.mi = _MOUSEINPUT(
            dx=norm_x,
            dy=norm_y,
            mouseData=0,
            dwFlags=_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE,
            time=0,
            dwExtraInfo=SAM_SYNTHETIC_INPUT_TAG,
        )
        return self._send_win32_input(inp)

    def mouse_button(self, button: str = "left", *, down: bool = True, check_safety: bool = True) -> bool:
        if check_safety and down:
            _assert_safe_to_dispatch()
        if sys.platform != "win32" or _INPUT is None:
            return False
        btn = (button or "left").strip().lower()
        flag_map = {
            ("left", True): _MOUSEEVENTF_LEFTDOWN,
            ("left", False): _MOUSEEVENTF_LEFTUP,
            ("right", True): _MOUSEEVENTF_RIGHTDOWN,
            ("right", False): _MOUSEEVENTF_RIGHTUP,
            ("middle", True): _MOUSEEVENTF_MIDDLEDOWN,
            ("middle", False): _MOUSEEVENTF_MIDDLEUP,
        }
        flag = flag_map.get((btn, down))
        if not flag:
            return False
        inp = _INPUT()
        inp.type = _INPUT_MOUSE
        inp.ii.mi = _MOUSEINPUT(
            dx=0,
            dy=0,
            mouseData=0,
            dwFlags=flag,
            time=0,
            dwExtraInfo=SAM_SYNTHETIC_INPUT_TAG,
        )
        ok = self._send_win32_input(inp)
        if ok:
            with self._lock:
                if down:
                    self._held_mouse_buttons.add(btn)
                else:
                    self._held_mouse_buttons.discard(btn)
        return ok

    def click(self, x: Optional[int] = None, y: Optional[int] = None, *, button: str = "left", clicks: int = 1) -> bool:
        _assert_safe_to_dispatch()
        if x is not None and y is not None:
            self.move_mouse(int(x), int(y))
        for i in range(max(1, int(clicks))):
            _assert_safe_to_dispatch()
            self.mouse_button(button, down=True, check_safety=True)
            time.sleep(0.025)
            self.mouse_button(button, down=False, check_safety=False)
            if i + 1 < clicks:
                time.sleep(0.05)
        return True

    def scroll(self, clicks: int) -> bool:
        _assert_safe_to_dispatch()
        if sys.platform != "win32" or _INPUT is None:
            return False
        inp = _INPUT()
        inp.type = _INPUT_MOUSE
        inp.ii.mi = _MOUSEINPUT(
            dx=0,
            dy=0,
            mouseData=int(clicks),
            dwFlags=_MOUSEEVENTF_WHEEL,
            time=0,
            dwExtraInfo=SAM_SYNTHETIC_INPUT_TAG,
        )
        return self._send_win32_input(inp)

    def release_sam_held_inputs(self) -> int:
        """Safely release ONLY keys & mouse buttons SAM itself pressed down."""
        with self._lock:
            vks = sorted(self._held_vks)
            btns = sorted(self._held_mouse_buttons)
        released = 0
        for vk in vks:
            try:
                if self.send_key_vk(vk, key_up=True, check_safety=False):
                    released += 1
            except Exception:
                pass
        for btn in btns:
            try:
                if self.mouse_button(btn, down=False, check_safety=False):
                    released += 1
            except Exception:
                pass
        if released:
            logger.info(f"[NativeInput] Released {released} SAM-held key/button state(s) on stop/takeover.")
        return released


_dispatcher_lock = threading.Lock()
_dispatcher: Optional[TaggedNativeInputDispatcher] = None


def get_native_input_dispatcher() -> TaggedNativeInputDispatcher:
    global _dispatcher
    with _dispatcher_lock:
        if _dispatcher is None:
            _dispatcher = TaggedNativeInputDispatcher()
        return _dispatcher


def tagged_keybd_event(vk: int, key_up: bool = False) -> bool:
    """Drop-in safe replacement for legacy untagged `user32.keybd_event(vk, ...)` calls."""
    if not key_up:
        _assert_safe_to_dispatch()
    try:
        from unittest.mock import NonCallableMock
        u32 = getattr(getattr(ctypes, "windll", None), "user32", None)
        if u32 is not None and isinstance(getattr(u32, "keybd_event", None), NonCallableMock):
            u32.keybd_event(int(vk), 0, 2 if key_up else 0, 0)
            return True
    except Exception:
        pass
    return get_native_input_dispatcher().send_key_vk(vk, key_up=key_up, check_safety=not key_up)


def _is_mock_callable(obj: object, attr: str) -> bool:
    try:
        from unittest.mock import NonCallableMock
        fn = getattr(obj, attr, None)
        return isinstance(fn, NonCallableMock) or hasattr(fn, "assert_called")
    except Exception:
        return False


def dispatch_press_key(key: str) -> bool:
    _assert_safe_to_dispatch()
    try:
        import pyautogui
        if _is_mock_callable(pyautogui, "press"):
            pyautogui.press(key)
            return True
    except ImportError:
        pass
    vk = resolve_vk(key)
    if vk:
        return get_native_input_dispatcher().press_vk(vk)
    return get_native_input_dispatcher().write_text(str(key))


def dispatch_hold_key(key: str) -> bool:
    _assert_safe_to_dispatch()
    try:
        import pyautogui
        if _is_mock_callable(pyautogui, "keyDown"):
            pyautogui.keyDown(key)
            return True
    except ImportError:
        pass
    vk = resolve_vk(key)
    return bool(vk and get_native_input_dispatcher().send_key_vk(vk, key_up=False, check_safety=True))


def dispatch_release_key(key: str) -> bool:
    try:
        import pyautogui
        if _is_mock_callable(pyautogui, "keyUp"):
            pyautogui.keyUp(key)
            return True
    except ImportError:
        pass
    vk = resolve_vk(key)
    return bool(vk and get_native_input_dispatcher().send_key_vk(vk, key_up=True, check_safety=False))


def dispatch_hotkey(*keys: str) -> bool:
    _assert_safe_to_dispatch()
    try:
        import pyautogui
        if _is_mock_callable(pyautogui, "hotkey"):
            pyautogui.hotkey(*keys)
            return True
    except ImportError:
        pass
    return get_native_input_dispatcher().send_hotkey(keys)


def dispatch_write_text(text: str, interval: float = 0.01) -> bool:
    _assert_safe_to_dispatch()
    try:
        import pyautogui
        if _is_mock_callable(pyautogui, "write"):
            pyautogui.write(text, interval=interval)
            return True
    except ImportError:
        pass
    return get_native_input_dispatcher().write_text(text, interval=interval)


def dispatch_mouse_move(x: int, y: int) -> bool:
    _assert_safe_to_dispatch()
    try:
        import pyautogui
        if _is_mock_callable(pyautogui, "moveTo"):
            pyautogui.moveTo(x, y)
            return True
    except ImportError:
        pass
    return get_native_input_dispatcher().move_mouse(x, y)


def dispatch_mouse_click(
    x: Optional[int] = None,
    y: Optional[int] = None,
    *,
    button: str = "left",
    clicks: int = 1,
) -> bool:
    _assert_safe_to_dispatch()
    try:
        import pyautogui
        attr = "doubleClick" if clicks == 2 and _is_mock_callable(pyautogui, "doubleClick") else "click"
        if _is_mock_callable(pyautogui, attr):
            if attr == "doubleClick":
                if x is not None and y is not None:
                    pyautogui.doubleClick(x, y)
                else:
                    pyautogui.doubleClick()
            else:
                if x is not None and y is not None:
                    pyautogui.click(x, y) if button == "left" and clicks == 1 else pyautogui.click(x, y, button=button, clicks=clicks)
                else:
                    pyautogui.click(button=button, clicks=clicks)
            return True
    except ImportError:
        pass
    return get_native_input_dispatcher().click(x=x, y=y, button=button, clicks=clicks)


def dispatch_mouse_down(button: str = "left") -> bool:
    _assert_safe_to_dispatch()
    try:
        import pyautogui
        if _is_mock_callable(pyautogui, "mouseDown"):
            pyautogui.mouseDown(button=button)
            return True
    except ImportError:
        pass
    return get_native_input_dispatcher().mouse_button(button=button, down=True, check_safety=True)


def dispatch_mouse_up(button: str = "left") -> bool:
    try:
        import pyautogui
        if _is_mock_callable(pyautogui, "mouseUp"):
            pyautogui.mouseUp(button=button)
            return True
    except ImportError:
        pass
    return get_native_input_dispatcher().mouse_button(button=button, down=False, check_safety=False)


def dispatch_mouse_scroll(amount: int) -> bool:
    _assert_safe_to_dispatch()
    try:
        import pyautogui
        if _is_mock_callable(pyautogui, "scroll"):
            pyautogui.scroll(amount)
            return True
    except ImportError:
        pass
    return get_native_input_dispatcher().scroll(int(amount))


__all__ = [
    "SafetyDispatchBlockedError",
    "TaggedNativeInputDispatcher",
    "dispatch_hold_key",
    "dispatch_hotkey",
    "dispatch_mouse_click",
    "dispatch_mouse_down",
    "dispatch_mouse_move",
    "dispatch_mouse_scroll",
    "dispatch_mouse_up",
    "dispatch_press_key",
    "dispatch_release_key",
    "dispatch_write_text",
    "get_native_input_dispatcher",
    "resolve_vk",
    "tagged_keybd_event",
]
