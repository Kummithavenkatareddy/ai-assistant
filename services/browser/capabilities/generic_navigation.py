"""
Generic Navigation Capability for Buddy P1.0.

Handles opening generic websites and canonical URLs with deduplication,
domain verification, and robust return contracts.
"""

from __future__ import annotations

import time
from typing import Optional
from logs.logger import logger

from core.models import ActionResult
from services.browser.browser_intent import BrowserIntent, BrowserAction
from services.browser.browser_session import BrowserSession
from services.browser.browser_verifier import BrowserVerifier
from services.browser.browser_result import create_browser_success, create_browser_failure, BrowserErrorType
from services.browser.website_resolver import get_canonical_url
from services.browser.browser_capability_registry import BrowserCapability
from browser.url_normalizer import normalize_url


class GenericNavigationCapability(BrowserCapability):
    """Fallback capability for navigating to any web URL."""

    @property
    def name(self) -> str:
        return "generic_navigation"

    @property
    def priority(self) -> int:
        return 10  # Baseline fallback

    def can_handle(self, intent: BrowserIntent) -> bool:
        return intent.action in (BrowserAction.OPEN_WEBSITE.value, BrowserAction.NAVIGATE.value)

    def execute(self, intent: BrowserIntent, session: BrowserSession) -> ActionResult:
        start_time = time.time()
        session.check_cancelled()

        # 1. Resolve Target URL
        target_url = intent.url or intent.parameters.get("target") or intent.parameters.get("url") or ""
        if not target_url and intent.site and intent.site != "generic":
            target_url = get_canonical_url(intent.site)
        elif not target_url:
            target_url = "https://www.google.com"

        resolved_url = normalize_url(target_url)
        logger.info(f"[BROWSER][NAVIGATION] Generic navigation target='{resolved_url}' (site={intent.site})")

        # 2. Navigate via BrowserSession
        ok = session.navigate_to(resolved_url)
        duration_ms = round((time.time() - start_time) * 1000.0, 1)

        if not ok:
            return create_browser_failure(
                action="browser_open",
                error_type=BrowserErrorType.NAVIGATION_FAILED.value,
                message=f"Failed to navigate to {resolved_url}",
                site=intent.site,
                duration_ms=duration_ms
            )

        # 3. Check for Friction State (Login/CAPTCHA)
        friction = session.detect_friction_state(session.active_page)
        if friction:
            msg = f"{intent.site.title()} requires authentication or bot verification."
            return create_browser_failure(
                action="browser_open",
                error_type=friction.value,
                message=msg,
                site=intent.site,
                duration_ms=duration_ms
            )

        # 4. Verify Domain
        domain = resolved_url.split("://")[-1].split("/")[0].replace("www.", "").lower()
        active_url = session.active_page.url if session.active_page else session.active_url
        verif_res = BrowserVerifier.verify_domain_match(domain, active_url)

        # Invariant: If navigation succeeded, unavailable verification does NOT fail the action
        is_verified = verif_res.verified
        verif_status = verif_res.verification_status if is_verified else "UNAVAILABLE"

        return create_browser_success(
            action="browser_open",
            message=f"Opened {intent.site.title()} ({resolved_url})",
            site=intent.site,
            data={"url": resolved_url, "domain": domain, "active_url": active_url},
            duration_ms=duration_ms,
            verified=is_verified,
            verification_status=verif_status
        )
