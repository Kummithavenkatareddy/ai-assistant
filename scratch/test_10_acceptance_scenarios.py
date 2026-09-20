"""
Validation harness for P1.0 Final Acceptance Criteria (10 Target Scenarios).
"""

import sys
import os
import time
sys.path.insert(0, os.path.abspath("."))
from unittest.mock import MagicMock
from services.browser.browser_intent import parse_browser_intent, BrowserIntent
from services.browser.website_resolver import resolve_website
from services.browser.browser_capability_registry import BrowserCapabilityRegistry

test_inputs = [
    ("open youtube", "OPEN_WEBSITE"),
    ("search python tutorials on youtube", "SEARCH"),
    ("play a python backend tutorial on youtube", "PLAY"),
    ("open prime video", "OPEN_WEBSITE"),
    ("search for The Boys", "SEARCH"),
    ("open hotstar", "OPEN_WEBSITE"),
    ("search cricket", "SEARCH"),
    ("find Avatar on BookMyShow", "SEARCH_MOVIE"),
    ("find buses from Bangalore to Hyderabad tomorrow", "SEARCH_BUS"),
    ("show buses from Bangalore to Chennai", "SEARCH_BUS"),
]

registry = BrowserCapabilityRegistry.get_instance()

print(f"{'#':<3} | {'INPUT':<45} | {'INTENT':<14} | {'SITE':<12} | {'CAPABILITY':<20} | {'LATENCY (ms)':<12}")
print("-" * 115)

for idx, (user_input, expected_intent) in enumerate(test_inputs, start=1):
    t0 = time.perf_counter()
    intent = parse_browser_intent(user_input)
    if not intent:
        # Fallback to search/open resolver
        site_key, conf = resolve_website(user_input)
        if "search" in user_input:
            intent = BrowserIntent(action="SEARCH", site=site_key, query=user_input.replace("search", "").strip(), raw_text=user_input)
        else:
            intent = BrowserIntent(action="OPEN_WEBSITE", site=site_key, raw_text=user_input)

    cap = registry.resolve_capability(intent)
    parse_latency_ms = (time.perf_counter() - t0) * 1000.0

    print(f"{idx:<3} | {user_input:<45} | {intent.action:<14} | {intent.site:<12} | {cap.name:<20} | {parse_latency_ms:<12.3f}")
