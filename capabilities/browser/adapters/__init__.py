"""
Website Adapters Package for sam Phase 2 Browser Automation.
"""

from capabilities.browser.adapters.base import BaseWebsiteAdapter
from capabilities.browser.adapters.registry import WebsiteAdapterRegistry

try:
    from capabilities.browser.adapters.youtube import YouTubeAdapter
except ImportError:
    YouTubeAdapter = None

__all__ = [
    "BaseWebsiteAdapter",
    "YouTubeAdapter",
    "WebsiteAdapterRegistry",
]

