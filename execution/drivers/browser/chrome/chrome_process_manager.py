"""
Chrome process manager.
Handles deterministic detection, path discovery, and launching of Google Chrome processes.
"""

from __future__ import annotations

import os
import time
import winreg
import subprocess
from typing import Optional, List, Set
from logs.logger import logger

try:
    import psutil
    HAS_PSUTIL = True
except ImportError:
    HAS_PSUTIL = False


class ChromeProcessManager:
    """Manages Chrome process detection, executable resolution, and launching."""

    DEFAULT_CANDIDATE_PATHS = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]

    def __init__(self) -> None:
        self._cached_path: Optional[str] = None

    def is_chrome_running(self) -> bool:
        """Returns True if at least one chrome.exe process is currently running."""
        return len(self.get_chrome_pids()) > 0

    def get_chrome_pids(self) -> Set[int]:
        """Returns the set of active PIDs belonging to chrome.exe."""
        pids: Set[int] = set()
        if HAS_PSUTIL:
            try:
                for proc in psutil.process_iter(['pid', 'name']):
                    try:
                        name = proc.info.get('name') or ""
                        if name.lower() == 'chrome.exe':
                            pids.add(proc.info['pid'])
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
            except Exception as exc:
                logger.debug(f"[ChromeProcessManager] psutil iteration warning: {exc}")
        else:
            try:
                from execution.drivers.desktop.app_actions import find_pids_by_name
                found = find_pids_by_name("chrome.exe")
                pids = set(found)
            except Exception:
                pass
        return pids

    def find_chrome_executable(self) -> Optional[str]:
        """
        Locates the Chrome executable via:
        1. Environment variable CHROME_PATH
        2. Cached discovered path
        3. Windows Registry App Paths
        4. Standard filesystem candidate locations
        """
        if self._cached_path and os.path.isfile(self._cached_path):
            return self._cached_path

        env_path = os.getenv("CHROME_PATH")
        if env_path and os.path.isfile(env_path):
            self._cached_path = env_path
            return env_path

        # Check Windows Registry
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(
                    root,
                    r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
                ) as key:
                    path, _ = winreg.QueryValueEx(key, "")
                    if path and os.path.isfile(path):
                        self._cached_path = path
                        return path
            except (OSError, WindowsError):
                pass

        # Check standard paths
        local_app_data = os.getenv("LOCALAPPDATA", "")
        candidates = list(self.DEFAULT_CANDIDATE_PATHS)
        if local_app_data:
            candidates.append(os.path.join(local_app_data, r"Google\Chrome\Application\chrome.exe"))

        for path in candidates:
            if os.path.isfile(path):
                self._cached_path = path
                return path

        logger.warning("[ChromeProcessManager] Chrome executable not found in registry or standard paths.")
        return None

    def launch_chrome(
        self,
        profile_dir: Optional[str] = None,
        url: Optional[str] = None,
        enable_cdp: bool = True,
        extra_args: Optional[List[str]] = None,
        wait_timeout: float = 5.0
    ) -> bool:
        """
        Launches Google Chrome with specified profile, URL, and CDP flags.
        """
        exe_path = self.find_chrome_executable()
        if not exe_path:
            logger.error("[ChromeProcessManager] Cannot launch Chrome: executable not found.")
            return False

        args = [exe_path]
        if enable_cdp:
            args.append("--remote-debugging-port=9222")

        if profile_dir:
            args.append(f"--profile-directory={profile_dir}")

        if extra_args:
            args.extend(extra_args)

        if url:
            args.append(url)

        logger.info(f"[ChromeProcessManager] Launching Chrome: {' '.join(args)}")
        try:
            subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True
            )
        except Exception as exc:
            logger.error(f"[ChromeProcessManager] Failed to launch Chrome: {exc}")
            return False

        # Bounded wait for process creation
        start_time = time.time()
        while time.time() - start_time < wait_timeout:
            if self.is_chrome_running():
                logger.info(f"[ChromeProcessManager] Chrome process detected after {time.time() - start_time:.2f}s")
                return True
            time.sleep(0.2)

        logger.warning("[ChromeProcessManager] Timed out waiting for Chrome process to appear.")
        return False
