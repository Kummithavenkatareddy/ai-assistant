"""
Website Adapters Package for Buddy Phase 2 Browser Automation.
"""

from browser.website_adapters.base import BaseWebsiteAdapter
from browser.website_adapters.youtube import YouTubeAdapter
from browser.website_adapters.github import GitHubAdapter
from browser.website_adapters.abhibus import AbhiBusAdapter
from browser.website_adapters.registry import WebsiteAdapterRegistry

__all__ = [
    "BaseWebsiteAdapter",
    "YouTubeAdapter",
    "GitHubAdapter",
    "AbhiBusAdapter",
    "WebsiteAdapterRegistry",
]
