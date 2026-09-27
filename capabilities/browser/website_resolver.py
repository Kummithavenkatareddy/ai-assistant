"""
Website Resolver for sam P1.0.

Deterministically resolves website identities and domain canonical URLs
without invoking heavy LLMs for standard site names and common aliases.
"""

from __future__ import annotations

from typing import Tuple, Optional, Dict
from logs.logger import logger

# Canonical site aliases mapping to internal site IDs
_SITE_ALIASES: Dict[str, str] = {
    # YouTube
    "youtube": "youtube",
    "yt": "youtube",
    "youtu.be": "youtube",
    "youtube.com": "youtube",
    "www.youtube.com": "youtube",

    # Amazon Prime Video
    "prime": "prime",
    "prime video": "prime",
    "primevideo": "prime",
    "amazon prime": "prime",
    "amazon prime video": "prime",
    "primevideo.com": "prime",
    "www.primevideo.com": "prime",

    # JioHotstar
    "hotstar": "hotstar",
    "jio hotstar": "hotstar",
    "jiohotstar": "hotstar",
    "disney hotstar": "hotstar",
    "disney+ hotstar": "hotstar",
    "hotstar.com": "hotstar",
    "www.hotstar.com": "hotstar",

    # BookMyShow
    "bookmyshow": "bookmyshow",
    "book my show": "bookmyshow",
    "bms": "bookmyshow",
    "bookmyshow.com": "bookmyshow",
    "in.bookmyshow.com": "bookmyshow",

    # AbhiBus
    "abhibus": "abhibus",
    "abhi bus": "abhibus",
    "abhibus.com": "abhibus",
    "www.abhibus.com": "abhibus",

    # redBus
    "redbus": "redbus",
    "red bus": "redbus",
    "redbus.in": "redbus",
    "www.redbus.in": "redbus",

    # IRCTC
    "irctc": "irctc",
    "irctc.co.in": "irctc",
    "train": "irctc",
    "railways": "irctc",

    # Search Engines
    "google": "google",
    "google.com": "google",
    "bing": "bing",
    "bing.com": "bing",
    "github": "github",
    "github.com": "github",
}

# Canonical entrypoint URLs
CANONICAL_URLS: Dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "prime": "https://www.primevideo.com",
    "hotstar": "https://www.hotstar.com",
    "bookmyshow": "https://in.bookmyshow.com",
    "abhibus": "https://www.abhibus.com",
    "redbus": "https://www.redbus.in",
    "irctc": "https://www.irctc.co.in",
    "google": "https://www.google.com",
    "bing": "https://www.bing.com",
    "github": "https://www.github.com",
    "gmail": "https://mail.google.com",
    "maps": "https://maps.google.com",
    "reddit": "https://www.reddit.com",
    "twitter": "https://www.twitter.com",
    "linkedin": "https://www.linkedin.com",
}


def resolve_website(text: str, default: str = "generic") -> Tuple[str, float]:
    """
    Resolves website key and confidence from a site name, alias, or URL.
    Returns:
        (site_key, confidence) e.g. ("youtube", 0.99)
    """
    if not text:
        return default, 0.0

    raw = text.strip().lower()

    # Exact alias match
    if raw in _SITE_ALIASES:
        site = _SITE_ALIASES[raw]
        logger.info(f"[BROWSER][SITE] resolved={site} confidence=1.0 from='{text}'")
        return site, 1.0

    # Domain match check in text
    for alias, site in _SITE_ALIASES.items():
        if alias in raw:
            logger.info(f"[BROWSER][SITE] resolved={site} confidence=0.95 (substring) from='{text}'")
            return site, 0.95

    # Contextual keywords
    if "movie" in raw or "tickets" in raw or "showtimes" in raw or "cinema" in raw:
        logger.info(f"[BROWSER][SITE] resolved=bookmyshow confidence=0.85 (context) from='{text}'")
        return "bookmyshow", 0.85

    if "bus" in raw or "buses" in raw:
        logger.info(f"[BROWSER][SITE] resolved=abhibus confidence=0.85 (context) from='{text}'")
        return "abhibus", 0.85

    if "train" in raw or "irctc" in raw:
        logger.info(f"[BROWSER][SITE] resolved=irctc confidence=0.85 (context) from='{text}'")
        return "irctc", 0.85

    if "video" in raw or "watch" in raw:
        logger.info(f"[BROWSER][SITE] resolved=youtube confidence=0.80 (context) from='{text}'")
        return "youtube", 0.80

    # Check if raw string is a URL
    if "." in raw or raw.startswith("http"):
        logger.info(f"[BROWSER][SITE] resolved=generic confidence=0.75 from='{text}'")
        return "generic", 0.75

    return default, 0.3


def get_canonical_url(site_key: str, fallback_url: Optional[str] = None) -> str:
    """Returns canonical home URL for registered website, or normalized fallback."""
    if site_key in CANONICAL_URLS:
        return CANONICAL_URLS[site_key]
    if fallback_url:
        from capabilities.browser.url_normalizer import normalize_url
        return normalize_url(fallback_url)
    return "https://www.google.com"
