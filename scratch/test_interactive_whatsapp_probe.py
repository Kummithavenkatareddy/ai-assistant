import os
import sys
import ctypes
import psutil
import win32gui
import win32process
import win32con

def main():
    print("=" * 60)
    print("TASK 7: REAL INTERACTIVE WHATSAPP AUDIT")
    print("=" * 60)

    # 1. Process and session inspection
    current_pid = os.getpid()
    print(f"Current Process PID: {current_pid}")

    wa_processes = []
    for proc in psutil.process_iter(['pid', 'name']):
        try:
            if 'whatsapp' in proc.info['name'].lower():
                wa_processes.append(proc.info)
        except Exception:
            pass

    print(f"Running WhatsApp processes found: {len(wa_processes)}")
    for p in wa_processes:
        print(f"  PID: {p['pid']} | Name: {p['name']}")

    if not wa_processes:
        print("RESULT: WhatsApp.exe is NOT running on this machine.")
        return

    # 2. Window (HWND) Discovery
    matching_hwnds = []
    def enum_cb(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            for p in wa_processes:
                if pid == p['pid']:
                    matching_hwnds.append((hwnd, title, pid))
        return True

    win32gui.EnumWindows(enum_cb, None)
    print(f"\nDiscovered WhatsApp visible top-level windows: {len(matching_hwnds)}")
    for h, title, pid in matching_hwnds:
        print(f"  HWND: {h} | Title: {title!r} | PID: {pid}")

    if not matching_hwnds:
        print("\nChecking all (including invisible/minimized) WhatsApp HWNDs...")
        def enum_all_cb(hwnd, _):
            title = win32gui.GetWindowText(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            for p in wa_processes:
                if pid == p['pid']:
                    matching_hwnds.append((hwnd, title, pid, win32gui.IsWindowVisible(hwnd)))
            return True
        win32gui.EnumWindows(enum_all_cb, None)
        print(f"Found {len(matching_hwnds)} total HWNDs:")
        for item in matching_hwnds:
            print(f"  HWND: {item[0]} | Title: {item[1]!r} | Visible: {item[3]}")

    # 3. Test foregrounding
    if matching_hwnds:
        target_hwnd = matching_hwnds[0][0]
        print(f"\nAttempting SetForegroundWindow on HWND {target_hwnd}...")
        fg_before = win32gui.GetForegroundWindow()
        print(f"Foreground window before: {fg_before} ({win32gui.GetWindowText(fg_before)!r})")

        win32gui.ShowWindow(target_hwnd, win32con.SW_RESTORE)
        res = win32gui.SetForegroundWindow(target_hwnd)
        fg_after = win32gui.GetForegroundWindow()
        print(f"SetForegroundWindow return value: {res}")
        print(f"Foreground window after: {fg_after} ({win32gui.GetWindowText(fg_after)!r})")
        is_foreground = (fg_after == target_hwnd)
        print(f"Foreground activation success: {is_foreground}")

        # 4. UI Automation Inspection
        print("\nAttempting UI Automation tree discovery...")
        try:
            from pywinauto import Desktop
            app_uia = Desktop(backend="uia").window(handle=target_hwnd)
            print(f"UIA Window Class: {app_uia.element_info.class_name}")
            print(f"UIA Window ControlType: {app_uia.element_info.control_type}")
            children = app_uia.children()
            print(f"UIA Direct Children count: {len(children)}")
            for idx, c in enumerate(children[:5]):
                print(f"  Child {idx}: Name={c.element_info.name!r} | Type={c.element_info.control_type}")
        except Exception as uia_exc:
            print(f"UIA Inspection failed: {uia_exc}")

if __name__ == "__main__":
    main()
