"""
Browser Automation Subsystem for Buddy P1.0.

Provides website-aware navigation, search, streaming, and booking capabilities.
"""

from services.browser.browser_intent import BrowserIntent, BrowserAction, parse_browser_intent
from services.browser.website_resolver import resolve_website, get_canonical_url
from services.browser.date_normalizer import normalize_date, normalize_city, parse_datetime_details
from services.browser.browser_session import BrowserSession
from services.browser.browser_verifier import BrowserVerifier, wait_until
from services.browser.browser_result import (
    BrowserTaskState,
    BrowserErrorType,
    create_browser_success,
    create_browser_failure
)
from services.browser.browser_capability_registry import (
    BrowserCapability,
    BrowserCapabilityRegistry
)

__all__ = [
    "BrowserIntent",
    "BrowserAction",
    "parse_browser_intent",
    "resolve_website",
    "get_canonical_url",
    "normalize_date",
    "normalize_city",
    "parse_datetime_details",
    "BrowserSession",
    "BrowserVerifier",
    "wait_until",
    "BrowserTaskState",
    "BrowserErrorType",
    "create_browser_success",
    "create_browser_failure",
    "BrowserCapability",
    "BrowserCapabilityRegistry",
]
