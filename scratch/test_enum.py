import ctypes
import win32gui
import win32process
import psutil

def ensure_desktop():
    try:
        u32 = ctypes.windll.user32
        hdesk = u32.OpenInputDesktop(0, False, 0x01FF)
        if hdesk:
            u32.SetThreadDesktop(hdesk)
    except Exception as e:
        print("ensure_desktop error:", e)

ensure_desktop()

hwnds = []
def cb(h, extra):
    try:
        extra.append(h)
    except Exception:
        pass
    return True

try:
    win32gui.EnumWindows(cb, hwnds)
except Exception as e:
    pass

print(f"Total hwnds: {len(hwnds)}")
for h in hwnds:
    try:
        cls = win32gui.GetClassName(h)
        if cls == "Chrome_WidgetWin_1":
            _, pid = win32process.GetWindowThreadProcessId(h)
            p = psutil.Process(pid)
            if p.name().lower() == "chrome.exe":
                vis = win32gui.IsWindowVisible(h)
                iconic = win32gui.IsIconic(h)
                title = win32gui.GetWindowText(h)
                print(f"Chrome HWND={h}, PID={pid}, VIS={vis}, ICONIC={iconic}, TITLE={title!r}")
    except Exception:
        pass
