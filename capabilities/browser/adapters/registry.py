"""
Website Adapter Registry for sam Phase 2 Browser Automation.
Resolves website names and aliases to their canonical definitions and adapters.
"""

from __future__ import annotations

from typing import Dict, Any, Optional, Tuple, Type
from logs.logger import logger
from capabilities.browser.adapters.base import BaseWebsiteAdapter
from capabilities.browser.adapters.youtube import YouTubeAdapter
from capabilities.browser.adapters.github import GitHubAdapter
from capabilities.browser.adapters.abhibus import AbhiBusAdapter


class WebsiteDefinition:
    def __init__(self, site_id: str, domain: str, aliases: list[str], default_url: str) -> None:
        self.site_id = site_id
        self.domain = domain
        self.aliases = aliases
        self.default_url = default_url


_REGISTRY: Dict[str, WebsiteDefinition] = {
    "youtube": WebsiteDefinition(
        site_id="youtube",
        domain="youtube.com",
        aliases=["youtube", "yt"],
        default_url="https://www.youtube.com"
    ),
    "github": WebsiteDefinition(
        site_id="github",
        domain="github.com",
        aliases=["github", "git hub", "git"],
        default_url="https://github.com"
    ),
    "amazon_prime": WebsiteDefinition(
        site_id="amazon_prime",
        domain="primevideo.com",
        aliases=["prime", "amazon prime", "prime video", "primevideo"],
        default_url="https://www.primevideo.com"
    ),
    "hotstar": WebsiteDefinition(
        site_id="hotstar",
        domain="hotstar.com",
        aliases=["hotstar", "jiohotstar", "disney hotstar"],
        default_url="https://www.hotstar.com"
    ),
    "bookmyshow": WebsiteDefinition(
        site_id="bookmyshow",
        domain="bookmyshow.com",
        aliases=["bookmyshow", "book my show", "bms"],
        default_url="https://in.bookmyshow.com"
    ),
    "abhibus": WebsiteDefinition(
        site_id="abhibus",
        domain="abhibus.com",
        aliases=["abhibus", "abhi bus"],
        default_url="https://www.abhibus.com"
    ),
    "redbus": WebsiteDefinition(
        site_id="redbus",
        domain="redbus.in",
        aliases=["redbus", "red bus"],
        default_url="https://www.redbus.in"
    ),
    "irctc": WebsiteDefinition(
        site_id="irctc",
        domain="irctc.co.in",
        aliases=["irctc"],
        default_url="https://www.irctc.co.in"
    ),
    "google": WebsiteDefinition(
        site_id="google",
        domain="google.com",
        aliases=["google", "web", "google search"],
        default_url="https://www.google.com"
    ),
}


class WebsiteAdapterRegistry:
    """Dispatches website operations to specialized adapters."""

    def __init__(self) -> None:
        self._adapters: Dict[str, BaseWebsiteAdapter] = {
            "youtube": YouTubeAdapter(),
            "github": GitHubAdapter(),
            "abhibus": AbhiBusAdapter(),
        }

    def resolve_website(self, query: str) -> Tuple[Optional[str], float]:
        """
        Resolves a user-provided site name or alias to a canonical site_id.
        Returns: (site_id, confidence)
        """
        if not query:
            return None, 0.0

        clean = query.lower().strip()
        # Direct key match
        if clean in _REGISTRY:
            return clean, 1.0

        # Alias match
        for site_id, defn in _REGISTRY.items():
            if clean in defn.aliases or clean == defn.domain:
                return site_id, 1.0
            for alias in defn.aliases:
                if alias in clean or clean in alias:
                    return site_id, 0.85

        return None, 0.0

    def get_adapter(self, site_id_or_query: str) -> Optional[BaseWebsiteAdapter]:
        """Returns the specialized adapter instance for the given site or alias."""
        site_id, conf = self.resolve_website(site_id_or_query)
        if site_id and site_id in self._adapters:
            return self._adapters[site_id]
        if site_id_or_query in self._adapters:
            return self._adapters[site_id_or_query]
        return None

    def get_definition(self, site_id_or_query: str) -> Optional[WebsiteDefinition]:
        """Returns the WebsiteDefinition for a site or alias."""
        site_id, _ = self.resolve_website(site_id_or_query)
        return _REGISTRY.get(site_id) if site_id else None
