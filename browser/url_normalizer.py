"""
Centralized URL normalization for Buddy.

Normalizes URLs from raw LLM outputs, user speech, markdown syntax,
and shorthand aliases into canonical URLs.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Optional

# Registry of named shortcuts
_NAMED_URLS: dict[str, str] = {
    "youtube":     "https://www.youtube.com",
    "github":      "https://www.github.com",
    "google":      "https://www.google.com",
    "gmail":       "https://mail.google.com",
    "maps":        "https://maps.google.com",
    "reddit":      "https://www.reddit.com",
    "twitter":     "https://www.twitter.com",
    "linkedin":    "https://www.linkedin.com",
    "prime":       "https://www.primevideo.com",
    "prime video": "https://www.primevideo.com",
    "primevideo":  "https://www.primevideo.com",
    "hotstar":     "https://www.hotstar.com",
    "jio hotstar": "https://www.hotstar.com",
    "jiohotstar":  "https://www.hotstar.com",
    "bookmyshow":  "https://in.bookmyshow.com",
    "bms":         "https://in.bookmyshow.com",
    "abhibus":     "https://www.abhibus.com",
    "redbus":      "https://www.redbus.in",
    "irctc":       "https://www.irctc.co.in",
}


def normalize_url(value: str) -> str:
    """
    Normalizes a given URL or web query string into a canonical URL.

    Supports:
    - Markdown links: `[https://example.com](https://example.com)` -> `https://example.com`
    - Markdown named links: `[Example](https://example.com)` -> `https://example.com`
    - Angle brackets: `<https://example.com>` -> `https://example.com`
    - Quoted URLs: `"https://example.com"` or `'https://example.com'` -> `https://example.com`
    - Bare domains: `example.com` or `www.example.com` -> `https://example.com`
    - Named shortcuts: `youtube` -> `https://www.youtube.com`, `github` -> `https://www.github.com`
    - Trailing safe punctuation and surrounding whitespace.

    Args:
        value: Raw URL or string.

    Returns:
        Canonical URL string.
    """
    if not value or not isinstance(value, str):
        return ""

    raw = value.strip()

    # 1. Extract from Markdown link syntax: [text](target_url)
    md_match = re.search(r'\[([^\]]*)\]\(([^)]+)\)', raw)
    if md_match:
        target_in_parens = md_match.group(2).strip()
        text_in_brackets = md_match.group(1).strip()
        # Prefer target in parens if it looks like a url or domain
        if re.search(r'^(?:https?://|[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})', target_in_parens):
            raw = target_in_parens
        elif re.search(r'^(?:https?://|[a-zA-Z0-9.-]+\.[a-zA-Z]{2,})', text_in_brackets):
            raw = text_in_brackets
        else:
            raw = target_in_parens

    # 2. Extract from standalone bracket or parenthesis: <url> or [url] or (url)
    if raw.startswith("<") and raw.endswith(">"):
        raw = raw[1:-1].strip()
    elif raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1].strip()
    elif raw.startswith("(") and raw.endswith(")"):
        raw = raw[1:-1].strip()

    # 3. Strip surrounding quotation marks (single, double, backticks)
    raw = raw.strip("\"'` ")

    # 4. Strip trailing punctuation that is not part of a valid URL path
    # e.g., trailing period, comma, semicolon, closing paren if unbalanced
    while raw and raw[-1] in ".,;:":
        raw = raw[:-1].strip()

    if raw.endswith(")") and "(" not in raw:
        raw = raw[:-1].strip()

    # 5. Check named shortcuts (case-insensitive)
    lower_raw = raw.lower()
    if lower_raw in _NAMED_URLS:
        return _NAMED_URLS[lower_raw]

    # 6. Prepend scheme if missing
    if not raw.startswith(("http://", "https://", "about:", "chrome://", "file://")):
        # If it looks like a domain (e.g. example.com, www.zeoranger.co.uk)
        if "." in raw and not raw.startswith("/"):
            raw = "https://" + raw
        else:
            # If no dot, check named urls again or default to https
            if lower_raw in _NAMED_URLS:
                return _NAMED_URLS[lower_raw]
            raw = "https://" + raw

    return raw
