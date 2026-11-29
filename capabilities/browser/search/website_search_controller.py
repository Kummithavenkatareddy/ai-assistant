"""
Website search controller.
Maintains a registry of website adapters and routes search commands to the appropriate site adapter.
"""

from __future__ import annotations

from typing import Dict, Optional, Any, List
from logs.logger import logger
from contracts.action_result import ActionResult
from capabilities.browser.search.website_adapter import WebsiteAdapter
from capabilities.browser.search.adapters import (
    YouTubeAdapter,
    GoogleAdapter,
    AmazonAdapter,
    PrimeVideoAdapter,
    HotstarAdapter,
    BookMyShowAdapter,
    AbhiBusAdapter,
)


class WebsiteSearchController:
    """Registry and dispatcher for website-specific search operations."""

    def __init__(self) -> None:
        self._adapters: Dict[str, WebsiteAdapter] = {}
        self._register_default_adapters()

    def _register_default_adapters(self) -> None:
        self.register_adapter(YouTubeAdapter())
        self.register_adapter(GoogleAdapter())
        self.register_adapter(AmazonAdapter())
        self.register_adapter(PrimeVideoAdapter())
        self.register_adapter(HotstarAdapter())
        self.register_adapter(BookMyShowAdapter())
        self.register_adapter(AbhiBusAdapter())

    def register_adapter(self, adapter: WebsiteAdapter) -> None:
        """Registers a website adapter."""
        self._adapters[adapter.site_id.lower()] = adapter
        for domain in adapter.domains:
            clean = domain.replace("www.", "").lower()
            self._adapters[clean] = adapter

    def get_adapter(self, site: str) -> Optional[WebsiteAdapter]:
        """Resolves adapter by site key or domain."""
        if not site:
            return None
        clean = site.lower().strip()
        # Direct match
        if clean in self._adapters:
            return self._adapters[clean]
        # Partial domain match
        for key, adapter in self._adapters.items():
            if clean in key or key in clean:
                return adapter
        return None

    def search(self, site: str, query: str, **kwargs) -> ActionResult:
        """
        Executes a deterministic search on the target website.
        """
        adapter = self.get_adapter(site)
        if adapter:
            logger.info(f"[WebsiteSearchController] Routing search to {adapter.site_id} for query='{query}'")
            return adapter.search(query, **kwargs)

        logger.info(f"[WebsiteSearchController] No specialized adapter for '{site}'. Routing via generic search.")
        from capabilities.browser.drivers.chrome_window import ChromeController
        import urllib.parse
        chrome = ChromeController.get()
        clean_site = site.strip() if site else ""
        search_term = f"{clean_site} {query}".strip() if clean_site not in ("google", "search", "web") else query.strip()
        encoded = urllib.parse.quote_plus(search_term)
        return chrome.navigate_url(f"https://www.google.com/search?q={encoded}")


    def get_supported_sites(self) -> List[str]:
        """Returns unique supported site IDs."""
        return sorted(list({a.site_id for a in self._adapters.values()}))
