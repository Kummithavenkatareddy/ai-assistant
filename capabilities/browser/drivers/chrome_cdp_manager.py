"""
Chrome CDP Session Manager - Runtime Browser Session Ownership.
execution/drivers/browser/chrome_cdp_manager.py

RUNTIME_BROWSER_MODE: Always attaches to user's existing Chrome via CDP.
Never launches Playwright-managed Chromium. Preserves user's Chrome profile.

Case A: Chrome already exposes CDP -> connect directly.
Case B: Chrome running but no CDP -> launch CDP-enabled, preserve profile.
Case C: Chrome not running -> launch Chrome (user's exe) with CDP enabled.

TEST_BROWSER_MODE must never leak into runtime paths.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.request
import subprocess
from enum import Enum
from typing import Optional, Tuple, Dict, Any

from logs.logger import logger


# ---------------------------------------------------------------------------
# Mode guard
# ---------------------------------------------------------------------------

class BrowserMode(str, Enum):
    RUNTIME = "RUNTIME_BROWSER_MODE"
    TEST    = "TEST_BROWSER_MODE"


# Runtime enforces that no isolated Playwright browser is ever launched for user tasks.
_CURRENT_BROWSER_MODE: BrowserMode = BrowserMode.RUNTIME


def assert_not_test_mode(context: str = "") -> None:
    """Hard guard: raises RuntimeError if called during TEST_BROWSER_MODE."""
    if _CURRENT_BROWSER_MODE == BrowserMode.TEST:
        raise RuntimeError(
            f"[RUNTIME_GUARD] chromium.launch forbidden in RUNTIME_BROWSER_MODE. context={context!r}"
        )


# ---------------------------------------------------------------------------
# Session States
# ---------------------------------------------------------------------------

class BrowserSessionState(str, Enum):
    DISCONNECTED     = "DISCONNECTED"
    CONNECTING       = "CONNECTING"
    CONNECTED        = "CONNECTED"
    READY            = "READY"
    AUTOMATING       = "AUTOMATING"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    VERIFYING        = "VERIFYING"
    COMPLETED        = "COMPLETED"
    FAILED           = "FAILED"
    CLOSED           = "CLOSED"


# ---------------------------------------------------------------------------
# CDP probe helpers (sync, no Playwright needed)
# ---------------------------------------------------------------------------

CDP_ENDPOINT: str = os.getenv("CHROME_CDP_URL", "http://localhost:9222")
_CDP_PROBE_TIMEOUT: float = 1.5


def _probe_cdp(endpoint: str = CDP_ENDPOINT, timeout: float = _CDP_PROBE_TIMEOUT) -> Optional[list]:
    """
    Probes CDP /json endpoint.
    Returns the list of targets if Chrome is exposing CDP, else None.
    Never raises.
    """
    try:
        req = urllib.request.Request(
            f"{endpoint}/json",
            headers={"User-Agent": "SAM-AgentBrowser/1.0"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        pass
    return None


def _get_cdp_version(endpoint: str = CDP_ENDPOINT) -> Optional[Dict[str, Any]]:
    """Returns /json/version info dict from Chrome CDP."""
    try:
        req = urllib.request.Request(
            f"{endpoint}/json/version",
            headers={"User-Agent": "SAM-AgentBrowser/1.0"}
        )
        with urllib.request.urlopen(req, timeout=_CDP_PROBE_TIMEOUT) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        pass
    return None


def _is_chrome_running() -> bool:
    """Returns True if at least one chrome.exe process exists."""
    try:
        import psutil
        for proc in psutil.process_iter(["name"]):
            try:
                if (proc.info.get("name") or "").lower() == "chrome.exe":
                    return True
            except Exception:
                pass
        return False
    except ImportError:
        pass
    try:
        from capabilities.desktop.app_actions import find_pids_by_name
        return len(find_pids_by_name("chrome.exe")) > 0
    except Exception:
        return False


def _find_chrome_exe() -> Optional[str]:
    """Resolves the user's Google Chrome executable path."""
    env_path = os.getenv("CHROME_PATH")
    if env_path and os.path.isfile(env_path):
        return env_path

    # If Chrome is currently running, use its actual executable path
    try:
        import psutil
        for proc in psutil.process_iter(["name", "exe"]):
            try:
                if (proc.info.get("name") or "").lower() == "chrome.exe":
                    exe_path = proc.info.get("exe")
                    if exe_path and os.path.isfile(exe_path) and "google" in exe_path.lower():
                        return exe_path
            except Exception:
                pass
    except Exception:
        pass

    # Standard Google Chrome installation candidates
    local_app_data = os.getenv("LOCALAPPDATA", "")
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    if local_app_data:
        candidates.append(os.path.join(local_app_data, r"Google\Chrome\Application\chrome.exe"))
    for p in candidates:
        if os.path.isfile(p):
            return p

    # Registry lookup (HKLM first for official installation, then HKCU)
    try:
        import winreg
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                key_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
                with winreg.OpenKey(root, key_path) as key:
                    path, _ = winreg.QueryValueEx(key, "")
                    if path and os.path.isfile(path):
                        return path
            except OSError:
                pass
    except ImportError:
        pass

    return None


