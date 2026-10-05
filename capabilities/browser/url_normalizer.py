"""
Centralized URL normalization for sam.

Normalizes URLs from raw LLM outputs, user speech, markdown syntax,
and shorthand aliases into canonical URLs.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Optional

def normalize_url(value: str) -> str:
    """
    Normalizes a given URL or web query string into a canonical URL.

    Supports:
    - Markdown links: `[https://example.com](https://example.com)` -> `https://example.com`
    - Markdown named links: `[Example](https://example.com)` -> `https://example.com`
    - Angle brackets: `<https://example.com>` -> `https://example.com`
    - Quoted URLs: `"https://example.com"` or `'https://example.com'` -> `https://example.com`
    - Bare domains: `example.com` or `www.example.com` -> `https://example.com`
    - Bare search terms or platform names: dynamically routed to search engine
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
    while raw and raw[-1] in ".,;:":
        raw = raw[:-1].strip()

    if raw.endswith(")") and "(" not in raw:
        raw = raw[:-1].strip()

    # 5. Prepend scheme if missing or route bare named platforms to search engine
    if not raw.startswith(("http://", "https://", "about:", "chrome://", "file://")):
        # If it looks like a domain (e.g. example.com, www.example.co.uk)
        if "." in raw and not raw.startswith("/"):
            raw = "https://" + raw
        else:
            # If no dot and no protocol, route to search engine query
            clean_term = urllib.parse.quote_plus(raw)
            return f"https://www.google.com/search?q={clean_term}"

    return raw

