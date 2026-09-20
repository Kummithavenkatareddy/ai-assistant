import win32gui
import win32process
import psutil

chrome_pids = {p.pid for p in psutil.process_iter(['name']) if p.info['name'] == 'chrome.exe'}
wins = []

def cb(h, extra):
    try:
        t = win32gui.GetWindowText(h)
        c = win32gui.GetClassName(h)
        _, pid = win32process.GetWindowThreadProcessId(h)
        wins.append((h, t, c, pid))
    except Exception as e:
        print("Error in cb:", e)
    return True

import ctypes
from ctypes import wintypes

def enum_windows_ctypes():
    results = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    
    def worker(hwnd, lParam):
        try:
            length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
            buff = ctypes.create_unicode_buffer(length + 1)
            ctypes.windll.user32.GetWindowTextW(hwnd, buff, length + 1)
            
            cls_buff = ctypes.create_unicode_buffer(256)
            ctypes.windll.user32.GetClassNameW(hwnd, cls_buff, 256)
            
            pid = wintypes.DWORD()
            ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            
            vis = bool(ctypes.windll.user32.IsWindowVisible(hwnd))
            results.append((hwnd, buff.value, cls_buff.value, pid.value, vis))
        except Exception as e:
            pass
        return True

    cb = WNDENUMPROC(worker)
    ctypes.windll.user32.EnumWindows(cb, 0)
    return results


all_wins = enum_windows_ctypes()
print(f"Total windows found: {len(all_wins)}")
for h, t, c, pid, vis in all_wins:
    if pid in chrome_pids:
        print(f"HWND={h} PID={pid} VIS={vis} TITLE={t!r} CLASS={c!r}")