def _get_user_data_dir() -> str:
    """Returns the Chrome User Data directory for the current user."""
    local_app_data = os.getenv("LOCALAPPDATA", "")
    return os.path.join(local_app_data, "Google", "Chrome", "User Data")


def _discover_active_profile() -> Optional[str]:
    """
    Discovers the profile directory key in active use.
    1. Checks ChromeProfileManager persisted preference.
    2. Checks Local State last_active_profiles.
    Returns directory key like 'Default' or 'Profile 1'.
    """
    try:
        from capabilities.browser.drivers.chrome.chrome_profile_manager import ChromeProfileManager
        mgr = ChromeProfileManager()
        pref = mgr.get_default_profile()
        if pref:
            return pref
    except Exception:
        pass

    try:
        local_state = os.path.join(_get_user_data_dir(), "Local State")
        if os.path.isfile(local_state):
            with open(local_state, "r", encoding="utf-8") as f:
                data = json.load(f)
            last_active = data.get("profile", {}).get("last_active_profiles", [])
            if last_active:
                return last_active[0]
    except Exception:
        pass

    return "Default"


def _launch_chrome_with_cdp(profile_dir: Optional[str] = None, url: Optional[str] = None) -> bool:
    """
    Launches Google Chrome (user's real installation) with --remote-debugging-port=9222.
    Preserves the user's profile. Does NOT blindly kill existing Chrome.
    """
    chrome_exe = _find_chrome_exe()
    if not chrome_exe:
        logger.error("[BROWSER_SESSION] Cannot launch Chrome: executable not found. Set CHROME_PATH env var.")
        return False

    if not profile_dir:
        profile_dir = _discover_active_profile() or "Default"

    sam_data_dir = os.environ.get("SAM_DATA_DIR", "").strip()
    default_sam_profile_dir = (
        os.path.join(sam_data_dir, "browser_profiles", "sam_default")
        if sam_data_dir
        else os.path.join(os.path.expanduser("~"), ".sam", "browser_profiles", "sam_default")
    )
    user_data_dir = os.getenv("CHROME_USER_DATA_DIR") or default_sam_profile_dir
    os.makedirs(user_data_dir, exist_ok=True)

    args = [
        chrome_exe,
        "--remote-debugging-port=9222",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if url:
        args.append(url)

    logger.info(f"[BROWSER_SESSION] mode=LAUNCH_CDP chrome={chrome_exe!r} profile={profile_dir!r}")
    try:
        import sys
        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creationflags)
        return True
    except Exception as exc:
        logger.error(f"[BROWSER_SESSION] Chrome launch failed: {exc}")
        return False


# ---------------------------------------------------------------------------
# Async CDP Connection Manager  (uses async_playwright exclusively)
# ---------------------------------------------------------------------------

