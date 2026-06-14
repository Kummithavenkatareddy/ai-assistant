"""
Action executor for Buddy.

Application registry is loaded from config/apps.json — add new apps there
without touching this file.  AI logic lives in brain/; this module only
handles OS-level execution.
"""

import json
import os
import shutil
import subprocess
import webbrowser
from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote_plus

from logs.logger import logger

# ---------------------------------------------------------------------------
# App registry — loaded once at import time from config/apps.json
# ---------------------------------------------------------------------------

_APPS_JSON = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config", "apps.json",
)


@dataclass(frozen=True)
class AppEntry:
    """Represents a single entry in the app registry."""
    key: str            # lookup key, e.g. "chrome"
    display_name: str   # human-readable, e.g. "Google Chrome"
    exe: str            # executable name, e.g. "chrome.exe"
    args: list[str]     # extra CLI arguments, e.g. ["--remote-debugging-port=9222"]


def _load_registry() -> dict[str, AppEntry]:
    """Load and parse config/apps.json into a dict keyed by app name."""
    try:
        with open(_APPS_JSON, "r") as f:
            data = json.load(f)
        registry: dict[str, AppEntry] = {}
        for key, cfg in data.get("apps", {}).items():
            registry[key.lower()] = AppEntry(
                key=key.lower(),
                display_name=cfg.get("display_name", key.capitalize()),
                exe=cfg.get("exe", ""),
                args=cfg.get("args", []),
            )
        logger.info(f"App registry loaded: {list(registry.keys())}")
        return registry
    except FileNotFoundError:
        logger.error(f"App registry not found: {_APPS_JSON}")
        return {}
    except json.JSONDecodeError as exc:
        logger.error(f"Invalid JSON in app registry: {exc}")
        return {}


_REGISTRY: dict[str, AppEntry] = _load_registry()

# Platform → URL template mapping for searches
_SEARCH_URLS: dict[str, str] = {
    "youtube": "https://www.youtube.com/results?search_query={query}",
    "google":  "https://www.google.com/search?q={query}",
    "bing":    "https://www.bing.com/search?q={query}",
}


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------

def get_display_name(target: str) -> str:
    """Return the human-readable display name for an app key, or the key itself."""
    entry = _REGISTRY.get(target.lower())
    return entry.display_name if entry else target.capitalize()


def list_apps() -> list[str]:
    """Return all registered app keys."""
    return list(_REGISTRY.keys())


# ---------------------------------------------------------------------------
# Action functions
# ---------------------------------------------------------------------------

def open_app(target: str) -> bool:
    """
    Launch a Windows application using the app registry.

    Tries three strategies in order:
      1. shutil.which() — resolves the exe via PATH, then Popen it.
      2. subprocess.Popen with shell=True — lets Windows shell resolve it.
      3. Logs a warning and returns False.

    Args:
        target: Registry key (e.g. 'chrome', 'vscode').

    Returns:
        True on successful launch, False otherwise.
    """
    entry = _REGISTRY.get(target.lower())
    if entry is None:
        logger.warning(
            f"open_app: '{target}' not found in registry. "
            f"Available: {list(_REGISTRY.keys())}"
        )
        return False

    logger.info(
        f"[open_app] Launching '{entry.display_name}' "
        f"(exe={entry.exe!r})"
    )

    exe = entry.exe

    # Strategy 1 — resolve full path via PATH, then launch with optional args
    resolved = shutil.which(exe)
    if resolved:
        try:
            subprocess.Popen([resolved] + entry.args)
            logger.info(f"[open_app] Launched via PATH: {resolved!r} {entry.args}")
            return True
        except Exception as exc:
            logger.warning(f"[open_app] PATH launch failed: {exc}")

    # Strategy 2 — delegate to Windows shell (handles App Execution Aliases)
    try:
        cmd = [exe] + entry.args if entry.args else exe
        subprocess.Popen(cmd, shell=True)
        logger.info(f"[open_app] Launched via shell: {exe!r} {entry.args}")
        return True
    except Exception as exc:
        logger.error(f"[open_app] Shell launch failed for '{entry.display_name}': {exc}")

    return False


def close_app(target: str) -> bool:
    """
    Terminate a Windows application process using the registry exe name.

    Args:
        target: Registry key (e.g. 'chrome', 'vscode').

    Returns:
        True on success, False otherwise.
    """
    entry = _REGISTRY.get(target.lower())
    if entry is None:
        logger.warning(f"close_app: '{target}' not found in registry.")
        return False

    logger.info(f"[close_app] Terminating '{entry.display_name}' ({entry.exe})")
    try:
        subprocess.run(
            ["taskkill", "/f", "/im", entry.exe],
            check=True,
            capture_output=True,
        )
        logger.info(f"[close_app] '{entry.display_name}' terminated successfully.")
        return True
    except subprocess.CalledProcessError as exc:
        logger.error(f"[close_app] Failed to terminate '{entry.display_name}': {exc}")
        return False


def search(platform: str, query: str) -> bool:
    """
    Open a browser search on the given platform.

    Args:
        platform: Platform key (e.g. 'youtube', 'google', 'bing').
        query:    The search query string.

    Returns:
        True on success, False if the platform is unsupported.
    """
    logger.info(f"[search] platform={platform!r}, query={query!r}")
    url_template = _SEARCH_URLS.get(platform.lower())
    if url_template is None:
        logger.warning(f"[search] Unsupported platform: {platform!r}")
        return False
    try:
        url = url_template.format(query=quote_plus(query))
        webbrowser.open(url)
        logger.info(f"[search] Opened URL: {url!r}")
        return True
    except Exception as exc:
        logger.error(f"[search] Failed to open '{platform}' search: {exc}")
        return False


# ---------------------------------------------------------------------------
# Legacy compatibility
# ---------------------------------------------------------------------------

def open_chrome() -> bool:
    """Backwards-compatible wrapper — use open_app('chrome') directly."""
    return open_app("chrome")
