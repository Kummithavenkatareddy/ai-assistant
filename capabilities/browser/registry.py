"""
Browser Capability Registry for sam P1.0.

Provides strategy pattern management for website-specific capabilities
with priority resolution and graceful fallback to generic browser operations.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import List, Dict, Optional, Type
from logs.logger import logger

from core.models import ActionResult
from capabilities.browser.intent import BrowserIntent
from capabilities.browser.session import BrowserSession
from execution.drivers.browser.controller import BrowserVerificationResult


class BrowserCapability(ABC):
    """Abstract interface defining website-specific or generic browser strategies."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique capability identifier (e.g. 'youtube', 'bookmyshow', 'generic_navigation')."""
        pass

    @property
    def priority(self) -> int:
        """Execution priority weight. Higher numbers are checked first."""
        return 50

    @abstractmethod
    def can_handle(self, intent: BrowserIntent) -> bool:
        """Returns True if this capability can fulfill the structured intent."""
        pass

    @abstractmethod
    def execute(self, intent: BrowserIntent, session: BrowserSession) -> ActionResult:
        """Executes the browser interaction strategy."""
        pass

    def verify(self, intent: BrowserIntent, session: BrowserSession) -> BrowserVerificationResult:
        """Performs state-based deterministic verification after execution."""
        return BrowserVerificationResult(verified=True, verification_status="OK", browser_running=True)


class BrowserCapabilityRegistry:
    """Registry managing all active browser automation capabilities."""

    _instance: Optional["BrowserCapabilityRegistry"] = None

    def __init__(self) -> None:
        self._capabilities: Dict[str, BrowserCapability] = {}

    @classmethod
    def get_instance(cls) -> "BrowserCapabilityRegistry":
        if cls._instance is None:
            cls._instance = cls()
            cls._instance._load_default_capabilities()
        return cls._instance

    def register(self, capability: BrowserCapability) -> None:
        self._capabilities[capability.name] = capability
        logger.info(f"[BROWSER][REGISTRY] Registered capability '{capability.name}' (priority={capability.priority})")

    def get_capability(self, name: str) -> Optional[BrowserCapability]:
        return self._capabilities.get(name)

    def resolve_capability(self, intent: BrowserIntent) -> BrowserCapability:
        """
        Resolves the best matching capability for the given intent.
        Sorted by capability priority descending. Falls back to generic capability.
        """
        sorted_caps = sorted(
            self._capabilities.values(),
            key=lambda cap: cap.priority,
            reverse=True
        )

        for cap in sorted_caps:
            try:
                if cap.can_handle(intent):
                    logger.info(f"[BROWSER][STRATEGY] Selected capability '{cap.name}' for site='{intent.site}' action='{intent.action}'")
                    return cap
            except Exception as e:
                logger.warning(f"[BROWSER][REGISTRY] Error in can_handle for '{cap.name}': {e}")

        # Fallback to generic search or generic navigation
        if intent.action in ("SEARCH", "SEARCH_MOVIE", "SEARCH_BUS", "SEARCH_TRAIN") and "generic_search" in self._capabilities:
            return self._capabilities["generic_search"]

        if "generic_navigation" in self._capabilities:
            return self._capabilities["generic_navigation"]

        raise RuntimeError("No suitable browser capability found in registry.")

    def _load_default_capabilities(self) -> None:
        """Loads and registers all default website and generic capabilities."""
        from capabilities.browser.generic.generic_navigation import GenericNavigationCapability
        from capabilities.browser.generic.generic_search import GenericSearchCapability
        from capabilities.browser.generic.youtube import YouTubeCapability
        from capabilities.browser.generic.prime_video import PrimeVideoCapability
        from capabilities.browser.generic.hotstar import HotstarCapability
        from capabilities.browser.generic.bookmyshow import BookMyShowCapability
        from capabilities.browser.generic.abhibus import AbhiBusCapability
        from capabilities.browser.generic.redbus import RedBusCapability

        self.register(YouTubeCapability())
        self.register(PrimeVideoCapability())
        self.register(HotstarCapability())
        self.register(BookMyShowCapability())
        self.register(AbhiBusCapability())
        self.register(RedBusCapability())
        self.register(GenericSearchCapability())
        self.register(GenericNavigationCapability())
