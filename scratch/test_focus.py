import ctypes
import time
import win32gui
import win32process
import win32con
import win32api
import psutil

def ensure_desktop():
    try:
        u32 = ctypes.windll.user32
        hdesk = u32.OpenInputDesktop(0, False, 0x01FF)
        if hdesk:
            u32.SetThreadDesktop(hdesk)
    except Exception:
        pass

ensure_desktop()

def find_chrome_windows():
    hwnds = []
    def cb(h, extra):
        extra.append(h)
        return True
    try:
        win32gui.EnumWindows(cb, hwnds)
    except Exception:
        pass
    
    results = []
    for h in hwnds:
        try:
            if win32gui.GetClassName(h) == "Chrome_WidgetWin_1":
                _, pid = win32process.GetWindowThreadProcessId(h)
                p = psutil.Process(pid)
                if p.name().lower() == "chrome.exe":
                    results.append((h, win32gui.GetWindowText(h), win32gui.IsWindowVisible(h), win32gui.IsIconic(h)))
        except Exception:
            pass
    return results

wins = find_chrome_windows()
print("Chrome windows found:", len(wins))
for h, t, v, i in wins:
    print(f"HWND={h} title={t!r} vis={v} iconic={i}")

if wins:
    target_hwnd = wins[0][0]
    print(f"Testing focus on HWND {target_hwnd}...")
    if win32gui.IsIconic(target_hwnd):
        win32gui.ShowWindow(target_hwnd, win32con.SW_RESTORE)
    else:
        win32gui.ShowWindow(target_hwnd, win32con.SW_SHOW)
    
    u32 = ctypes.windll.user32
    u32.AllowSetForegroundWindow(-1)
    
    # Simulate ALT key to bypass foreground lock
    VK_MENU = 0x12
    KEYEVENTF_KEYUP = 0x0002
    u32.keybd_event(VK_MENU, 0, 0, 0)
    u32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)

    fore_hwnd = win32gui.GetForegroundWindow()
    if fore_hwnd != target_hwnd:
        fore_thread, _ = win32process.GetWindowThreadProcessId(fore_hwnd)
        app_thread = win32api.GetCurrentThreadId()
        try:
            win32process.AttachThreadInput(fore_thread, app_thread, True)
            win32gui.SetForegroundWindow(target_hwnd)
            win32gui.BringWindowToTop(target_hwnd)
            win32process.AttachThreadInput(fore_thread, app_thread, False)
        except Exception as e:
            print("AttachThreadInput failed:", e)
            win32gui.SetForegroundWindow(target_hwnd)
    else:
        win32gui.SetForegroundWindow(target_hwnd)
    
    time.sleep(0.3)
    new_fore = win32gui.GetForegroundWindow()
    print(f"Target HWND: {target_hwnd}, New FG HWND: {new_fore}, Focused: {new_fore == target_hwnd}")

