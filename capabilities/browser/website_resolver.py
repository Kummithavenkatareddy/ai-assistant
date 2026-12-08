"""
Website Resolver for sam P1.0.

Deterministically resolves website identities and domain canonical URLs
without invoking heavy LLMs for standard site names and common aliases.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Tuple, Optional, Dict
from logs.logger import logger
from capabilities.browser.url_normalizer import normalize_url

# Search engines mapping
SEARCH_ENGINES: Dict[str, str] = {
    "google": "https://www.google.com",
    "bing": "https://www.bing.com",
    "duckduckgo": "https://duckduckgo.com",
}


def resolve_website(text: str, default: str = "generic") -> Tuple[str, float]:
    """
    Dynamically resolves website key and confidence from a site name, alias, or URL
    without static platform registries.
    Returns:
        (site_key, confidence) e.g. ("bookmyshow", 0.95)
    """
    if not text:
        return default, 0.0

    raw = text.strip().lower()

    # Search engines check
    if raw in SEARCH_ENGINES:
        return raw, 1.0

    # Domain check
    if "." in raw or raw.startswith(("http://", "https://")):
        clean_domain = re.sub(r"^https?://", "", raw).split("/")[0].replace("www.", "")
        logger.info(f"[BROWSER][SITE] resolved={clean_domain} confidence=0.95 from='{text}'")
        return clean_domain, 0.95

    # Generic clean platform name
    clean_name = re.sub(r"[^a-zA-Z0-9_\s-]", "", raw).strip()
    if clean_name:
        clean_name = "_".join(clean_name.split())
        logger.info(f"[BROWSER][SITE] resolved={clean_name} confidence=0.90 from='{text}'")
        return clean_name, 0.90

    return default, 0.3


def get_canonical_url(site_key: str, fallback_url: Optional[str] = None) -> str:
    """
    Returns entrypoint URL for search engine or dynamic platform discovery query.
    Avoids static hardcoded platform registries.
    """
    if not site_key:
        if fallback_url:
            return normalize_url(fallback_url)
        return "https://www.google.com"

    clean_key = site_key.strip().lower()

    if clean_key in SEARCH_ENGINES:
        return SEARCH_ENGINES[clean_key]

    if fallback_url:
        return normalize_url(fallback_url)

    # If it is a domain or URL, normalize directly
    if "." in clean_key or clean_key.startswith(("http://", "https://")):
        return normalize_url(clean_key)

    # Otherwise route to search engine query for dynamic discovery
    encoded = urllib.parse.quote_plus(site_key.strip())
    return f"https://www.google.com/search?q={encoded}"

