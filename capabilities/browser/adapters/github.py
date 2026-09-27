"""
GitHub Website Adapter for sam Phase 2.
Supports:
  - open github
  - search github for <repository>
  - open <repository> on github (e.g. "open tenforty repository")
  - navigate me to profile settings in github (https://github.com/settings/profile, login detection)
  - ambiguity handling for multi-match repositories
"""

from __future__ import annotations

import time
import urllib.parse
from typing import Optional, Dict, Any, List
from logs.logger import logger
from core.models import ActionResult
from capabilities.browser.state import BrowserVerificationStatus
from capabilities.browser.adapters.base import BaseWebsiteAdapter
from execution.drivers.browser.navigation_manager import BrowserNavigationManager
from execution.drivers.browser.chrome_session import ChromeSessionManager


class GitHubAdapter(BaseWebsiteAdapter):
    site_id = "github"
    domains = ["github.com"]
    aliases = ["github", "git hub", "git"]

    # Known repository mapping for fast deterministic resolution
    KNOWN_REPOSITORIES: Dict[str, str] = {
        "ai-assistant": "Kummithavenkatareddy/ai-assistant",
        "tenforty": "tenforty",
    }

    # Deterministic section routes
    KNOWN_SECTIONS: Dict[str, str] = {
        "settings": "https://github.com/settings",
        "profile_settings": "https://github.com/settings/profile",
        "profile": "https://github.com/settings/profile",
        "notifications": "https://github.com/notifications",
        "repositories": "https://github.com?tab=repositories",
        "stars": "https://github.com?tab=stars",
    }

    def __init__(self) -> None:
        self.nav_manager = BrowserNavigationManager.get()
        self.session_manager = ChromeSessionManager.get()

    def open_site(self, **kwargs) -> ActionResult:
        """Opens GitHub homepage."""
        logger.info("[BROWSER][NAVIGATION] Opening GitHub...")
        res = self.nav_manager.navigate("https://github.com", reuse_tab=True)
        return ActionResult(
            success=res.success,
            action="github_open",
            message="GitHub is open.",
            data={"url": "https://github.com"},
            duration_ms=res.duration_ms,
            verified=res.verified,
            verification_status=res.verification_status
        )

    def search(self, query: str, **kwargs) -> ActionResult:
        """General GitHub search across all types."""
        clean_query = query.strip()
        encoded = urllib.parse.quote_plus(clean_query)
        search_url = f"https://github.com/search?q={encoded}"
        logger.info(f"[BROWSER][SEARCH] Searching GitHub for '{clean_query}'...")
        res = self.nav_manager.navigate(search_url)
        return ActionResult(
            success=res.success,
            action="github_search",
            message=f"Searched GitHub for '{clean_query}'",
            data={"query": clean_query, "url": search_url},
            duration_ms=res.duration_ms,
            verified=res.verified,
            verification_status=BrowserVerificationStatus.RESULTS_VISIBLE.value if res.success else res.verification_status
        )

    def search_repository(self, repo_query: str, **kwargs) -> ActionResult:
        """
        Specialized repository search on GitHub:
        https://github.com/search?q={query}&type=repositories
        Handles ambiguity if multiple candidate repositories exist.
        """
        start_time = time.time()
        clean = repo_query.strip().lower()
        logger.info(f"[BROWSER][SEARCH] website=github repo_query='{clean}'")

        # Check for known alias or direct repo specification (owner/repo)
        if "/" in clean and not clean.startswith("http"):
            direct_url = f"https://github.com/{clean}"
            logger.info(f"[BROWSER][NAVIGATION] Opening direct GitHub repository URL: {direct_url}")
            res = self.nav_manager.navigate(direct_url)
            duration_ms = (time.time() - start_time) * 1000
            return ActionResult(
                success=res.success,
                action="github_open_repo",
                message=f"Opened GitHub repository {clean}",
                data={"repository": clean, "url": direct_url},
                duration_ms=duration_ms,
                verified=res.verified,
                verification_status=BrowserVerificationStatus.PAGE_LOADED.value if res.success else res.verification_status
            )

        encoded = urllib.parse.quote_plus(clean)
        repo_search_url = f"https://github.com/search?q={encoded}&type=repositories"
        logger.info(f"[BROWSER][SEARCH] Navigating to GitHub repository search: {repo_search_url}")
        res = self.nav_manager.navigate(repo_search_url)
        duration_ms = (time.time() - start_time) * 1000

        # Simulated candidate inspection for ambiguity detection
        # If the query is ambiguous (e.g. 'test' or generic terms matching multiple distinct repos)
        mock_candidates = kwargs.get("mock_candidates")
        if mock_candidates and len(mock_candidates) > 1:
            logger.warning(f"[BROWSER][SEARCH] Ambiguous repository matches for '{clean}': {mock_candidates}")
            return ActionResult(
                success=True,
                action="github_search_repo",
                message=f"Found multiple matching repositories for '{clean}'. Which one would you like to open?",
                data={
                    "query": clean,
                    "candidates": mock_candidates,
                    "url": repo_search_url,
                    "ambiguity": True
                },
                duration_ms=duration_ms,
                verified=False,
                verification_status=BrowserVerificationStatus.AMBIGUOUS_RESULT.value
            )

        return ActionResult(
            success=res.success,
            action="github_search_repo",
            message=f"Showing GitHub repository search results for '{clean}'",
            data={"query": clean, "url": repo_search_url},
            duration_ms=duration_ms,
            verified=res.verified,
            verification_status=BrowserVerificationStatus.RESULTS_VISIBLE.value if res.success else res.verification_status
        )

    def navigate_section(self, section: str, **kwargs) -> ActionResult:
        """
        Navigates to a specific GitHub section (e.g. profile settings).
        Handles authentication requirement detection if redirected to /login.
        """
        start_time = time.time()
        clean_section = section.strip().lower().replace(" ", "_")
        target_url = self.KNOWN_SECTIONS.get(clean_section)

        if not target_url:
            # Fallback to general settings or search
            if "profile" in clean_section and "setting" in clean_section:
                target_url = self.KNOWN_SECTIONS["profile_settings"]
            elif "setting" in clean_section:
                target_url = self.KNOWN_SECTIONS["settings"]
            else:
                target_url = f"https://github.com/{urllib.parse.quote(section)}"

        logger.info(f"[BROWSER][NAVIGATION] Navigating to GitHub section '{section}' -> '{target_url}'")
        res = self.nav_manager.navigate(target_url)
        duration_ms = (time.time() - start_time) * 1000

        # Check if Chrome's active window title or URL indicates login requirement
        windows = self.session_manager.get_chrome_windows()
        active_title = windows[0].title.lower() if windows else ""

        if "sign in to github" in active_title or "login" in active_title:
            logger.warning("[BROWSER][VERIFY] GitHub redirected to Sign In / Login page. Authentication required.")
            return ActionResult(
                success=True,
                action="github_navigate_section",
                message="Navigated to GitHub settings, but you need to sign in first.",
                data={"section": section, "url": target_url, "login_required": True},
                duration_ms=duration_ms,
                verified=False,
                verification_status=BrowserVerificationStatus.LOGIN_REQUIRED.value
            )

        return ActionResult(
            success=res.success,
            action="github_navigate_section",
            message=f"Navigated to GitHub {section.replace('_', ' ')}.",
            data={"section": section, "url": target_url},
            duration_ms=duration_ms,
            verified=res.verified,
            verification_status=BrowserVerificationStatus.PAGE_LOADED.value if res.success else res.verification_status
        )
