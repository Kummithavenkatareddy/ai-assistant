"""
Browser Controller for Sam V2.
consolidated into execution/drivers/browser/controller.py during Phase E5.

RUNTIME_BROWSER_MODE:
  Attaches to the user's existing Chrome via CDP (async_playwright connect_over_cdp).
  Never launches a separate Playwright-managed Chromium for user tasks.
  Use ChromeCDPSessionManager for async runtime paths.

This module provides sync wrappers around the async Chrome CDPSessionManager
for the rest of SAM's sync adapter layer.
"""

from __future__ import annotations

import os
import json
import queue
import threading
import asyncio
import subprocess
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Optional, Any, Dict, Tuple, List

# RUNTIME_BROWSER_MODE: Only sync_playwright used here to connect_over_cdp.
# chromium.launch() is FORBIDDEN in runtime paths.
try:
    from playwright.sync_api import (
        Browser,
        BrowserContext,
        Page,
        Playwright,
        sync_playwright,
    )
    _HAS_PLAYWRIGHT_SYNC = True
except ImportError:
    _HAS_PLAYWRIGHT_SYNC = False
    Browser = BrowserContext = Page = Playwright = sync_playwright = None  # type: ignore

from logs.logger import logger
from capabilities.browser.url_normalizer import KNOWN_WEBSITES, SEARCH_TEMPLATES, normalize_url

# ---------------------------------------------------------------------------
# URL registry — maps named shortcuts to full URLs
# ---------------------------------------------------------------------------

_NAMED_URLS: dict[str, str] = dict(KNOWN_WEBSITES)

# Search engine URL templates
_SEARCH_ENGINES: dict[str, str] = dict(SEARCH_TEMPLATES)

CDP_ENDPOINT = os.getenv("CHROME_CDP_URL", "http://localhost:9222")


from capabilities.browser.result import BrowserVerificationResult


class BrowserWorkerThread(threading.Thread):
    """
    Dedicated background thread to run Playwright commands.
    This isolates Playwright from any thread-pool/asyncio event loops.
    """
    def __init__(self):
        super().__init__(name="BrowserWorkerThread", daemon=True)
        self.work_queue = queue.Queue()

    def run(self):
        try:
            asyncio.set_event_loop(None)
        except Exception:
            pass
            
        while True:
            item = self.work_queue.get()
            if item is None:
                break
            func, args, kwargs, res_queue = item
            try:
                res = func(*args, **kwargs)
                res_queue.put((True, res))
            except Exception as e:
                res_queue.put((False, e))
            self.work_queue.task_done()


_BROWSER_SPEECH_PROVIDER = None


def register_browser_speech_provider(provider_fn) -> None:
    """Register optional TTS/voice prompt provider without coupling browser drivers to services/."""
    global _BROWSER_SPEECH_PROVIDER
    _BROWSER_SPEECH_PROVIDER = provider_fn


def attach_page_safety_listeners(page: Any) -> None:
    """
    Attaches Playwright native dialog & filechooser safety handlers once per page (WP4).
    - Non-destructive 'alert'/'beforeunload' dialogs are accepted cleanly so Playwright never hangs.
    - 'confirm'/'prompt' dialogs are DISMISSED unless explicitly authorized once, never blindly accepted.
    - 'filechooser' events are recorded for user authorization instead of silently uploading files.
    """
    if page is None or not hasattr(page, "on"):
        return
    if getattr(page, "_sam_safety_listeners_attached", False):
        return
    try:
        setattr(page, "_sam_safety_listeners_attached", True)
        if not isinstance(getattr(page, "_sam_native_dialogs", None), list):
            setattr(page, "_sam_native_dialogs", [])

        def _on_dialog(dialog: Any) -> None:
            dtype = str(getattr(dialog, "type", "alert") or "alert").lower()
            dmsg = str(getattr(dialog, "message", "") or "")[:200]
            log_list = getattr(page, "_sam_native_dialogs", None)
            if not isinstance(log_list, list):
                log_list = []
                setattr(page, "_sam_native_dialogs", log_list)
            auth_mode = getattr(page, "_sam_authorized_dialog_action", None)
            if dtype == "alert":
                try:
                    dialog.accept()
                except Exception:
                    pass
                log_list.append({"type": dtype, "message": dmsg, "handled": True, "resolution": "accepted_non_destructive", "open": False, "requires_user": False})
            elif dtype == "beforeunload":
                # Dismiss beforeunload by default so unsaved form edits/drafts are preserved cleanly
                if auth_mode == "accept":
                    setattr(page, "_sam_authorized_dialog_action", None)
                    try:
                        dialog.accept()
                    except Exception:
                        pass
                    log_list.append({"type": dtype, "message": dmsg, "handled": True, "resolution": "accepted_authorized", "open": False, "requires_user": False})
                else:
                    try:
                        dialog.dismiss()
                    except Exception:
                        pass
                    log_list.append({"type": dtype, "message": dmsg or "Page requested unload confirmation; dismissed to preserve potential unsaved changes.", "handled": True, "resolution": "dismissed_preserve_unsaved", "open": False, "requires_user": True})
            elif auth_mode == "accept":
                setattr(page, "_sam_authorized_dialog_action", None)
                try:
                    dialog.accept()
                except Exception:
                    pass
                log_list.append({"type": dtype, "message": dmsg, "handled": True, "resolution": "accepted_authorized", "open": False, "requires_user": False})
            else:
                try:
                    dialog.dismiss()
                except Exception:
                    pass
                log_list.append({"type": dtype, "message": dmsg, "handled": True, "resolution": "dismissed_unverified", "open": False, "requires_user": True})

        def _on_filechooser(chooser: Any) -> None:
            log_list = getattr(page, "_sam_native_dialogs", None)
            if not isinstance(log_list, list):
                log_list = []
                setattr(page, "_sam_native_dialogs", log_list)
            setattr(page, "_sam_pending_filechooser", chooser)
            log_list.append({
                "type": "filechooser",
                "message": "Browser requested file selection; user authorization required.",
                "handled": False,
                "open": True,
                "requires_user": True,
            })

        page.on("dialog", _on_dialog)
        page.on("filechooser", _on_filechooser)
    except Exception:
        pass


