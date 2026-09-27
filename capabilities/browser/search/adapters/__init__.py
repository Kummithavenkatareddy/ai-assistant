"""
Website adapters package for sam.
"""

from capabilities.browser.search.adapters.youtube_adapter import YouTubeAdapter
from capabilities.browser.search.adapters.google_adapter import GoogleAdapter
from capabilities.browser.search.adapters.amazon_adapter import AmazonAdapter
from capabilities.browser.search.adapters.prime_video_adapter import PrimeVideoAdapter
from capabilities.browser.search.adapters.hotstar_adapter import HotstarAdapter
from capabilities.browser.search.adapters.bookmyshow_adapter import BookMyShowAdapter
from capabilities.browser.search.adapters.abhibus_adapter import AbhiBusAdapter

__all__ = [
    "YouTubeAdapter",
    "GoogleAdapter",
    "AmazonAdapter",
    "PrimeVideoAdapter",
    "HotstarAdapter",
    "BookMyShowAdapter",
    "AbhiBusAdapter",
]
