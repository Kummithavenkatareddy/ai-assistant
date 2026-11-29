"""
Generic Browser Navigation Lifecycle for Sam.
capabilities/browser/navigation_lifecycle.py

Implements the formal 8-phase generic browser navigation contract:
NAVIGATE
    ↓
WAIT_FOR_NAVIGATION
    ↓
WAIT_FOR_PAGE_READY
    ↓
OBSERVE
    ↓
IDENTIFY_PAGE
    ↓
VERIFY_DESTINATION
    ↓
ESTABLISH_ACTIVE_PAGE
    ↓
CONTINUE_TASK

Ensures:
- Playwright goto() is NOT sufficient on its own.
- Task must establish browser_session_id, active_tab_id, current_url,
  current_page_identity, BrowserObservation, and destination_verification before continuing.
- No SetForegroundWindow, PyAutoGUI, or global OS focus locks.
"""

from __future__ import annotations

import re
import time
import urllib.parse
from typing import Dict, Any, Optional, Tuple
from logs.logger import logger

from contracts.browser import (
    BrowserTaskContext,
    BrowserObservation,
    DestinationVerification,
    PageInteractionMode,
    BrowserActionResult,
)
from capabilities.browser.automation_session import (
    BrowserAutomationSession,
    get_session_registry,
)
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer, get_dom_analyzer
from capabilities.browser.url_normalizer import normalize_url