class BrowserController:
    """
    Singleton browser controller.

    Use `BrowserController.get()` to obtain the shared instance.
    """

    _instance: Optional["BrowserController"] = None

    def __init__(self) -> None:
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._via_cdp: bool = False
        self._started: bool = False
        self._worker: Optional[BrowserWorkerThread] = None
        self._cdp_url: str = CDP_ENDPOINT
        self._managed_instance_id: Optional[str] = None
        self._profile_id: Optional[str] = None
        self._last_selection_outcome: Optional[Any] = None

    # ------------------------------------------------------------------
    # Singleton access
    # ------------------------------------------------------------------

    @classmethod
    def get(cls) -> "BrowserController":
        """Return the shared BrowserController, creating it if needed."""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def run_on_thread(self, func, *args, **kwargs):
        if not self._worker or not self._worker.is_alive():
            self._worker = BrowserWorkerThread()
            self._worker.start()
        res_queue = queue.Queue()
        self._worker.work_queue.put((func, args, kwargs, res_queue))
        success, val = res_queue.get()
        if success:
            return val
        else:
            raise val

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(
        self,
        *,
        requested_profile: Optional[str] = None,
        preferred_endpoint: Optional[str] = None,
        temporary_isolated: bool = False,
        headless: bool = False,
    ) -> bool:
        """
        Start Playwright and obtain a browser session via BrowserLifecycleManager.

        Returns True on success, False on failure.
        """
        return self.run_on_thread(
            self._start_impl,
            requested_profile=requested_profile,
            preferred_endpoint=preferred_endpoint,
            temporary_isolated=temporary_isolated,
            headless=headless,
        )

    def _start_impl(
        self,
        *,
        requested_profile: Optional[str] = None,
        preferred_endpoint: Optional[str] = None,
        temporary_isolated: bool = False,
        headless: bool = False,
    ) -> bool:
        """
        Intelligent WP2 runtime connection:
        1. If already connected and live, reuse existing connection.
        2. Otherwise run BrowserLifecycleManager (inspect -> reuse/attach compatible CDP ->
           or launch separate SAM-managed Chrome with non-default --user-data-dir).
        Never terminates unrelated user-owned Chrome processes or calls chromium.launch().
        """
        if self._started and self._is_live_impl():
            return True
        if self._started:
            # Connection dropped; clear stale Playwright handles before reconnect
            self._reset_playwright_handles_only()
        try:
            if not _HAS_PLAYWRIGHT_SYNC:
                logger.error("[Browser] Playwright not installed.")
                return False

            if not self._playwright:
                self._playwright = sync_playwright().start()

            # Try direct preferred/configured CDP first if reachable & compatible
            ep_cand = preferred_endpoint or self._cdp_url
            already_selected = (
                self._last_selection_outcome is not None
                and self._last_selection_outcome.instance is not None
                and self._last_selection_outcome.instance.cdp_endpoint == ep_cand
            )
            if ep_cand and not temporary_isolated and (not requested_profile or already_selected):
                if self._try_cdp_connect(ep_cand):
                    logger.info(f"[Browser] Connected to existing Chrome via CDP ({ep_cand}).")
                    self._via_cdp = True
                    self._started = True
                    return True

            from capabilities.browser.drivers.browser_lifecycle import (
                BrowserAttachmentPolicy,
                get_browser_lifecycle_manager,
            )

            lm = get_browser_lifecycle_manager()
            outcome = lm.ensure_browser_ready(
                requested_profile=requested_profile,
                preferred_endpoint=preferred_endpoint or CDP_ENDPOINT,
                policy=(
                    BrowserAttachmentPolicy.LAUNCH_TEMPORARY_ISOLATED
                    if temporary_isolated
                    else BrowserAttachmentPolicy.REUSE_OR_LAUNCH_MANAGED
                ),
                temporary_isolated=temporary_isolated,
                headless=headless,
            )
            self._last_selection_outcome = outcome
            if not outcome.success or outcome.instance is None:
                logger.error(f"[Browser] Lifecycle selection did not produce a ready browser: {outcome.mode} ({outcome.error})")
                self._started = False
                self._reset_playwright_handles_only()
                return False

            self._cdp_url = outcome.instance.cdp_endpoint
            self._managed_instance_id = outcome.instance.instance_id
            self._profile_id = outcome.instance.profile_id
            if self._try_cdp_connect(self._cdp_url):
                logger.info(
                    f"[Browser] Connected via BrowserLifecycleManager mode={outcome.mode} "
                    f"endpoint={self._cdp_url} profile={self._profile_id}"
                )
                self._via_cdp = True
                self._started = True
                return True

            self._started = False
            self._reset_playwright_handles_only()
            return False

        except Exception as exc:
            logger.error(f"[Browser] Failed to start browser: {exc}")
            self._started = False
            self._reset_playwright_handles_only()
            return False

    def _reset_playwright_handles_only(self) -> None:
        self._context = None
        self._browser = None
        if self._playwright:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def _is_live_impl(self) -> bool:
        try:
            if not self._browser or not self._context:
                return False
            if hasattr(self._browser, "is_connected") and not self._browser.is_connected():
                return False
            _ = self._context.pages
            return True
        except Exception:
            return False

    def is_connected(self) -> bool:
        if not self._started:
            return False
        try:
            return bool(self.run_on_thread(self._is_live_impl))
        except Exception:
            return False

    def reconnect(self, *, headless: bool = False) -> bool:
        """Reconnects to existing or relaunches persistent SAM-managed browser after disconnect."""
        return bool(self.run_on_thread(self._reconnect_impl, headless=headless))

    def _reconnect_impl(self, *, headless: bool = False) -> bool:
        self._started = False
        self._reset_playwright_handles_only()
        from capabilities.browser.drivers.browser_lifecycle import get_browser_lifecycle_manager

        lm = get_browser_lifecycle_manager()
        outcome = lm.reconnect_instance(
            instance_id=self._managed_instance_id,
            profile_id=self._profile_id,
            headless=headless,
        )
        self._last_selection_outcome = outcome
        if not outcome.success or outcome.instance is None:
            return False
        if not _HAS_PLAYWRIGHT_SYNC:
            return False
        self._playwright = sync_playwright().start()
        self._cdp_url = outcome.instance.cdp_endpoint
        self._managed_instance_id = outcome.instance.instance_id
        self._profile_id = outcome.instance.profile_id
        if self._try_cdp_connect(self._cdp_url):
            self._via_cdp = True
            self._started = True
            return True
        return False

    def stop(self) -> None:
        """Close the browser session and stop Playwright."""
        if self._worker and self._worker.is_alive():
            try:
                self.run_on_thread(self._stop_impl)
            except Exception:
                pass
            self._worker.work_queue.put(None)
            self._worker = None
        elif self._playwright is not None or self._browser is not None or self._started:
            self._stop_impl()

    def _stop_impl(self) -> None:
        try:
            if self._browser and not self._via_cdp:
                self._browser.close()
            if self._playwright:
                self._playwright.stop()
        except Exception as exc:
            logger.warning(f"[Browser] Error during shutdown: {exc}")
        finally:
            self._started = False
            self._browser = None
            self._context = None
            self._playwright = None
            try:
                from capabilities.browser.automation_session import get_session_registry
                for sess in list(get_session_registry()._sessions.values()):
                    sess.pages.clear()
                    sess.active_tab_id = None
                    sess.browser = None
                    sess.browser_context = None
            except Exception:
                pass
            try:
                from capabilities.browser.task_manager import BrowserTaskManager
                if BrowserTaskManager._instance is not None:
                    BrowserTaskManager._instance.invalidate_observation(reason="controller_stopped")
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Public browser commands
    # ------------------------------------------------------------------

    def open_url(self, url: str) -> bool:
        """
        Navigate the active browser tab to the given URL.

        Args:
            url: A full URL (e.g. 'https://github.com') or a named shortcut
                 (e.g. 'youtube', 'github').

        Returns:
            True on success, False otherwise.
        """
        normalized = normalize_url(url)
        return self.run_on_thread(self._open_url_impl, normalized)

    def _open_url_impl(self, url: str) -> bool:
        resolved = normalize_url(url)
        logger.info(f"[FOREGROUND][ACTION] browser_open requested url={resolved!r}")
        if not self._started or not self._is_live_impl():
            if not self._start_impl():
                logger.error(f"[BROWSER_ROUTER] LEGACY_BYPASS_BLOCKED open_url cannot start managed CDP session for {resolved!r}")
                return False
        page = self._get_active_page()
        if page is None:
            logger.error(f"[BROWSER_ROUTER] LEGACY_BYPASS_BLOCKED open_url cannot proceed without active CDP page for {resolved!r}")
            return False
        try:
            page.goto(resolved, wait_until="domcontentloaded", timeout=25_000)
            logger.info(f"[FOREGROUND][ACTION] browser_open opened url={resolved!r} OK")
            return True
        except Exception as exc:
            try:
                cur_p_url = str(getattr(page, "url", "") or "").lower()
                if cur_p_url.startswith("http") and "about:blank" not in cur_p_url:
                    dom = (urllib.parse.urlparse(resolved.lower()).netloc or "").replace("www.", "")
                    if dom and dom in cur_p_url:
                        logger.info(f"[FOREGROUND][ACTION] browser_open opened (slow domcontentloaded settled at {cur_p_url}) OK")
                        return True
            except Exception:
                pass
            logger.error(f"[Browser] open_url failed for {resolved!r}: {exc}")
            return False

    def verify_url_opened(self, url: str) -> BrowserVerificationResult:
        """
        Deterministically verifies whether target URL is open in the live Playwright/CDP session.
        """
        norm_url = normalize_url(url)
        if self._started:
            try:
                cur_url = str(self.get_current_url() or "").lower()
                parsed_t = urllib.parse.urlparse(norm_url.lower())
                target_dom = (parsed_t.netloc or "").replace("www.", "")
                if norm_url.lower().startswith("about:"):
                    if cur_url.startswith("about:"):
                        return BrowserVerificationResult(verified=True, verification_status="OK", browser_running=True)
                elif target_dom and target_dom in cur_url:
                    return BrowserVerificationResult(verified=True, verification_status="OK", browser_running=True)
            except Exception:
                pass
        cdp_ep = getattr(self, "_cdp_url", None) or CDP_ENDPOINT
        try:
            domain = (urllib.parse.urlparse(norm_url.lower()).netloc or "").replace("www.", "")
            req = urllib.request.Request(f"{cdp_ep}/json", headers={"User-Agent": "sam-Assistant"})
            with urllib.request.urlopen(req, timeout=1.0) as resp:
                tabs = json.loads(resp.read().decode("utf-8"))
                for tab in tabs:
                    if tab.get("type") == "page":
                        tab_url = str(tab.get("url") or "").lower()
                        if (norm_url.lower().startswith("about:") and tab_url.startswith("about:")) or (domain and domain in tab_url):
                            return BrowserVerificationResult(verified=True, verification_status="OK", browser_running=True)
        except Exception:
            pass
        try:
            from capabilities.browser.drivers.chrome_window import ChromeController
            chrome = ChromeController.get()
            has_process = chrome.process_manager.is_chrome_running()
            verif_ok, _verif_stat = chrome.verify_url_opened(norm_url)
            if verif_ok:
                logger.info(f"[FOREGROUND][VERIFY] browser_open verified=true status=OK (Confirmed: {norm_url})")
                return BrowserVerificationResult(verified=True, verification_status="OK", browser_running=has_process)
            elif has_process:
                logger.info(f"[FOREGROUND][VERIFY] browser_open verified=false status=UNAVAILABLE (Browser process active: {has_process})")
                return BrowserVerificationResult(verified=False, verification_status="UNAVAILABLE", browser_running=True)
            else:
                return BrowserVerificationResult(verified=False, verification_status="UNAVAILABLE", browser_running=False)
        except Exception as exc:
            logger.debug(f"[Browser] verify_url_opened exception: {exc}")

        has_process = False
        try:
            from capabilities.desktop.app_actions import find_pids_by_name
            pids = find_pids_by_name("chrome.exe")
            has_process = len(pids) > 0
        except Exception:
            has_process = True

        cdp_confirmed = False
        active_cdp = getattr(self, "_cdp_url", None) or (CDP_ENDPOINT if os.getenv("CHROME_CDP_URL") else "")
        if active_cdp:
            try:
                req = urllib.request.Request(f"{active_cdp.rstrip('/')}/json", headers={"User-Agent": "sam-Assistant"})
                with urllib.request.urlopen(req, timeout=0.5) as resp:
                    if resp.status == 200:
                        cdp_tabs = json.loads(resp.read().decode("utf-8"))
                        domain = norm_url.split("://")[-1].split("/")[0].replace("www.", "").lower()
                        for tab in cdp_tabs:
                            if tab.get("type") == "page":
                                tab_url = tab.get("url", "").lower()
                                if domain and domain in tab_url:
                                    cdp_confirmed = True
                                    break
            except Exception:
                pass

        if cdp_confirmed:
            logger.info(f"[FOREGROUND][VERIFY] browser_open verified=true status=OK (CDP confirmed: {norm_url})")
            return BrowserVerificationResult(verified=True, verification_status="OK", browser_running=has_process)
        elif has_process:
            logger.info(f"[FOREGROUND][VERIFY] browser_open verified=false status=UNAVAILABLE (Browser process active: {has_process})")
            return BrowserVerificationResult(verified=False, verification_status="UNAVAILABLE", browser_running=True)
        else:
            logger.info("[FOREGROUND][VERIFY] browser_open verified=false status=UNAVAILABLE (No browser process)")
            return BrowserVerificationResult(verified=False, verification_status="UNAVAILABLE", browser_running=False)

    def search(self, engine: str, query: str) -> bool:
        """
        Search for a query on the given search engine.
        """
        return self.run_on_thread(self._search_impl, engine, query)

    def _search_impl(self, engine: str, query: str) -> bool:
        try:
            from capabilities.browser.drivers.automation_controller import BrowserAutomationController
            res = BrowserAutomationController.get().search(site=engine, query=query)
            if res.success:
                return True
        except Exception as exc:
            logger.debug(f"[Browser] Search via BrowserAutomationController fallback: {exc}")

        template = _SEARCH_ENGINES.get(engine.lower())
        if template is None:
            logger.warning(f"[Browser] Unsupported search engine: {engine!r}")
            return False

        encoded = urllib.parse.quote_plus(query)
        url = template.format(query=encoded)
        logger.info(f"[Browser] search | engine={engine!r}, query={query!r} => {url!r}")
        return self._open_url_impl(url)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _find_chrome_exe(self) -> Optional[str]:
        # Try registry
        try:
            from core.app_resolver import get_app_resolver
            path = get_app_resolver().get_registry_path("chrome")
            if path and os.path.exists(path):
                return path
        except Exception:
            pass
            
        # Common paths
        paths = [
            "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
            "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
            os.path.expandvars("%LOCALAPPDATA%\\Google\\Chrome\\Application\\chrome.exe")
        ]
        for p in paths:
            if os.path.exists(p):
                return p
                
        # System path
        import shutil
        path = shutil.which("chrome.exe")
        if path:
            return path
            
        return None

    def _get_chrome_profiles(self) -> dict:
        path = os.path.expandvars('%LOCALAPPDATA%/Google/Chrome/User Data/Local State')
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            info = data.get("profile", {}).get("info_cache", {})
            return {
                k: {
                    "name": v.get("name", ""),
                    "user_name": v.get("user_name", "")
                }
                for k, v in info.items()
            }
        except Exception as e:
            logger.error(f"[Browser] Error reading Chrome profiles: {e}")
            return {}

    def _get_speech_service(self):
        if callable(_BROWSER_SPEECH_PROVIDER):
            try:
                return _BROWSER_SPEECH_PROVIDER()
            except Exception:
                return None
        return None

    def _select_chrome_profile(self, profiles: dict) -> str:
        if not profiles:
            return "Default"
            
        if len(profiles) == 1:
            return list(profiles.keys())[0]

        profile_details = []
        for k, v in profiles.items():
            name = v.get("name")
            email = v.get("user_name")
            if name:
                if email:
                    profile_details.append(f"{name} ({email})")
                else:
                    profile_details.append(name)
            else:
                profile_details.append(k)
        
        prompt = f"Which Chrome profile would you like to use? {', '.join(profile_details)}."
        speech = self._get_speech_service()
        
        if speech:
            try:
                import threading
                evt = threading.Event()
                speech.speak(prompt, evt)
                evt.wait(timeout=10.0)
                answer = speech.listen_quick(timeout=6, phrase_time_limit=6)
                if answer:
                    logger.info(f"[Browser] Speech profile selection received: '{answer}'")
                    answer_clean = answer.lower().strip()
                    keys = list(profiles.keys())
                    
                    if any(w in answer_clean for w in ["first", "1st", "one"]):
                        return keys[0]
                    elif any(w in answer_clean for w in ["second", "2nd", "two"]):
                        return keys[1] if len(keys) > 1 else keys[0]
                    elif any(w in answer_clean for w in ["third", "3rd", "three"]):
                        return keys[2] if len(keys) > 2 else keys[0]
                        
                    for key, info in profiles.items():
                        name = info.get("name", "").lower()
                        email = info.get("user_name", "").lower()
                        if name and name in answer_clean:
                            return key
                        if email and email.split('@')[0] in answer_clean:
                            return key
            except Exception as e:
                logger.warning(f"[Browser] Failed to get speech selection: {e}")
                
        # Console input fallback if speech not available / didn't get answer
        print(f"\n[Chrome Profile Selection]")
        keys = list(profiles.keys())
        for idx, (key, info) in enumerate(profiles.items()):
            print(f"  {idx + 1}. {info.get('name')} ({info.get('user_name')}) [Dir: {key}]")
        print("Select profile (1-{}): ".format(len(keys)), end="", flush=True)
        
        import msvcrt
        import time
        # Flush the console input buffer to discard any residual keys
        while msvcrt.kbhit():
            try:
                msvcrt.getch()
            except Exception:
                pass
        start_time = time.time()
        input_str = ""
        while time.time() - start_time < 5.0:
            if msvcrt.kbhit():
                try:
                    ch = msvcrt.getwche()
                    if ch in ('\r', '\n'):
                        break
                    input_str += ch
                except Exception:
                    try:
                        ch_bytes = msvcrt.getche()
                        if ch_bytes in (b'\r', b'\n'):
                            break
                        ch_str = ch_bytes.decode('utf-8', errors='ignore')
                        input_str += ch_str
                    except Exception:
                        pass
            time.sleep(0.1)
        print()
        
        if input_str:
            try:
                val = int(input_str.strip())
                if 1 <= val <= len(keys):
                    return keys[val - 1]
            except ValueError:
                input_clean = input_str.lower().strip()
                for key, info in profiles.items():
                    name = info.get("name", "").lower()
                    if name and name in input_clean:
                        return key
                        
        return "Default" if "Default" in profiles else keys[0]

    def _try_cdp_connect(self, endpoint: Optional[str] = None) -> bool:
        """
        Attempt to connect to an already-running Chrome via CDP.
        Returns True on success, False if Chrome is not reachable.
        """
        target_ep = (endpoint or self._cdp_url or CDP_ENDPOINT).strip()
        try:
            self._browser = self._playwright.chromium.connect_over_cdp(target_ep)
            contexts = self._browser.contexts
            self._context = contexts[0] if contexts else self._browser.new_context()
            self._cdp_url = target_ep
            return True
        except Exception:
            self._browser = None
            self._context = None
            return False

    def _launch_new_browser(self) -> None:
        """
        RUNTIME_BROWSER_MODE guard: launching an isolated Playwright Chromium
        for normal user tasks is forbidden.

        This method is intentionally disabled in production.
        TEST_BROWSER_MODE paths may call this directly in test fixtures only.
        """
        raise RuntimeError(
            "[RUNTIME_GUARD] chromium.launch() is forbidden in RUNTIME_BROWSER_MODE. "
            "Browser tasks must attach to the user's existing Chrome via CDP. "
            "Use TEST_BROWSER_MODE fixtures for isolated test browsers."
        )

    def _get_active_page(self, tab_id: Optional[str] = None) -> Optional[Page]:
        """
        Return the active page, creating a new one if necessary.
        Prioritizes task-owned pages from BrowserAutomationSession.
        Ensures the browser is started first.
        """
        if not self._started or self._context is None:
            if not self._start_impl():
                logger.error("[Browser] Cannot get page — browser not started.")
                return None

        def _is_live_page(p: Any) -> bool:
            if p is None or not hasattr(p, "goto"):
                return False
            if self._context is not None and getattr(p, "context", None) is not self._context:
                return False
            try:
                if hasattr(p, "is_closed") and p.is_closed():
                    return False
            except Exception:
                return False
            return True

        try:
            from capabilities.browser.automation_session import get_session_registry
            reg = get_session_registry()
            if tab_id:
                for s in reg._sessions.values():
                    p = s.get_page(tab_id)
                    if _is_live_page(p):
                        return p
            for s in reg._sessions.values():
                p = s.get_active_page()
                if _is_live_page(p):
                    return p
        except Exception:
            pass

        if self._context is None:
            logger.error("[Browser] Cannot get page — self._context is None.")
            return None

        try:
            from capabilities.browser.automation_session import get_session_registry
            sess = get_session_registry().get_active_session()
            if sess:
                p = sess.get_active_page()
                if _is_live_page(p):
                    attach_page_safety_listeners(p)
                    return p
            if self._context.pages:
                p = self._context.pages[-1]
                attach_page_safety_listeners(p)
                return p
            p = self._context.new_page()
            attach_page_safety_listeners(p)
            return p
        except Exception as exc:
            logger.error(f"[Browser] Failed to get active page: {exc}")
            return None

    def get_browser_pages_info(self) -> list[dict[str, str]]:
        """Return a list of all open pages/tabs in the browser context (title and URL)."""
        if not self._started:
            return []
        try:
            return self.run_on_thread(self._get_pages_info_impl)
        except Exception as e:
            logger.debug(f"[Browser] Error fetching page titles: {e}")
            return []

    def _get_pages_info_impl(self) -> list[dict[str, str]]:
        if not self._context:
            return []
        pages_info = []
        try:
            for page in self._context.pages:
                try:
                    pages_info.append({
                        "title": page.title(),
                        "url": page.url
                    })
                except Exception:
                    pass
        except Exception as e:
            logger.debug(f"[Browser] Error enumerating pages: {e}")
        return pages_info

    def get_current_url(self) -> str:
        """Returns the current active page URL safely on the Playwright worker thread."""
        if not self._started:
            return ""
        try:
            return str(self.run_on_thread(self._get_current_url_impl) or "")
        except Exception:
            return ""

    def _get_current_url_impl(self) -> str:
        page = self._get_active_page()
        if page is None:
            return ""
        try:
            return str(page.url or "")
        except Exception:
            return ""

    def get_page_title(self) -> str:
        """Returns the current active page title safely on the Playwright worker thread."""
        if not self._started:
            return ""
        try:
            return str(self.run_on_thread(self._get_page_title_impl) or "")
        except Exception:
            return ""

    def _get_page_title_impl(self) -> str:
        page = self._get_active_page()
        if page is None:
            return ""
        try:
            return str(page.title() or "")
        except Exception:
            return ""

    def switch_to_tab(self, query: str) -> bool:
        """Switch to an existing tab matching title or url query."""
        if not self._started:
            if not self.start():
                return False
        try:
            return self.run_on_thread(self._switch_to_tab_impl, query)
        except Exception as e:
            logger.error(f"[Browser] Error switching tab: {e}")
            return False

    def _switch_to_tab_impl(self, query: Any) -> bool:
        if not self._context:
            return False
        pages = list(self._context.pages)
        q_str = str(query or "").strip()
        idx_candidate: Optional[int] = None
        if isinstance(query, int):
            idx_candidate = query
        elif q_str.isdigit():
            idx_candidate = int(q_str)
        elif q_str.lower().startswith("cdp_tab_") and q_str[8:].isdigit():
            idx_candidate = int(q_str[8:])
        if idx_candidate is not None and 0 <= idx_candidate < len(pages):
            try:
                pages[idx_candidate].bring_to_front()
                try:
                    from capabilities.browser.drivers.playwright_aria_adapter import get_aria_snapshot_registry
                    get_aria_snapshot_registry().invalidate_page(reason="switch_to_tab_index")
                except Exception:
                    pass
                return True
            except Exception as e:
                logger.error(f"[Browser] Failed to switch tab by index: {e}")
                return False
        query_lower = q_str.lower()
        try:
            for page in pages:
                if query_lower in page.title().lower() or query_lower in page.url.lower():
                    page.bring_to_front()
                    try:
                        from capabilities.browser.drivers.playwright_aria_adapter import get_aria_snapshot_registry
                        get_aria_snapshot_registry().invalidate_page(reason="switch_to_tab_query")
                    except Exception:
                        pass
                    logger.info(f"[Browser] Switched to tab: {page.title()} ({page.url})")
                    return True
        except Exception as e:
            logger.error(f"[Browser] Failed to switch tab: {e}")
        return False

    def open_new_tab(self, url: str) -> bool:
        """Open a new tab with the specified URL."""
        if not self._started:
            if not self.start():
                return False
        try:
            return self.run_on_thread(self._open_new_tab_impl, url)
        except Exception as e:
            logger.error(f"[Browser] Error opening new tab: {e}")
            return False

    def _open_new_tab_impl(self, url: str) -> bool:
        if not self._context:
            return False
        try:
            page = self._context.new_page()
            attach_page_safety_listeners(page)
            resolved = _NAMED_URLS.get(url.lower(), url)
            if resolved and resolved != "about:blank" and not resolved.startswith(("http://", "https://", "file://", "about:")):
                resolved = "https://" + resolved
            if resolved and resolved != "about:blank":
                page.goto(resolved, wait_until="domcontentloaded", timeout=15_000)
            page.bring_to_front()
            return True
        except Exception as e:
            logger.error(f"[Browser] Failed to open new tab: {e}")
            return False

    def create_tab(self, url: str = "about:blank") -> Dict[str, Any]:
        """Creates a new tab in the active browser context and returns metadata."""
        if not self._started:
            if not self.start():
                return {"success": False, "error": "Browser not connected"}
        try:
            return self.run_on_thread(self._create_tab_impl, url)
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def _create_tab_impl(self, url: str = "about:blank") -> Dict[str, Any]:
        if not self._context:
            return {"success": False, "error": "Browser context unavailable"}
        page = self._context.new_page()
        attach_page_safety_listeners(page)
        resolved = _NAMED_URLS.get(url.lower(), url)
        if resolved and resolved != "about:blank" and not resolved.startswith(("http://", "https://", "file://", "about:")):
            resolved = "https://" + resolved
        if resolved and resolved != "about:blank":
            page.goto(resolved, wait_until="domcontentloaded", timeout=15_000)
        page.bring_to_front()
        try:
            from capabilities.browser.drivers.playwright_aria_adapter import get_aria_snapshot_registry
            get_aria_snapshot_registry().invalidate_page(reason="create_tab")
        except Exception:
            pass
        idx = self._context.pages.index(page) if page in self._context.pages else 0
        return {
            "success": True,
            "tab_index": idx,
            "tab_id": f"cdp_tab_{idx}",
            "url": page.url,
            "title": page.title(),
        }

    def close_tab(self, query_or_index: Optional[Any] = None) -> bool:
        """Closes a matching tab (by index, URL, or title) or the active page."""
        if not self._started:
            return False
        try:
            return bool(self.run_on_thread(self._close_tab_impl, query_or_index))
        except Exception as exc:
            logger.error(f"[Browser] Error closing tab: {exc}")
            return False

    def _close_tab_impl(self, query_or_index: Optional[Any] = None) -> bool:
        if not self._context or not self._context.pages:
            return False
        pages = list(self._context.pages)
        target = None
        if query_or_index is None or query_or_index == "":
            target = pages[-1]
        elif isinstance(query_or_index, int) or (isinstance(query_or_index, str) and query_or_index.isdigit()):
            idx = int(query_or_index)
            if 0 <= idx < len(pages):
                target = pages[idx]
        elif isinstance(query_or_index, str) and query_or_index.lower().startswith("cdp_tab_") and query_or_index[8:].isdigit():
            idx = int(query_or_index[8:])
            if 0 <= idx < len(pages):
                target = pages[idx]
        else:
            q = str(query_or_index).lower()
            for p in pages:
                try:
                    if q in p.url.lower() or q in p.title().lower():
                        target = p
                        break
                except Exception:
                    pass
        if target is None:
            return False
        target.close()
        return True

    def capture_screenshot(
        self,
        path: Optional[str] = None,
        full_page: bool = False,
        scale: str = "css",
    ) -> Dict[str, Any]:
        """Captures an observational screenshot of the active page (in-memory by default)."""
        if not self._started:
            return {"success": False, "error": "Browser not connected"}
        try:
            return self.run_on_thread(self._capture_screenshot_impl, path, full_page, scale)
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def _capture_screenshot_impl(
        self,
        path: Optional[str] = None,
        full_page: bool = False,
        scale: str = "css",
    ) -> Dict[str, Any]:
        import base64
        page = self._get_active_page()
        if not page:
            return {"success": False, "error": "No active page"}
        shot_kwargs: Dict[str, Any] = {"full_page": full_page}
        if scale in ("css", "device"):
            shot_kwargs["scale"] = scale
        if path:
            shot_kwargs["path"] = path
            raw = page.screenshot(**shot_kwargs)
            raw_size = len(raw) if raw else (os.path.getsize(path) if os.path.isfile(path) else 0)
            return {
                "success": True,
                "path": path,
                "bytes": raw_size,
                "size_bytes": raw_size,
                "url": page.url,
                "title": page.title(),
                "coordinate_space": "css_viewport" if scale == "css" else "device_pixel",
                "screenshot_monotonic_ts": time.monotonic(),
            }
        # Default P1-C path: strictly in-memory PNG bytes, zero disk persistence
        raw = page.screenshot(**shot_kwargs)
        raw_bytes = bytes(raw or b"")
        return {
            "success": bool(raw_bytes),
            "path": None,
            "bytes": len(raw_bytes),
            "size_bytes": len(raw_bytes),
            "bytes_b64": base64.b64encode(raw_bytes).decode("ascii") if raw_bytes else "",
            "url": page.url,
            "title": page.title(),
            "coordinate_space": "css_viewport" if scale == "css" else "device_pixel",
            "screenshot_monotonic_ts": time.monotonic(),
        }

    def execute_intent(self, intent: Any) -> Any:
        """Executes a structured BrowserIntent via BrowserAutomationManager or BrowserCapabilityRegistry."""
        from capabilities.browser.session import BrowserSession
        from capabilities.browser.registry import BrowserCapabilityRegistry
        from capabilities.browser.intent import BrowserIntent, parse_browser_intent
        if isinstance(intent, dict):
            intent = BrowserIntent.from_dict(intent)
        elif isinstance(intent, str):
            parsed = parse_browser_intent(intent)
            if parsed:
                intent = parsed
            else:
                intent = BrowserIntent(action="OPEN_WEBSITE", site="generic", url=intent, raw_text=intent)

        # High-priority delegation to Phase 2 BrowserAutomationManager
        try:
            from capabilities.browser.drivers.automation_manager import BrowserAutomationManager
            bam = BrowserAutomationManager.get()
            if intent.action == "SEARCH_REPO":
                adapter = bam.adapter_registry.get_adapter("github")
                if adapter and hasattr(adapter, "search_repository"):
                    return adapter.search_repository(intent.query or intent.parameters.get("repository", ""))
            elif intent.action == "NAVIGATE_SECTION":
                adapter = bam.adapter_registry.get_adapter(intent.site)
                if adapter:
                    sec = intent.parameters.get("section", "") or intent.query or intent.parameters.get("query", "") or intent.parameters.get("target", "") or ""
                    return adapter.navigate_section(sec)
            elif intent.action == "SEARCH_BUS":
                adapter = bam.adapter_registry.get_adapter(intent.site)
                if adapter:
                    return adapter.search(
                        origin=intent.origin or intent.parameters.get("origin", ""),
                        destination=intent.destination or intent.parameters.get("destination", ""),
                        travel_date=intent.travel_date or intent.parameters.get("travel_date", "today")
                    )
        except Exception as exc:
            logger.debug(f"[BrowserController] BrowserAutomationManager delegation fallback: {exc}")


        session = BrowserSession.get_instance()
        registry = BrowserCapabilityRegistry.get_instance()
        capability = registry.resolve_capability(intent)
        return capability.execute(intent, session)