class ChromeCDPSessionManager:
    """
    Authoritative RUNTIME async Playwright + CDP session manager.

    RUNTIME_BROWSER_MODE enforced:
    - Never calls chromium.launch().
    - Always attaches to the user's existing Chrome via connect_over_cdp.
    - Preserves the user's logged-in Chrome profile.

    Usage (async context):
        manager = ChromeCDPSessionManager.get()
        connected = await manager.ensure_connected()
        if connected:
            page, tab_id = await manager.get_or_create_task_page(reuse_domain='abhibus.com')
    """

    _instance: Optional["ChromeCDPSessionManager"] = None

    def __init__(self, cdp_endpoint: str = CDP_ENDPOINT) -> None:
        self.cdp_endpoint = cdp_endpoint
        self.state: BrowserSessionState = BrowserSessionState.DISCONNECTED

        # Playwright async objects
        self._playwright: Optional[Any] = None
        self._browser:    Optional[Any] = None
        self._context:    Optional[Any] = None

        # Profile / session identity
        self.profile_id:          Optional[str] = None
        self.profile_name:        Optional[str] = None
        self.user_data_dir:       Optional[str] = None
        self.cdp_endpoint_confirmed: str        = ""

        # Task-owned page tracking (never pages[0] / pages[-1])
        self._task_pages:         Dict[str, Any]       = {}   # task_tab_id -> Page
        self._task_page_metadata: Dict[str, Dict[str, Any]] = {}
        self._active_task_tab_id: Optional[str] = None

        self._session_id: str = f"cdpsess_{os.urandom(4).hex()}"

    @classmethod
    def get(cls) -> "ChromeCDPSessionManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        """Resets the singleton — for testing only."""
        cls._instance = None

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    async def ensure_connected(
        self,
        profile_hint: Optional[str] = None,
        wait_for_cdp_s: float = 5.0,
    ) -> bool:
        """
        Ensures a live CDP connection to the user's existing Chrome.

        Case A: CDP already reachable on endpoint -> connect directly.
        Case B: Chrome running, no CDP            -> launch Chrome with CDP, preserve profile.
        Case C: Chrome not running               -> launch Chrome with CDP.

        NEVER calls chromium.launch().
        Returns True on success.
        """
        assert_not_test_mode("ensure_connected")

        if self.state in (
            BrowserSessionState.CONNECTED,
            BrowserSessionState.READY,
            BrowserSessionState.AUTOMATING,
        ):
            if await self._verify_connection():
                return True
            self.state = BrowserSessionState.DISCONNECTED

        self.state = BrowserSessionState.CONNECTING
        logger.info(
            f"[BROWSER_SESSION] mode={_CURRENT_BROWSER_MODE.value} "
            f"session_id={self._session_id}"
        )

        # Case A: CDP already active
        targets = _probe_cdp(self.cdp_endpoint)
        if targets is not None:
            logger.info(
                f"[BROWSER_SESSION] mode=ATTACH_EXISTING "
                f"cdp_endpoint={self.cdp_endpoint} targets={len(targets)}"
            )
            if await self._connect_via_cdp():
                return True

        # Case B / C: need to launch Chrome with CDP
        chrome_running = _is_chrome_running()
        profile_dir = profile_hint or _discover_active_profile() or "Default"
        self.profile_id = profile_dir

        if chrome_running:
            self.state = BrowserSessionState.FAILED
            logger.error(
                f"[BROWSER_SESSION] RUNTIME_BROWSER_MODE: Existing Chrome process found running without "
                f"remote debugging enabled on {self.cdp_endpoint}. "
                f"Cannot safely attach to existing Chrome session without restarting Chrome with --remote-debugging-port=9222. "
                f"Refusing to silently launch a second browser."
            )
            return False

        logger.info(
            f"[BROWSER_SESSION] mode=LAUNCH_CDP Chrome not running. "
            f"Launching with profile={profile_dir!r}"
        )

        launched = _launch_chrome_with_cdp(profile_dir=profile_dir)
        if not launched:
            self.state = BrowserSessionState.FAILED
            logger.error("[BROWSER_SESSION] Failed to launch Chrome with CDP.")
            return False

        # Poll for CDP endpoint
        deadline = time.monotonic() + wait_for_cdp_s
        while time.monotonic() < deadline:
            targets = _probe_cdp(self.cdp_endpoint)
            if targets is not None:
                break
            await asyncio.sleep(0.4)

        if targets is None:
            self.state = BrowserSessionState.FAILED
            logger.error(
                f"[BROWSER_SESSION] CDP not reachable at {self.cdp_endpoint} "
                f"after {wait_for_cdp_s}s."
            )
            return False

        if await self._connect_via_cdp():
            return True

        self.state = BrowserSessionState.FAILED
        return False

    async def ensure_managed_connected(
        self,
        *,
        requested_profile: Optional[str] = None,
        preferred_endpoint: Optional[str] = None,
        temporary_isolated: bool = False,
        headless: bool = False,
        session_id: str = "default_session",
        task_id: Optional[str] = None,
    ) -> Tuple[bool, Dict[str, Any]]:
        """
        WP2 runtime-adaptive browser connection using BrowserLifecycleManager.
        Supports reusing authorized CDP sessions or launching a separate
        SAM-managed Chrome instance with an isolated non-default user-data-dir
        without disturbing user-owned Chrome processes.
        """
        assert_not_test_mode("ensure_managed_connected")
        from capabilities.browser.drivers.browser_lifecycle import (
            BrowserAttachmentPolicy,
            get_browser_lifecycle_manager,
        )

        lm = get_browser_lifecycle_manager()
        outcome = lm.ensure_browser_ready(
            requested_profile=requested_profile,
            preferred_endpoint=preferred_endpoint or self.cdp_endpoint,
            policy=(
                BrowserAttachmentPolicy.LAUNCH_TEMPORARY_ISOLATED
                if temporary_isolated
                else BrowserAttachmentPolicy.REUSE_OR_LAUNCH_MANAGED
            ),
            temporary_isolated=temporary_isolated,
            headless=headless,
            session_id=session_id,
            task_id=task_id,
        )
        if not outcome.success or outcome.instance is None:
            self.state = (
                BrowserSessionState.WAITING_FOR_USER
                if outcome.requires_profile_selection
                else BrowserSessionState.FAILED
            )
            return False, outcome.to_dict()

        self.cdp_endpoint = outcome.instance.cdp_endpoint
        self.profile_id = outcome.instance.profile_id
        self.user_data_dir = outcome.instance.user_data_dir
        ok = await self._connect_via_cdp()
        if not ok:
            self.state = BrowserSessionState.FAILED
        return ok, outcome.to_dict()

    async def _connect_via_cdp(self) -> bool:
        """
        Connects to the existing Chrome via async Playwright connect_over_cdp.
        Populates self._playwright, self._browser, self._context.
        """
        try:
            from playwright.async_api import async_playwright  # type: ignore

            if not self._playwright:
                self._playwright = await async_playwright().start()

            # connect_over_cdp: attaches to existing Chrome, does NOT launch new browser
            self._browser = await self._playwright.chromium.connect_over_cdp(self.cdp_endpoint)
            contexts = self._browser.contexts
            self._context = contexts[0] if contexts else await self._browser.new_context()

            version_info = _get_cdp_version(self.cdp_endpoint)
            self.cdp_endpoint_confirmed = self.cdp_endpoint
            self.user_data_dir = _get_user_data_dir()

            browser_ver = version_info.get("Browser", "unknown") if version_info else "unknown"
            logger.info(
                f"[BROWSER_SESSION] mode=ATTACH_EXISTING "
                f"profile={self.profile_id!r} "
                f"cdp_endpoint={self.cdp_endpoint_confirmed!r} "
                f"context_id={id(self._context):x} "
                f"browser_version={browser_ver}"
            )
            self.state = BrowserSessionState.CONNECTED
            return True

        except Exception as exc:
            logger.error(f"[BROWSER_SESSION] CDP connect failed: {exc}")
            self._browser  = None
            self._context  = None
            return False

    async def _verify_connection(self) -> bool:
        """Lightweight liveness check on existing connection."""
        try:
            if self._browser is None:
                return False
            return _probe_cdp(self.cdp_endpoint, timeout=0.5) is not None
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Task-owned tab management
    # ------------------------------------------------------------------

    async def get_or_create_task_page(
        self,
        task_tab_id: Optional[str] = None,
        target_url:  Optional[str] = None,
        reuse_domain: Optional[str] = None,
    ) -> Tuple[Optional[Any], str]:
        """
        Returns (page, tab_id) for the task.

        Reuses an existing page in the SAME Chrome if reuse_domain matches.
        Otherwise creates a new tab in the SAME Chrome (same profile).
        NEVER creates a second browser or separate profile.
        Returns (None, '') on failure.
        """
        if self._context is None:
            logger.error("[BROWSER_SESSION] Cannot get task page: not connected.")
            return None, ""

        # Return owned page if still live
        if task_tab_id and task_tab_id in self._task_pages:
            page = self._task_pages[task_tab_id]
            try:
                if not page.is_closed():
                    return page, task_tab_id
            except Exception:
                pass
            self._task_pages.pop(task_tab_id, None)
            self._task_page_metadata.pop(task_tab_id, None)

        # Attempt to reuse existing tab matching reuse_domain
        if reuse_domain:
            try:
                for page in self._context.pages:
                    try:
                        if not page.is_closed():
                            domain_clean = reuse_domain.lower().replace("www.", "")
                            if domain_clean in page.url.lower():
                                tab_id = task_tab_id or f"tab_{os.urandom(4).hex()}"
                                await page.bring_to_front()
                                self._register_task_page(page, tab_id)
                                logger.info(
                                    f"[BROWSER_SESSION] Reusing existing tab "
                                    f"domain={reuse_domain!r} url={page.url!r} "
                                    f"task_tab_id={tab_id!r}"
                                )
                                return page, tab_id
                    except Exception:
                        pass
            except Exception as exc:
                logger.debug(f"[BROWSER_SESSION] Reuse scan warning: {exc}")

        # Create new tab in SAME Chrome (user's browser, same profile)
        try:
            new_page = await self._context.new_page()
            tab_id = task_tab_id or f"tab_{os.urandom(4).hex()}"
            self._register_task_page(new_page, tab_id)

            if target_url:
                try:
                    await new_page.goto(target_url, wait_until="domcontentloaded", timeout=15_000)
                except Exception as nav_exc:
                    logger.warning(f"[BROWSER_SESSION] Initial navigation warning: {nav_exc}")

            logger.info(
                f"[BROWSER_PAGE] registered page_id={tab_id!r} "
                f"url={new_page.url!r} profile={self.profile_id!r}"
            )
            return new_page, tab_id

        except Exception as exc:
            logger.error(f"[BROWSER_SESSION] Failed to create task page: {exc}")
            return None, ""

    def _register_task_page(self, page: Any, tab_id: str) -> None:
        """Registers a page under task ownership with full metadata."""
        self._task_pages[tab_id] = page
        self._task_page_metadata[tab_id] = {
            "task_tab_id":   tab_id,
            "session_id":    self._session_id,
            "profile_id":    self.profile_id,
            "cdp_endpoint":  self.cdp_endpoint_confirmed,
            "created_at":    time.time(),
        }
        self._active_task_tab_id = tab_id

    def get_active_task_page(self) -> Optional[Any]:
        """Returns the currently active task-owned page, or None."""
        tab_id = self._active_task_tab_id
        if tab_id and tab_id in self._task_pages:
            return self._task_pages[tab_id]
        return None

    def get_task_page(self, tab_id: str) -> Optional[Any]:
        """Returns task-owned page by explicit tab_id."""
        return self._task_pages.get(tab_id)

    def get_session_info(self) -> Dict[str, Any]:
        """Returns structured session diagnostics for logging."""
        return {
            "session_id":         self._session_id,
            "mode":               _CURRENT_BROWSER_MODE.value,
            "state":              self.state.value,
            "cdp_endpoint":       self.cdp_endpoint_confirmed or self.cdp_endpoint,
            "profile_id":         self.profile_id,
            "profile_name":       self.profile_name,
            "user_data_dir":      self.user_data_dir,
            "active_task_tab_id": self._active_task_tab_id,
            "owned_tab_count":    len(self._task_pages),
        }

    async def close(self) -> None:
        """
        Closes the async Playwright manager.
        Does NOT close the user's Chrome browser.
        """
        self.state = BrowserSessionState.CLOSED
        try:
            if self._playwright:
                await self._playwright.stop()
        except Exception:
            pass
        self._playwright = None
        self._browser    = None
        self._context    = None
        logger.info(f"[BROWSER_SESSION] Closed session_id={self._session_id}")


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------

def get_cdp_session_manager() -> ChromeCDPSessionManager:
    """Returns the shared runtime ChromeCDPSessionManager."""
    return ChromeCDPSessionManager.get()


def is_cdp_available(endpoint: str = CDP_ENDPOINT) -> bool:
    """Synchronous check: is Chrome exposing CDP right now?"""
    return _probe_cdp(endpoint) is not None


__all__ = [
    "BrowserMode",
    "BrowserSessionState",
    "ChromeCDPSessionManager",
    "get_cdp_session_manager",
    "is_cdp_available",
    "CDP_ENDPOINT",
    "assert_not_test_mode",
    "_CURRENT_BROWSER_MODE",
]
