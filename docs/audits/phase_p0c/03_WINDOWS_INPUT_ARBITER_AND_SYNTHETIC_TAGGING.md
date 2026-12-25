# Windows Input Arbiter & Synthetic Input Tagging

## 1. Non-Keylogging Windows Hook Architecture (`security/input_arbiter.py`)

`WindowsInputArbiter` observes physical user takeover and double-Escape emergency-stop gestures via Win32 `WH_KEYBOARD_LL` (13) and `WH_MOUSE_LL` (14) on Windows x64 without functioning as a keylogger:

1. **Separated Message Pump & Consumer Threads:**
   - Dedicated `sam-input-hook-pump` thread allocates thread-local Win32 `WinDLL("user32", use_last_error=True)` / `WinDLL("kernel32", use_last_error=True)` handles (preventing global `ctypes.windll` `argtypes` collisions with PyAutoGUI or UI libraries), calls `PeekMessageW` BEFORE signaling readiness so a Win32 message queue always exists before `start()` returns, installs `_kb_proc_ref` and `_ms_proc_ref`, arms a 50ms wake timer (`SetTimer`) alongside `PostThreadMessageW(tid, WM_QUIT, 0, 0)`, and runs `GetMessageW` with clean `0`/`-1` handling.
   - Hook callbacks (`_kb_proc`, `_ms_proc`) are **strictly non-blocking**: they extract ONLY sanitized fields into a bounded `collections.deque(maxlen=256)` (`_enqueue_nonblocking`), signal `_queue_event`, and immediately return `CallNextHookEx(...)` so ordinary user input is never swallowed or stalled.
   - Separate `sam-input-arbiter-consumer` daemon thread drains the bounded queue and invokes `SafetyController.on_input_activity` without ever executing LLMs, SQLite writes, or blocking locks inside the OS hook callback.

2. **Non-Keylogging Invariant:**
   - `interpret_keyboard_event(...)` inspects `vkCode == 0x1B` ONLY as a boolean `is_escape` check, tracks Escape key-down hold state for OS auto-repeat filtering (`was_escape_held`), and immediately discards the key identity.
   - `InputActivity` retains zero characters, zero scan/VK codes, zero clipboard bytes, and zero passwords.

3. **Duplicate Hook Prevention & Fail-Safe Health Handling:**
   - Process-wide `_GLOBAL_HOOK_OWNER_LOCK` / `_ACTIVE_GLOBAL_ARBITER` ensures isolated test/secondary `AppRuntime` instances never install duplicate global LL hooks (`status=DISABLED, last_error="duplicate_global_hook_prevented"`).
   - `stop()` unhooks both `WH_KEYBOARD_LL` and `WH_MOUSE_LL` deterministically via `UnhookWindowsHookEx`, kills the timer, joins pump/consumer threads, and clears `_ACTIVE_GLOBAL_ARBITER`.
   - Unexpected pump termination (`GetMessageW == -1` or premature thread death while enabled) transitions `HookHealthStatus` to `FAILED`. When `SafetyController.update_hook_health` detects hook loss while a foreground native GUI lease is active, it automatically triggers fail-safe emergency stop (`HOOK_FAILURE_FAIL_SAFE`).

## 2. SAM Synthetic Input Tagging (`execution/native_input.py`)

`TaggedNativeInputDispatcher` sends Win32 `SendInput` events marked with `dwExtraInfo = SAM_SYNTHETIC_INPUT_TAG` (`0x53414D01`):
- Before every key-down or mouse-down/move/scroll, `_assert_safe_to_dispatch()` queries `SafetyController.authorize_dispatch(is_foreground_gui=True, is_native_gui=True)` and raises `SafetyDispatchBlockedError` immediately if stopped, taken over, or hooks unavailable when required.
- `classify_event_origin(dw_extra_info, injected_flag)`:
  - `dw_extra_info == 0x53414D01` -> `InputOrigin.SAM_SYNTHETIC` (suppressed from user takeover; still NOT a security/capability bypass)
  - `injected_flag` or any other non-zero `dw_extra_info` -> `InputOrigin.FOREIGN_INJECTED` (conservatively triggers `USER_TAKEOVER` / `FOREIGN_INPUT_REVALIDATION` during active GUI execution)
  - `dw_extra_info == 0` and not injected -> `InputOrigin.USER_PHYSICAL`
- **Tracked Held Inputs Only:** `_held_vks` and `_held_mouse_buttons` record ONLY keys and mouse buttons pressed by SAM itself. `release_sam_held_inputs()` issues matching key-up / button-up events exclusively for SAM-held states (never forcibly alters user-held keys).

### Legacy Native Callers Migrated
All raw `user32.keybd_event(..., 0)` and interactive `pyautogui.*` callers across:
- `capabilities/desktop/mouse.py` (`MouseController`)
- `capabilities/desktop/keyboard.py` (`KeyboardController`)
- `capabilities/browser/drivers/deduplication.py` (`Ctrl+T`)
- `capabilities/browser/drivers/interaction_manager.py` (`press_key`, `Ctrl+V` / fallback text)
- `capabilities/browser/drivers/navigation_manager.py` (`Ctrl+L`, `Ctrl+V`, `Enter`)
- `capabilities/whatsapp/driver.py` (`Alt` unlock, search clicks, `Esc`, `Ctrl+A`, `Enter`, send click/typing) & `capabilities/whatsapp/sender.py` (`_press_enter`)
- `capabilities/spotify/controller.py` & `capabilities/spotify/shortcuts.py`
now dispatch through `execution/native_input.py`, tagging real OS events with `0x53414D01` while preserving mockability (`NonCallableMock` detection) for existing offline unit tests.

## 3. Verified vs. Manual Physical Distinction

- Automated tests (`tests/safety/test_windows_input_arbiter_and_security.py`) verify **real** Win32 `WH_KEYBOARD_LL` + `WH_MOUSE_LL` registration, clean teardown, duplicate-owner rejection, and **tagged `SendInput` struct construction (`dwExtraInfo == 0x53414D01`)** + simulated loop-suppression and hook failure fail-safes.
- **Physical keyboard/mouse OS keystroke injection** (pressing the physical Escape key twice on a live hardware keyboard while Chrome/Spotify automation is running) is intentionally **not simulated as a synthetic proof of physical hardware**; the manual acceptance checklist in Document 10 provides the step-by-step live operator test protocol.