# ---------------------------------------------------------------------------
# Module-level convenience functions
# ---------------------------------------------------------------------------

def open_url(url: str) -> bool:
    """Open a URL or named site in the browser."""
    controller = BrowserController.get()
    ok = controller.open_url(url)
    _log_action("open_url", {"url": url}, ok)
    return ok


def search(engine: str, query: str) -> bool:
    """Search a query on the given engine."""
    controller = BrowserController.get()
    ok = controller.search(engine, query)
    _log_action("search", {"engine": engine, "query": query}, ok)
    return ok


def verify_url_opened(url: str) -> BrowserVerificationResult:
    """Deterministically verify whether a URL was opened."""
    controller = BrowserController.get()
    return controller.verify_url_opened(url)


def execute_intent(intent: Any) -> Any:
    """Execute a structured BrowserIntent via BrowserController."""
    return BrowserController.get().execute_intent(intent)


def execute_browser_command(text: str) -> Any:
    """Parses and executes a natural language browser command."""
    from capabilities.browser.intent import parse_browser_intent, BrowserIntent
    intent = parse_browser_intent(text)
    if not intent:
        intent = BrowserIntent(action="OPEN_WEBSITE", site="generic", url=text, raw_text=text)
    return BrowserController.get().execute_intent(intent)


def stop_browser() -> None:
    """Gracefully close the browser session."""
    BrowserController.get().stop()
    logger.info("[Browser] Session closed.")


def _log_action(action: str, params: dict, success: bool) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    status = "OK" if success else "FAIL"
    logger.info(f"[Browser][{ts}] {action} {params} => {status}")


__all__ = [
    "BrowserController",
    "BrowserVerificationResult",
    "BrowserWorkerThread",
    "CDP_ENDPOINT",
    "open_url",
    "search",
    "verify_url_opened",
    "execute_intent",
    "execute_browser_command",
    "stop_browser",
]
