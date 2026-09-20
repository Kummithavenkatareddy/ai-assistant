"""
Optional Real Browser Test Harness for Buddy P1.0.

Only runs when RUN_LIVE_BROWSER_TESTS=1 is set in the environment.
Does NOT execute autonomous ticket purchases, payments, or bookings.
"""

import os
import pytest
from services.browser.browser_intent import BrowserIntent, parse_browser_intent
from services.browser.browser_session import BrowserSession
from services.browser.browser_capability_registry import BrowserCapabilityRegistry

LIVE_TESTS_ENABLED = os.getenv("RUN_LIVE_BROWSER_TESTS", "0") in ("1", "true", "True")

pytestmark = pytest.mark.skipif(
    not LIVE_TESTS_ENABLED,
    reason="Live browser tests skipped. Set RUN_LIVE_BROWSER_TESTS=1 to run."
)


@pytest.fixture(scope="module")
def browser_session():
    session = BrowserSession.get_instance()
    yield session


def test_live_youtube_search(browser_session):
    """Live verification of YouTube search and video card loading."""
    registry = BrowserCapabilityRegistry.get_instance()
    intent = BrowserIntent(action="SEARCH", site="youtube", query="python tutorial")
    cap = registry.resolve_capability(intent)

    result = cap.execute(intent, browser_session)
    assert result.success is True
    assert result.verified is True
    assert result.data["result_count"] > 0


def test_live_abhibus_bus_search(browser_session):
    """Live verification of AbhiBus search without committing booking."""
    registry = BrowserCapabilityRegistry.get_instance()
    intent = BrowserIntent(
        action="SEARCH_BUS",
        site="abhibus",
        origin="Bengaluru",
        destination="Hyderabad",
        travel_date="tomorrow"
    )
    cap = registry.resolve_capability(intent)

    result = cap.execute(intent, browser_session)
    assert result.success is True
    assert "Hyderabad" in result.data["destination"]
