"""
Start Google Chrome in SAM-controlled CDP Mode.
scripts/start_chrome_cdp.py

Ensures Google Chrome is running with remote debugging enabled on port 9222
preserving the user's active profile.
"""

import sys
import os
import time
import argparse
import subprocess
import urllib.request
import json

# Add project root to sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from capabilities.browser.drivers.chrome_cdp_manager import (
    _find_chrome_exe,
    _discover_active_profile,
    _is_chrome_running,
    _probe_cdp,
    CDP_ENDPOINT,
)


def start_chrome_cdp(restart: bool = False, port: int = 9222) -> bool:
    endpoint = f"http://127.0.0.1:{port}"
    print(f"[BROWSER_CDP] checking endpoint={endpoint}")

    # 1. Check if CDP is already active
    targets = _probe_cdp(endpoint, timeout=1.0)
    if targets is not None:
        print(f"[BROWSER_CDP] Chrome is ALREADY running with CDP on {endpoint} ({len(targets)} targets).")
        return True

    # 2. Check if Chrome is running without CDP
    chrome_running = _is_chrome_running()
    if chrome_running:
        if not restart:
            print("\n[WARNING] Chrome is currently running without remote debugging enabled.")
            print("To start Chrome in SAM CDP mode:")
            print("  Option A: Close all existing Chrome windows, then run this script.")
            print("  Option B: Run with --restart to automatically close existing Chrome and relaunch with CDP:")
            print("            python scripts/start_chrome_cdp.py --restart\n")
            return False
        else:
            print("[BROWSER_CDP] Closing existing Chrome processes for CDP restart...")
            subprocess.run(["taskkill", "/F", "/IM", "chrome.exe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.0)

    # 3. Resolve Chrome executable
    chrome_exe = _find_chrome_exe()
    if not chrome_exe:
        print("[ERROR] Chrome executable not found. Set CHROME_PATH environment variable.")
        return False

    profile_dir = _discover_active_profile() or "Default"
    print(f"[BROWSER_CDP] Launching Chrome with CDP on port {port} (profile={profile_dir})...")

    from capabilities.browser.drivers.chrome_cdp_manager import _get_user_data_dir
    user_data_dir = os.getenv("CHROME_USER_DATA_DIR") or os.path.join(_get_user_data_dir(), "SAM_Profile")
    os.makedirs(user_data_dir, exist_ok=True)

    args = [
        chrome_exe,
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--no-default-browser-check",
    ]

    try:
        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creationflags)
    except Exception as exc:
        print(f"[ERROR] Failed to launch Chrome: {exc}")
        return False

    # 4. Wait for CDP endpoint to become ready
    deadline = time.monotonic() + 8.0
    print("[BROWSER_CDP] Waiting for CDP endpoint...")
    while time.monotonic() < deadline:
        targets = _probe_cdp(endpoint, timeout=0.5)
        if targets is not None:
            print(f"[BROWSER_CDP] connected successfully to {endpoint}!")
            return True
        time.sleep(0.4)

    print(f"[ERROR] Chrome launched but CDP not reachable on {endpoint} within 8s.")
    return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Start Google Chrome in SAM-controlled CDP mode.")
    parser.add_argument("--restart", "-r", action="store_true", help="Close existing Chrome if running without CDP")
    parser.add_argument("--port", "-p", type=int, default=9222, help="Remote debugging port (default 9222)")
    args = parser.parse_args()

    success = start_chrome_cdp(restart=args.restart, port=args.port)
    sys.exit(0 if success else 1)
