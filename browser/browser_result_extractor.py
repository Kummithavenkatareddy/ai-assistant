"""
Browser Result Extractor for Buddy Phase 2.
Formats and returns structured results from browser operations and website workflows.
"""

from __future__ import annotations

from typing import Dict, Any, List, Optional
from logs.logger import logger


class BrowserResultExtractor:
    """Extracts structured entities and tabular records from browser workflow results."""

    _instance: Optional["BrowserResultExtractor"] = None

    @classmethod
    def get(cls) -> "BrowserResultExtractor":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def format_bus_results(
        self,
        origin: str,
        destination: str,
        date: str,
        buses: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Formats structured bus search results."""
        logger.info(f"[BROWSER][RESULT] Extracted {len(buses)} buses for {origin} -> {destination} on {date}")
        return {
            "website": "abhibus",
            "operation": "bus_search",
            "origin": origin,
            "destination": destination,
            "date": date,
            "count": len(buses),
            "results": buses
        }

    def format_repository_results(
        self,
        query: str,
        repositories: List[Dict[str, Any]],
        ambiguous: bool = False
    ) -> Dict[str, Any]:
        """Formats structured GitHub repository search results."""
        logger.info(f"[BROWSER][RESULT] Extracted {len(repositories)} repositories for query='{query}' (ambiguous={ambiguous})")
        return {
            "website": "github",
            "operation": "repository_search",
            "query": query,
            "count": len(repositories),
            "ambiguous": ambiguous,
            "repositories": repositories
        }

    def format_unsupported_site_result(self, site: str, url: str) -> Dict[str, Any]:
        """Formats safe manual-followup payload for sites without deep DOM automation."""
        return {
            "website": site,
            "url": url,
            "manual_followup_required": True,
            "message": f"Opened {site}. Please complete the specific form interaction directly."
        }
