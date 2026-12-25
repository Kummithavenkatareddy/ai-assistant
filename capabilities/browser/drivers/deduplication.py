"""
Browser Window and Tab Deduplication for Sam V2.
Migrated to execution/drivers/browser/deduplication.py during Phase E10.

Inspects CDP tabs and Win32 Chrome_WidgetWin_1 windows to prevent duplicate browser spawns.
"""

from __future__ import annotations

import os
import json
import time
import ctypes
import urllib.request
import urllib.parse
from typing import Dict, Any, List, Optional
from logs.logger import logger

try:
    import win32gui
    import win32con
    HAS_WIN32GUI = True
except ImportError:
    HAS_WIN32GUI = False
    win32gui = None
    win32con = None


CDP_ENDPOINT = os.getenv("CHROME_CDP_URL", "")


def _resolve_active_cdp_endpoints() -> list:
    """Returns authoritative managed/configured CDP endpoints without hardcoded localhost:9222 spam."""
    endpoints = []
    explicit_env = os.getenv("CHROME_CDP_URL", "").strip()
    if explicit_env:
        endpoints.append(explicit_env.rstrip("/"))
    try:
        from capabilities.browser.drivers.browser_lifecycle import BrowserLifecycleManager
        mgr = BrowserLifecycleManager.get_instance()
        for inst in mgr.list_managed_instances():
            ep = str(getattr(inst, "cdp_endpoint", "") or "").strip().rstrip("/")
            if ep and ep not in endpoints:
                endpoints.append(ep)
    except Exception:
        pass
    try:
        from capabilities.browser.drivers.controller import BrowserController
        ctrl = BrowserController.get()
        ctrl_ep = str(getattr(ctrl, "_cdp_url", "") or "").strip().rstrip("/")
        if ctrl_ep and ctrl_ep not in endpoints:
            endpoints.append(ctrl_ep)
    except Exception:
        pass
    return endpoints


def find_existing_browser_target(target_domain: str) -> Dict[str, Any]:
    """
    Locates existing Chrome browser windows and tabs for deduplication.
    Inspects:
    a. Win32 EnumWindows for windows with class 'Chrome_WidgetWin_1'
    b. Active tab URLs and profile identities from window titles
    c. Active CDP tabs on http://localhost:9222/json if available

    Returns:
        dict: {
            "found": bool,
            "hwnd": int,
            "tab_url": str,
            "is_target_domain": bool,
            "is_cdp_active": bool,
            "profile": str,
            "target_tab_id": Optional[str]
        }
    """
    domain_clean = target_domain.lower().strip()
    if "://" in domain_clean:
        domain_clean = domain_clean.split("://")[1].split("/")[0]
    if domain_clean.startswith("www."):
        domain_clean = domain_clean[4:]

    result: Dict[str, Any] = {
        "found": False,
        "hwnd": 0,
        "tab_url": "",
        "is_target_domain": False,
        "is_cdp_active": False,
        "profile": "Default",
        "target_tab_id": None
    }

    # 1. Inspect authoritative active CDP endpoints (no hardcoded 9222 polling when unused)
    for endpoint in _resolve_active_cdp_endpoints():
        try:
            req = urllib.request.Request(f"{endpoint}/json", headers={"User-Agent": "sam-Assistant"})
            with urllib.request.urlopen(req, timeout=0.6) as resp:
                if resp.status == 200:
                    cdp_tabs = json.loads(resp.read().decode("utf-8"))
                    result["is_cdp_active"] = True
                    for tab in cdp_tabs:
                        if tab.get("type") == "page":
                            url = tab.get("url", "").lower()
                            title = tab.get("title", "").lower()
                            if domain_clean and (domain_clean in url or domain_clean in title):
                                result["found"] = True
                                result["is_target_domain"] = True
                                result["tab_url"] = tab.get("url", "")
                                result["target_tab_id"] = tab.get("id")
                                logger.info(f"[BrowserTarget] Found matching CDP tab for '{target_domain}': url='{url}' id='{tab.get('id')}'")
                                break
            if result["found"]:
                break
        except Exception as exc:
            logger.debug(f"[BrowserTarget] CDP query non-responsive for {endpoint}: {exc}")

    # 2. Inspect Win32 Chrome_WidgetWin_1 windows
    chrome_windows = []

    def enum_cb(hwnd, extra):
        try:
            if HAS_WIN32GUI:
                cls_name = win32gui.GetClassName(hwnd)
                title = win32gui.GetWindowText(hwnd)
                is_vis = win32gui.IsWindowVisible(hwnd)
            else:
                user32 = ctypes.windll.user32
                buff_cls = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, buff_cls, 256)
                cls_name = buff_cls.value

                length = user32.GetWindowTextLengthW(hwnd)
                buff_title = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buff_title, length + 1)
                title = buff_title.value
                is_vis = user32.IsWindowVisible(hwnd)

            if cls_name == "Chrome_WidgetWin_1" and is_vis and title:
                chrome_windows.append((hwnd, title))
        except Exception:
            pass
        return True

    if HAS_WIN32GUI:
        try:
            win32gui.EnumWindows(enum_cb, None)
        except Exception:
            pass
    else:
        try:
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            ctypes.windll.user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
        except Exception:
            pass

    if chrome_windows:
        result["found"] = True
        for hwnd, title in chrome_windows:
            title_lower = title.lower()
            if domain_clean and (domain_clean in title_lower or ("youtube" in domain_clean and "youtube" in title_lower)):
                result["hwnd"] = hwnd
                result["is_target_domain"] = True
                result["tab_url"] = title

                # Parse profile identity from title if present
                if "profile" in title_lower:
                    try:
                        for p in title.split("-"):
                            if "profile" in p.lower():
                                result["profile"] = p.strip()
                    except Exception:
                        pass
                logger.info(f"[BrowserTarget] Located matching Chrome window (hwnd={hwnd}, title='{title}')")
                break

        if not result["hwnd"] and chrome_windows:
            result["hwnd"] = chrome_windows[0][0]
            result["tab_url"] = chrome_windows[0][1]

    return result