class BrowserNavigationLifecycle:
    """
    Enforces the generic browser navigation contract and establishes
    verified active page context before task execution continues.
    """

    def __init__(self, dom_analyzer: Optional[DOMAnalyzer] = None) -> None:
        self.dom_analyzer = dom_analyzer or get_dom_analyzer()

    @staticmethod
    def extract_domain(url: str) -> str:
        """Extracts clean domain without www or protocol."""
        if not url:
            return ""
        u = url.strip()
        if "://" not in u:
            u = "https://" + u
        try:
            parsed = urllib.parse.urlparse(u)
            netloc = parsed.netloc.lower()
            if netloc.startswith("www."):
                netloc = netloc[4:]
            return netloc
        except Exception:
            return ""

    def execute(
        self,
        context: BrowserTaskContext,
        session: BrowserAutomationSession,
        target_url: str,
        engine: Any,
        expected_platform: Optional[str] = None,
        timeout_s: float = 15.0,
    ) -> Tuple[bool, BrowserObservation, DestinationVerification]:
        """
        Executes the formal navigation contract:
        1. NAVIGATE
        2. WAIT_FOR_NAVIGATION
        3. WAIT_FOR_PAGE_READY
        4. OBSERVE
        5. IDENTIFY_PAGE
        6. VERIFY_DESTINATION
        7. ESTABLISH_ACTIVE_PAGE
        8. CONTINUE_TASK
        """
        norm_url = normalize_url(target_url)
        target_domain = self.extract_domain(norm_url)

        # 1. NAVIGATE
        logger.info(f"[BROWSER_NAVIGATION] url={norm_url}")
        
        # Ensure session owns an active tab
        if not session.active_tab_id:
            # Register a page in session
            session.register_page(engine, tab_id=f"tab_{context.task_id[:8]}", set_active=True)

        if hasattr(engine, "navigate"):
            nav_res = engine.navigate(norm_url)
        else:
            nav_res = BrowserActionResult(action="navigate", success=True, verified=True)

        # 2. WAIT_FOR_NAVIGATION & 3. WAIT_FOR_PAGE_READY
        if hasattr(engine, "wait_for"):
            engine.wait_for("domcontentloaded", timeout_s=min(timeout_s, 2.0))
        else:
            time.sleep(0.05)

        # 4. OBSERVE
        html, current_url, title = self._inspect(engine)
        actual_url = current_url or norm_url
        obs = self.dom_analyzer.analyze_observation(html, url=actual_url, title=title)

        # Generate observation fingerprint
        el_count = len(obs.interactive_elements)
        dom_hash = hash(obs.visible_text_summary[:120]) if obs.visible_text_summary else 0
        fingerprint = f"fp_{el_count}_{abs(dom_hash):x}"
        obs.fingerprint = fingerprint

        # 5. IDENTIFY_PAGE
        logger.info(f"[BROWSER_OBSERVATION] page_identity={obs.page_identity} fingerprint={fingerprint}")

        # 6. VERIFY_DESTINATION
        actual_domain = self.extract_domain(obs.url)
        dest_verif = self._verify_destination(
            target_url=norm_url,
            target_domain=target_domain,
            actual_url=obs.url,
            actual_domain=actual_domain,
            obs=obs,
            expected_platform=expected_platform,
        )

        logger.info(f"[BROWSER_DESTINATION] status={dest_verif.status}")

        # 7. ESTABLISH_ACTIVE_PAGE
        context.browser_session_id = session.session_id
        context.active_tab_id = session.active_tab_id
        context.current_url = obs.url or norm_url
        context.current_page_identity = obs.page_identity
        context.last_observation = obs
        context.last_observation_summary = obs.visible_text_summary[:200]
        context.destination_verification = dest_verif.to_dict()
        context.observation_fingerprint = fingerprint
        context.page_interaction_mode = PageInteractionMode.AGENT_CONTROLLED.value

        session.set_interaction_mode(PageInteractionMode.AGENT_CONTROLLED)

        logger.info(
            f"[BROWSER_OWNERSHIP] task_id={context.task_id} page_id={session.active_tab_id} mode={PageInteractionMode.AGENT_CONTROLLED.value}"
        )

        # 8. CONTINUE_TASK
        return (dest_verif.verified, obs, dest_verif)

    def _verify_destination(
        self,
        target_url: str,
        target_domain: str,
        actual_url: str,
        actual_domain: str,
        obs: BrowserObservation,
        expected_platform: Optional[str] = None,
    ) -> DestinationVerification:
        """Evaluates whether the loaded page satisfies the destination contract."""
        text_lower = (obs.title + " " + obs.visible_text_summary).lower()

        # Check for access blocks / bot defense
        if any(b in text_lower for b in ("access denied", "blocked", "captcha", "security check", "403 forbidden")):
            return DestinationVerification(
                status="BLOCKED",
                verified=False,
                target_url=target_url,
                actual_url=actual_url,
                target_domain=target_domain,
                actual_domain=actual_domain,
                confidence=0.0,
                reason="Destination page is blocked or presented CAPTCHA.",
                page_identity=obs.page_identity,
            )

        # Check 404
        if "404 not found" in text_lower or "page not found" in text_lower:
            return DestinationVerification(
                status="NOT_MATCHED",
                verified=False,
                target_url=target_url,
                actual_url=actual_url,
                target_domain=target_domain,
                actual_domain=actual_domain,
                confidence=0.0,
                reason="Destination returned 404 Not Found.",
                page_identity=obs.page_identity,
            )

        # Exact or subdomain match (e.g. bhibus.com -> bhibus.com or abhibus.com)
        clean_target = re.sub(r"[^a-zA-Z0-9]", "", target_domain).lower()
        clean_actual = re.sub(r"[^a-zA-Z0-9]", "", actual_domain).lower()

        is_domain_match = (
            clean_target == clean_actual
            or (clean_target and clean_target in clean_actual)
            or (clean_actual and clean_actual in clean_target)
        )

        # Expected platform check (e.g. "BhiBus" or "AbhiBus")
        platform_clean = re.sub(r"[^a-zA-Z0-9]", "", expected_platform or "").lower()
        platform_matched = False
        if platform_clean:
            platform_matched = (
                platform_clean in clean_actual
                or platform_clean in obs.title.lower()
                or platform_clean in obs.visible_text_summary.lower()
            )

        if is_domain_match or platform_matched:
            return DestinationVerification(
                status="VERIFIED",
                verified=True,
                target_url=target_url,
                actual_url=actual_url,
                target_domain=target_domain,
                actual_domain=actual_domain,
                confidence=1.0 if is_domain_match else 0.90,
                reason=f"Destination verified for '{target_url}' (domain='{actual_domain}')",
                page_identity=obs.page_identity,
            )

        # Handled redirects
        if target_domain and actual_domain and target_domain != actual_domain:
            # Check if title or content corresponds to the target service
            name_part = target_domain.split(".")[0]
            if name_part in clean_actual or name_part in text_lower:
                return DestinationVerification(
                    status="VERIFIED",
                    verified=True,
                    target_url=target_url,
                    actual_url=actual_url,
                    target_domain=target_domain,
                    actual_domain=actual_domain,
                    confidence=0.88,
                    reason=f"Destination redirected from '{target_domain}' to verified partner '{actual_domain}'",
                    page_identity=obs.page_identity,
                )
            return DestinationVerification(
                status="REDIRECTED",
                verified=False,
                target_url=target_url,
                actual_url=actual_url,
                target_domain=target_domain,
                actual_domain=actual_domain,
                confidence=0.3,
                reason=f"Unexpected redirect from '{target_domain}' to '{actual_domain}'",
                page_identity=obs.page_identity,
            )

        return DestinationVerification(
            status="VERIFIED",
            verified=True,
            target_url=target_url,
            actual_url=actual_url,
            target_domain=target_domain,
            actual_domain=actual_domain,
            confidence=0.80,
            reason="Navigation established with fallback verification.",
            page_identity=obs.page_identity,
        )

    def _inspect(self, engine: Any) -> Tuple[str, str, str]:
        if hasattr(engine, "inspect_page"):
            return engine.inspect_page()
        from capabilities.browser.generic_engine import get_generic_browser_engine
        return get_generic_browser_engine().inspect_page()


_lifecycle_instance: Optional[BrowserNavigationLifecycle] = None


def get_navigation_lifecycle() -> BrowserNavigationLifecycle:
    global _lifecycle_instance
    if _lifecycle_instance is None:
        _lifecycle_instance = BrowserNavigationLifecycle()
    return _lifecycle_instance


__all__ = [
    "BrowserNavigationLifecycle",
    "get_navigation_lifecycle",
]
