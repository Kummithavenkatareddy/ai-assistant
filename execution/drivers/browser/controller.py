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
from capabilities.browser.url_normalizer import normalize_url

# ---------------------------------------------------------------------------
# URL registry — maps named shortcuts to full URLs
# ---------------------------------------------------------------------------

_NAMED_URLS: dict[str, str] = {
    "youtube":  "https://www.youtube.com",
    "github":   "https://www.github.com",
    "google":   "https://www.google.com",
    "gmail":    "https://mail.google.com",
    "maps":     "https://maps.google.com",
    "reddit":   "https://www.reddit.com",
    "twitter":  "https://www.twitter.com",
    "linkedin": "https://www.linkedin.com",
}

# Search engine URL templates
_SEARCH_ENGINES: dict[str, str] = {
    "google":  "https://www.google.com/search?q={query}",
    "youtube": "https://www.youtube.com/results?search_query={query}",
    "bing":    "https://www.bing.com/search?q={query}",
    "github":  "https://github.com/search?q={query}",
}

CDP_ENDPOINT = os.getenv("CHROME_CDP_URL", "http://localhost:9222")


class BrowserVerificationResult(dict):
    """
    Authoritative verification result for browser operations.
    Supports:
    - Dict access: res["verified"], res["verification_status"]
    - Attribute access: res.verified, res.verification_status
    - 2-tuple unpacking: verif_ok, verif_stat = verify_url_opened(...)
    """
    def __init__(self, verified: bool, verification_status: str, browser_running: bool = False, **kwargs):
        super().__init__(
            verified=verified,
            verification_status=verification_status,
            browser_running=browser_running,
            **kwargs
        )

    def __iter__(self):
        return iter((self["verified"], self["verification_status"]))

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"'BrowserVerificationResult' object has no attribute '{name}'")

    @property
    def verified(self) -> bool:
        return self.get("verified", False)

    @property
    def verification_status(self) -> str:
        return self.get("verification_status", "")

    @property
    def browser_running(self) -> bool:
        return self.get("browser_running", False)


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

    def start(self) -> bool:
        """
        Start Playwright and obtain a browser session.

        Returns True on success, False on failure.
        """
        return self.run_on_thread(self._start_impl)

    def _start_impl(self) -> bool:
        """
        RUNTIME_BROWSER_MODE: connects to existing Chrome via CDP.
        Never launches a separate Playwright-managed Chromium.

        Case A: Chrome exposes CDP -> connect.
        Case B: Chrome running, no CDP -> launch with CDP, preserve profile.
        Case C: Chrome not running -> launch Chrome (user's exe) with CDP.
        """
        if self._started:
            return True
        try:
            if not _HAS_PLAYWRIGHT_SYNC:
                logger.error("[Browser] Playwright not installed.")
                return False

            self._playwright = sync_playwright().start()

            # Case A: Try to connect to an existing Chrome via CDP
            if self._try_cdp_connect():
                logger.info("[Browser] Connected to existing Chrome via CDP.")
                self._via_cdp = True
                self._started = True
                return True

            # Cases B/C: Chrome may or may not be running — launch with CDP
            # preserving the user's actual Chrome profile
            from execution.drivers.browser.chrome_cdp_manager import (
                _is_chrome_running,
                _discover_active_profile,
                _launch_chrome_with_cdp,
            )

            chrome_running = _is_chrome_running()
            profile_dir = _discover_active_profile() or "Default"

            if chrome_running:
                logger.error(
                    f"[Browser] RUNTIME_BROWSER_MODE: Existing Chrome process found running without "
                    f"remote debugging enabled. Cannot safely attach to CDP without restarting Chrome with --remote-debugging-port=9222. "
                    f"Refusing to launch a second browser."
                )
                self._started = False
                if self._playwright:
                    try:
                        self._playwright.stop()
                    except Exception:
                        pass
                    self._playwright = None
                return False

            logger.info(
                f"[Browser] Chrome not running. "
                f"Launching Chrome with CDP (profile={profile_dir!r})."
            )

            launched = _launch_chrome_with_cdp(profile_dir=profile_dir)
            if not launched:
                logger.error(
                    "[Browser] RUNTIME_BROWSER_MODE: Could not launch Chrome with CDP. "
                    "Browser automation unavailable."
                )
                self._started = False
                if self._playwright:
                    try:
                        self._playwright.stop()
                    except Exception:
                        pass
                    self._playwright = None
                return False

            # Poll for CDP
            import time as _time
            for _ in range(12):
                _time.sleep(0.5)
                if self._try_cdp_connect():
                    logger.info("[Browser] Connected to Chrome via CDP after launch.")
                    self._via_cdp = True
                    self._started = True
                    return True

            # CDP still unreachable — RUNTIME_BROWSER_MODE does NOT fall back to chromium.launch()
            logger.error(
                "[Browser] RUNTIME_BROWSER_MODE: CDP not reachable after Chrome launch. "
                "Refusing to launch a separate Playwright Chromium (TEST_BROWSER_MODE guard). "
                "Check that Chrome can accept --remote-debugging-port=9222."
            )
            self._started = False
            if self._playwright:
                try:
                    self._playwright.stop()
                except Exception:
                    pass
                self._playwright = None
            return False

        except Exception as exc:
            logger.error(f"[Browser] Failed to start browser: {exc}")
            self._started = False
            self._context = None
            self._browser = None
            if self._playwright:
                try:
                    self._playwright.stop()
                except Exception:
                    pass
                self._playwright = None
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
        page = self._get_active_page()
        if page is None:
            logger.error(f"[BROWSER_ROUTER] LEGACY_BYPASS_BLOCKED open_url cannot proceed without active CDP page for {resolved!r}")
            return False
        try:
            page.goto(resolved, wait_until="domcontentloaded", timeout=15_000)
            logger.info(f"[FOREGROUND][ACTION] browser_open opened url={resolved!r} OK")
            return True
        except Exception as exc:
            logger.error(f"[Browser] open_url failed for {resolved!r}: {exc}")
            return False

    def verify_url_opened(self, url: str) -> BrowserVerificationResult:
        """
        Minimal deterministic verification:
        - browser process/window exists
        - target URL was issued successfully
        - if possible, CDP/browser state confirms target tab/url
        - otherwise retain successful OS-level result with verification status
        """
        norm_url = normalize_url(url)
        try:
            from execution.drivers.browser.chrome_window import ChromeController
            chrome = ChromeController.get()
            has_process = chrome.process_manager.is_chrome_running()
            verif_ok, verif_stat = chrome.verify_url_opened(norm_url)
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
            from execution.drivers.desktop.app_actions import find_pids_by_name
            pids = find_pids_by_name("chrome.exe")
            has_process = len(pids) > 0
        except Exception:
            has_process = True

        cdp_confirmed = False
        try:
            req = urllib.request.Request(f"{CDP_ENDPOINT}/json", headers={"User-Agent": "sam-Assistant"})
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
            from execution.drivers.browser.automation_controller import BrowserAutomationController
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
        try:
            from services.assistant_manager import assistant
            return assistant.speech
        except Exception:
            try:
                from services.speech_service import SpeechService
                return SpeechService()
            except Exception:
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

    def _try_cdp_connect(self) -> bool:
        """
        Attempt to connect to an already-running Chrome via CDP.
        Returns True on success, False if Chrome is not reachable.
        """
        try:
            self._browser = self._playwright.chromium.connect_over_cdp(CDP_ENDPOINT)
            contexts = self._browser.contexts
            self._context = contexts[0] if contexts else self._browser.new_context()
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

        try:
            from capabilities.browser.automation_session import get_session_registry
            reg = get_session_registry()
            if tab_id:
                for s in reg._sessions.values():
                    p = s.get_page(tab_id)
                    if p and hasattr(p, "goto"):
                        return p
            for s in reg._sessions.values():
                p = s.get_active_page()
                if p and hasattr(p, "goto"):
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
                if p and hasattr(p, "goto"):
                    return p
            if self._context.pages:
                return self._context.pages[-1]
            return self._context.new_page()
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

    def _switch_to_tab_impl(self, query: str) -> bool:
        if not self._context:
            return False
        query_lower = query.lower()
        try:
            for page in self._context.pages:
                if query_lower in page.title().lower() or query_lower in page.url.lower():
                    page.bring_to_front()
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
            resolved = _NAMED_URLS.get(url.lower(), url)
            if not resolved.startswith(("http://", "https://")):
                resolved = "https://" + resolved
            page.goto(resolved, wait_until="domcontentloaded", timeout=15_000)
            return True
        except Exception as e:
            logger.error(f"[Browser] Failed to open new tab: {e}")
            return False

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
            from execution.drivers.browser.automation_manager import BrowserAutomationManager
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
