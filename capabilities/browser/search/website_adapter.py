"""
Website adapter contract for sam's browser automation.
Defines the standard interface for site-specific navigation, search, and capability verification.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import List, Optional, Any
from contracts.action_result import ActionResult


class WebsiteAdapter(ABC):
    """Abstract base class for deterministic website adapters."""

    site_id: str = "generic"
    domains: List[str] = []

    def matches_url(self, url: str) -> bool:
        """Returns True if the URL corresponds to this adapter's domains."""
        url_lower = url.lower()
        return any(d.lower() in url_lower for d in self.domains)

    def can_search(self) -> bool:
        """Returns True if this adapter supports in-page or query search."""
        return True

    @abstractmethod
    def search(self, query: str, **kwargs) -> ActionResult:
        """Executes a search operation for the given query."""
        raise NotImplementedError

    def navigate(self, path: str, **kwargs) -> ActionResult:
        """Navigates to a specific subpath or section on the website."""
        return ActionResult(
            success=False,
            action=f"{self.site_id}_navigate",
            message=f"Navigation to '{path}' is not supported for {self.site_id}.",
            verified=False,
            verification_status="CAPABILITY_NOT_SUPPORTED",
            error_type="CAPABILITY_NOT_SUPPORTED"
        )

    def verify_state(self, **kwargs) -> ActionResult:
        """Verifies current state of the page."""
        return ActionResult(
            success=True,
            action=f"{self.site_id}_verify",
            message="Verification unavailable.",
            verified=False,
            verification_status="UNAVAILABLE"
        )

    def health_check(self) -> bool:
        """Basic availability check."""
        return True