def focus_window_win32(hwnd: int) -> bool:
    """Brings Chrome window to focus via win32gui/ctypes SetForegroundWindow."""
    if not hwnd:
        return False
    try:
        if HAS_WIN32GUI:
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE if win32con else 9)
            win32gui.SetForegroundWindow(hwnd)
            return True
        else:
            user32 = ctypes.windll.user32
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            return True
    except Exception as exc:
        logger.warning(f"[BrowserTarget] Failed to focus hwnd={hwnd}: {exc}")
        return False


def activate_cdp_tab(tab_id: str) -> bool:
    """Activates tab via CDP HTTP endpoint."""
    if not tab_id:
        return False
    try:
        url = f"{CDP_ENDPOINT}/json/activate/{tab_id}"
        req = urllib.request.Request(url, headers={"User-Agent": "sam-Assistant"})
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            return resp.status == 200
    except Exception as exc:
        logger.warning(f"[BrowserTarget] Failed to activate CDP tab {tab_id}: {exc}")
        return False


def open_or_deduplicate_browser_target(target_url_or_domain: str) -> Dict[str, Any]:
    """
    Deduplicates browser tab/window before launching a new browser process:
    a. If a Chrome window with the target domain is open -> Focus via ShowWindow / SetForegroundWindow.
    b. If window exists but tab is not active -> Switch to tab via CDP or keyboard navigation.
    c. If domain is not currently open -> Open new tab (Ctrl + T) in existing profile.
    d. Avoids launching a fresh chrome.exe process unless zero Chrome processes exist.
    """
    domain = target_url_or_domain.lower().strip()
    target_info = find_existing_browser_target(domain)

    # a. Target domain window is already open & active
    if target_info["found"] and target_info["is_target_domain"]:
        logger.info(f"[BrowserDeduplication] Target domain '{domain}' already open. Reusing existing window.")
        if target_info["hwnd"]:
            focus_window_win32(target_info["hwnd"])
        if target_info["is_cdp_active"] and target_info["target_tab_id"]:
            activate_cdp_tab(target_info["target_tab_id"])
        return {
            "action_taken": "focused_existing_tab",
            "new_process_spawned": False,
            "target_info": target_info
        }

    # b. Chrome window exists, but target domain is not open in current active tab
    if target_info["found"]:
        logger.info(f"[BrowserDeduplication] Existing Chrome window found. Opening new tab for '{domain}'.")
        if target_info["hwnd"]:
            focus_window_win32(target_info["hwnd"])

        # Send Ctrl+T or open via CDP
        if target_info["is_cdp_active"]:
            try:
                full_url = domain if domain.startswith("http") else f"https://{domain}"
                url_encoded = urllib.parse.quote(full_url)
                req = urllib.request.Request(f"{CDP_ENDPOINT}/json/new?{url_encoded}")
                with urllib.request.urlopen(req, timeout=1.0) as resp:
                    if resp.status == 200:
                        logger.info(f"[BrowserDeduplication] Opened new tab via CDP for '{full_url}'.")
                        return {
                            "action_taken": "opened_new_tab_cdp",
                            "new_process_spawned": False,
                            "target_info": target_info
                        }
            except Exception as exc:
                logger.warning(f"[BrowserDeduplication] CDP new tab request failed: {exc}")

        # Send Ctrl+T keypress via tagged SendInput (win32)
        try:
            from execution.native_input import tagged_keybd_event
            VK_CONTROL = 0x11
            VK_T = 0x54
            tagged_keybd_event(VK_CONTROL, key_up=False)
            tagged_keybd_event(VK_T, key_up=False)
            time.sleep(0.05)
            tagged_keybd_event(VK_T, key_up=True)
            tagged_keybd_event(VK_CONTROL, key_up=True)
        except Exception:
            pass

        return {
            "action_taken": "opened_new_tab_shortcut",
            "new_process_spawned": False,
            "target_info": target_info
        }

    # c. Zero Chrome processes exist -> Fresh launch required
    logger.info(f"[BrowserDeduplication] Zero Chrome windows found. Spawning new process for '{domain}'.")
    return {
        "action_taken": "spawn_new_process",
        "new_process_spawned": True,
        "target_info": target_info
    }


__all__ = [
    "find_existing_browser_target",
    "focus_window_win32",
    "activate_cdp_tab",
    "open_or_deduplicate_browser_target",
]
