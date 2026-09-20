"""
Browser Capability Registry for Buddy Phase 2.
Declares supported browser actions, constraints, and safety policies.
"""

from __future__ import annotations

from typing import Dict, Any, List
from logs.logger import logger


class BrowserCapability:
    """Provides metadata about supported browser tasks and safety constraints."""

    SUPPORTED_CAPABILITIES: List[str] = [
        "browser_open",
        "browser_navigate",
        "browser_search",
        "website_search",
        "youtube_search",
        "youtube_play",
        "github_open",
        "github_repo_search",
        "github_settings_navigate",
        "abhibus_bus_search",
        "profile_selection",
        "address_bar_navigation"
    ]

    GATED_SAFETY_CAPABILITIES: List[str] = [
        "ticket_booking",
        "payment_submission",
        "subscription_purchase",
        "credential_entry"
    ]

    @classmethod
    def is_supported(cls, capability_name: str) -> bool:
        return capability_name in cls.SUPPORTED_CAPABILITIES

    @classmethod
    def is_safety_gated(cls, capability_name: str) -> bool:
        return capability_name in cls.GATED_SAFETY_CAPABILITIES
