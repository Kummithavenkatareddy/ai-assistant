"""
Website Adapters Package for sam Phase 2 Browser Automation.
"""

from capabilities.browser.adapters.base import BaseWebsiteAdapter
from capabilities.browser.adapters.youtube import YouTubeAdapter
from capabilities.browser.adapters.github import GitHubAdapter
from capabilities.browser.adapters.abhibus import AbhiBusAdapter
from capabilities.browser.adapters.registry import WebsiteAdapterRegistry

__all__ = [
    "BaseWebsiteAdapter",
    "YouTubeAdapter",
    "GitHubAdapter",
    "AbhiBusAdapter",
    "WebsiteAdapterRegistry",
]
