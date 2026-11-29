"""
Platform Discovery and Website Verification Test Suite for SAM V2.
tests/execution/test_platform_discovery.py

Tests dynamic discovery of websites through search engine observation,
ad rejection, wrong candidate rejection, destination identity verification,
and clean handoff to context-aware BrowserTaskManager.
"""

from __future__ import annotations

import pytest
from unittest.mock import MagicMock

from contracts.browser import BrowserObservation, BrowserTaskStateEnum, BrowserActionResult
from capabilities.browser.discovery import (
    PlatformDiscovery,
    PlatformCandidate,
    PlatformDiscoveryResult,
    VerificationStatusEnum,
    get_platform_discovery,
)
from capabilities.browser.task_manager import BrowserTaskManager
from persistence.task_state_store import TaskStateStore



SEARCH_PAGE_BOOKMYSHOW_HTML = """
<!DOCTYPE html>
<html>
<head><title>BookMyShow - Google Search</title></head>
<body>
  <div id="search">
    <div class="g">
      <a href="https://in.bookmyshow.com" role="link">
        <h3>BookMyShow - Movie Tickets, Plays, Sports, Events</h3>
      </a>
      <div class="snippet">Book tickets for latest movies, concerts, and live events across India.</div>
    </div>
    <div class="g">
      <a href="https://en.wikipedia.org/wiki/BookMyShow" role="link">
        <h3>BookMyShow - Wikipedia</h3>
      </a>
      <div class="snippet">BookMyShow is an Indian online ticketing platform.</div>
    </div>
  </div>
</body>
</html>
"""

BOOKMYSHOW_LANDING_HTML = """
<!DOCTYPE html>
<html>
<head><title>Movie Tickets, Plays, Sports, Events | BookMyShow</title></head>
<body>
  <header>
    <h1>Welcome to BookMyShow</h1>
  </header>
  <main>
    <div class="search-bar">
      <input id="search_events" placeholder="Search for Movies, Events, Plays" value="" />
      <button id="btn_search" role="button">Search</button>
    </div>
  </main>
</body>
</html>
"""

BOOKMYSHOW_RESULTS_HTML = """
<!DOCTYPE html>
<html>
<head><title>Search Results - BookMyShow</title></head>
<body>
  <h2>Showing Movies in Bengaluru</h2>
  <div class="movie_card" id="movie_101">
    <h3>Interstellar (IMAX Evening Show)</h3>
    <button id="btn_select_101" role="button">Select Showtime 19:30</button>
  </div>
</body>
</html>
"""

BOOKMYSHOW_SEATS_HTML = """
<!DOCTYPE html>
<html>
<head><title>Select Seats - BookMyShow</title></head>
<body>
  <h2>Seat Layout</h2>
  <div class="seats">
    <button id="seat_A1" role="button">Seat A1 - Rs. 350</button>
    <button id="btn_proceed_details" role="button">Proceed to Booking</button>
  </div>
</body>
</html>
"""

BOOKMYSHOW_DETAILS_HTML = """
<!DOCTYPE html>
<html>
<head><title>Contact Details - BookMyShow</title></head>
<body>
  <form id="contact_form">
    <input id="email" placeholder="Email Address" value="" />
    <input id="phone" placeholder="Mobile Number" value="" />
    <button id="btn_review" role="button">Review Order</button>
  </form>
</body>
</html>
"""

BOOKMYSHOW_REVIEW_HTML = """
<!DOCTYPE html>
<html>
<head><title>Order Review - BookMyShow</title></head>
<body>
  <h2>Order Summary</h2>
  <p>Movie: Interstellar IMAX</p>
  <p>Seat: A1</p>
  <p>Total: Rs. 350</p>
  <button id="btn_pay" role="button">Proceed to Payment Gate</button>
</body>
</html>
"""

BOOKMYSHOW_PAYMENT_HTML = """
<!DOCTYPE html>
<html>
<head><title>Payment Gate - BookMyShow</title></head>
<body>
  <h2>Complete Your Payment</h2>
  <form id="pay_form">
    <input id="card_num" placeholder="Card Number" value="" />
    <input id="cvv" placeholder="CVV" value="" />
    <button id="submit_payment" role="button">Pay Rs. 350</button>
  </form>
</body>
</html>
"""

BOOKMYSHOW_CONFIRMED_HTML = """
<!DOCTYPE html>
<html>
<head><title>Booking Confirmed - BookMyShow</title></head>
<body>
  <h1>Booking Confirmed!</h1>
  <p>Booking ID: BMS-9918274</p>
  <p>Movie: Interstellar IMAX</p>
</body>
</html>
"""


@pytest.fixture
def fresh_store(tmp_path):
    db_file = str(tmp_path / "discovery_memory.db")
    return TaskStateStore(db_path=db_file)


@pytest.fixture
def task_manager(fresh_store):
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    mgr = BrowserTaskManager(state_store=fresh_store, observation_provider=TestBrowserObservationProvider())
    yield mgr



# ==============================================================================
# TEST 1: Open named platform -> search engine query -> observe -> select -> verify
# ==============================================================================
def test_1_platform_discovery_named_platform_to_task_manager(task_manager):
    """
    Verifies that when a user requests a named platform ('BookMyShow') without a URL:
    1. Search engine URL is dynamically constructed (NO static URL mapping).
    2. Search results page is observed and semantic candidates extracted.
    3. The official platform candidate is selected.
    4. Destination is opened and verified.
    5. Clean handoff to BrowserTaskManager.
    """
    discovery = PlatformDiscovery()

    # Verify that 'BookMyShow' is recognized as a platform name, NOT an explicit URL
    assert discovery.is_explicit_url("BookMyShow") is False

    # Mock engine that serves search results then landing page
    current_page = [
        (SEARCH_PAGE_BOOKMYSHOW_HTML, "https://www.google.com/search?q=BookMyShow", "BookMyShow - Google Search")
    ]
    navigated_urls = []

    def mock_navigate(url: str):
        navigated_urls.append(url)
        if "in.bookmyshow.com" in url:
            current_page[0] = (
                BOOKMYSHOW_LANDING_HTML,
                "https://in.bookmyshow.com",
                "Movie Tickets, Plays, Sports, Events | BookMyShow"
            )

    engine_mock = MagicMock()
    engine_mock.navigate = mock_navigate
    engine_mock.inspect_page = lambda: current_page[0]

    # Run discovery
    result = discovery.discover("BookMyShow", engine=engine_mock)

    # 1. Assert search engine was queried
    assert any("google.com/search?q=BookMyShow" in u for u in navigated_urls)

    # 2. Assert official site candidate was selected
    assert result.status == VerificationStatusEnum.VERIFIED
    assert result.domain == "in.bookmyshow.com"
    assert "bookmyshow.com" in result.url
    assert result.confidence >= 0.85
    assert result.candidate_chosen is not None
    assert result.candidate_chosen.domain == "in.bookmyshow.com"

    # 3. Clean handoff to BrowserTaskManager
    task = task_manager.create_task(
        goal="Book a movie ticket on BookMyShow",
        variables={"platform_url": result.url, "domain": result.domain},
        milestones=["SEARCH", "SELECT_SHOWTIME", "PAYMENT"],
    )
    assert task.status == BrowserTaskStateEnum.CREATED
    assert task.variables["domain"] == "in.bookmyshow.com"



# ==============================================================================
# TEST 2: Wrong search result rejection (forum/review blogs rejected)
# ==============================================================================
def test_2_wrong_search_result_rejection():
    """
    Verifies that search results pointing to forums, review blogs, or Q&A sites
    are penalized/rejected in favor of the official platform.
    """
    discovery = PlatformDiscovery()

    candidates = [
        PlatformCandidate(
            title="Is BookMyShow safe and legit? Reviews & Discussion",
            url="https://www.quora.com/is-bookmyshow-safe",
            domain="quora.com",
            snippet="User reviews and experiences with BookMyShow.",
            position=1,
            is_ad=False,
        ),
        PlatformCandidate(
            title="BookMyShow Alternatives and Similar Apps in 2026",
            url="https://techreview.com/alternatives-to-bookmyshow",
            domain="techreview.com",
            snippet="Top competing movie ticketing apps.",
            position=2,
            is_ad=False,
        ),
        PlatformCandidate(
            title="BookMyShow - Official Movie Tickets, Plays, Concerts",
            url="https://in.bookmyshow.com",
            domain="in.bookmyshow.com",
            snippet="Welcome to BookMyShow official ticket booking.",
            position=3,
            is_ad=False,
        ),
    ]

    # Score each candidate
    score_forum = discovery.score_candidate(candidates[0], "BookMyShow")
    score_review = discovery.score_candidate(candidates[1], "BookMyShow")
    score_official = discovery.score_candidate(candidates[2], "BookMyShow")

    assert score_official > score_forum
    assert score_official > score_review

    best = discovery.select_best_candidate(candidates, "BookMyShow")
    assert best is not None
    assert best.domain == "in.bookmyshow.com"
    assert best.position == 3  # Correctly bypassed positions 1 and 2


# ==============================================================================
# TEST 3: Advertisement result rejection
# ==============================================================================
def test_3_advertisement_result_rejection():
    """
    Verifies that sponsored ad links are strictly rejected even if at position 1.
    """
    discovery = PlatformDiscovery()

    candidates = [
        PlatformCandidate(
            title="Sponsored: Book Cheap Tickets Now 50% Off",
            url="https://googleads.g.doubleclick.net/aclk?sa=l&ai=fake_ad",
            domain="googleads.g.doubleclick.net",
            snippet="Discounted movie and event tickets.",
            position=1,
            is_ad=True,
        ),
        PlatformCandidate(
            title="Ad · Fake BookMyShow Discount Passes",
            url="https://scam-tickets-promo.com/bookmyshow",
            domain="scam-tickets-promo.com",
            snippet="Claim movie coupon codes.",
            position=2,
            is_ad=True,
        ),
        PlatformCandidate(
            title="BookMyShow - Movie Tickets, Plays, Sports",
            url="https://in.bookmyshow.com",
            domain="in.bookmyshow.com",
            snippet="Official BookMyShow portal.",
            position=3,
            is_ad=False,
        ),
    ]

    best = discovery.select_best_candidate(candidates, "BookMyShow")
    assert best is not None
    assert best.is_ad is False
    assert best.domain == "in.bookmyshow.com"
    assert best.position == 3


# ==============================================================================
# TEST 4: Unexpected redirect and blocked handling
# ==============================================================================
def test_4_unexpected_redirect_and_blocked_handling():
    """
    Verifies destination verification detects CAPTCHA/bot blocks and
    unexpected off-domain redirects.
    """
    discovery = PlatformDiscovery()

    # Scenario A: Destination blocked / CAPTCHA
    blocked_obs = BrowserObservation(
        url="https://in.bookmyshow.com/challenge",
        title="Access Denied - Security Check",
        visible_text_summary="Access Denied: Please solve the CAPTCHA to proceed. 403 Forbidden.",
    )
    status_blocked, conf_blocked, reason_blocked = discovery.verify_destination(blocked_obs, "BookMyShow")
    assert status_blocked == VerificationStatusEnum.BLOCKED
    assert conf_blocked == 0.0

    # Scenario B: Unexpected redirect away to unrelated destination
    candidate = PlatformCandidate(
        title="BookMyShow",
        url="https://in.bookmyshow.com",
        domain="in.bookmyshow.com",
        snippet="",
        position=1,
    )
    redirected_obs = BrowserObservation(
        url="https://unrelated-crypto-casino.com/landing",
        title="Play Online Casino Games Now",
        visible_text_summary="Claim your free spins and bonus tokens.",
    )
    status_redir, conf_redir, reason_redir = discovery.verify_destination(
        redirected_obs, "BookMyShow", expected_candidate=candidate
    )
    assert status_redir == VerificationStatusEnum.REDIRECTED
    assert conf_redir < 0.5


# ==============================================================================
# TEST 5: Explicit URL direct navigation
# ==============================================================================
def test_5_explicit_url_direct_navigation():
    """
    Verifies that explicit URLs and domain strings bypass search engine query
    and navigate directly.
    """
    discovery = PlatformDiscovery()

    # Check explicit URL recognizers
    assert discovery.is_explicit_url("https://in.bookmyshow.com") is True
    assert discovery.is_explicit_url("http://example.com/test") is True
    assert discovery.is_explicit_url("bookmyshow.com") is True
    assert discovery.is_explicit_url("www.redbus.in") is True
    assert discovery.is_explicit_url("Book a movie ticket") is False

    navigated_urls = []

    def mock_nav(url: str):
        navigated_urls.append(url)

    engine_mock = MagicMock()
    engine_mock.navigate = mock_nav
    engine_mock.inspect_page = lambda: (
        BOOKMYSHOW_LANDING_HTML,
        "https://in.bookmyshow.com",
        "BookMyShow - Official Website"
    )

    res = discovery.discover("https://in.bookmyshow.com", engine=engine_mock)

    assert res.status == VerificationStatusEnum.VERIFIED
    assert res.domain == "in.bookmyshow.com"
    # Search engine was NOT queried
    assert not any("google.com/search" in u for u in navigated_urls)
    assert navigated_urls == ["https://in.bookmyshow.com"]


# ==============================================================================
# TEST 6: Generic multi-step task after discovery
# ==============================================================================
def test_6_generic_multi_step_task_after_discovery(task_manager, fresh_store):
    """
    Full end-to-end integration:
    DISCOVERY -> SEARCH -> SELECT -> DETAILS -> REVIEW -> WAITING_FOR_USER -> RESUME -> CONFIRMATION
    """
    discovery = PlatformDiscovery()

    # Phase 1: Dynamic Discovery
    search_page = [
        (SEARCH_PAGE_BOOKMYSHOW_HTML, "https://www.google.com/search?q=BookMyShow", "BookMyShow - Google Search")
    ]

    def mock_disc_nav(url: str):
        if "in.bookmyshow.com" in url:
            search_page[0] = (BOOKMYSHOW_LANDING_HTML, "https://in.bookmyshow.com", "BookMyShow")

    disc_engine = MagicMock()
    disc_engine.navigate = mock_disc_nav
    disc_engine.inspect_page = lambda: search_page[0]

    disc_result = discovery.discover("BookMyShow", engine=disc_engine)
    assert disc_result.is_verified is True
    assert disc_result.domain == "in.bookmyshow.com"

    # Phase 2: Multi-step Browser Task Execution
    goal = "Book an IMAX movie ticket on BookMyShow for Interstellar"
    variables = {
        "movie": "Interstellar",
        "email": "user@example.com",
        "phone": "9876543210",
        "target_url": disc_result.url,
    }
    constraints = {"format": "IMAX"}
    milestones = ["SEARCH", "SELECT_OPTION", "DETAILS", "REVIEW", "PAYMENT", "CONFIRMATION"]

    task = task_manager.create_task(
        goal=goal,
        variables=variables,
        constraints=constraints,
        milestones=milestones,
    )
    assert task.status == BrowserTaskStateEnum.CREATED

    # Page progression mock
    active_page = [BOOKMYSHOW_LANDING_HTML]

    def mock_inspect():
        return (active_page[0], "https://in.bookmyshow.com", "BookMyShow")

    def mock_click(target, dom=None):
        t = str(target)
        el = dom.get_element_by_id(t) if dom else None
        target_name = ((el.attributes.get("id", "") + " " + el.name + " " + el.text) if el else t).lower()

        if "search" in target_name:
            active_page[0] = BOOKMYSHOW_RESULTS_HTML
        elif "101" in target_name or "select" in target_name:
            active_page[0] = BOOKMYSHOW_SEATS_HTML
        elif "seat" in target_name or "proceed" in target_name:
            active_page[0] = BOOKMYSHOW_DETAILS_HTML
        elif "review" in target_name or "btn_review" in target_name:
            active_page[0] = BOOKMYSHOW_REVIEW_HTML
        elif "pay" in target_name or "payment" in target_name:
            active_page[0] = BOOKMYSHOW_PAYMENT_HTML
        return BrowserActionResult(action="click", success=True, verified=True, dom_changed=True)

    def mock_type(target, val, dom=None):
        return BrowserActionResult(action="type", success=True, verified=True)

    task_engine = MagicMock()
    task_engine.inspect_page = mock_inspect
    task_engine.click = mock_click
    task_engine.type = mock_type

    # Execute task loop until user interaction gate (Payment)
    res = task_manager.execute_task_loop(task, max_steps=12, engine=task_engine)

    # Verify task safely paused at Payment
    assert task.status == BrowserTaskStateEnum.WAITING_FOR_USER
    assert res.data.get("waiting_for_user") is True
    assert task.pending_user_action is not None

    # Checkpoints persisted in SQLite
    cps = fresh_store.get_browser_checkpoints(task.task_id)
    assert len(cps) >= 2

    # Simulate user completing payment
    active_page[0] = BOOKMYSHOW_CONFIRMED_HTML

    # Resume original task
    resume_res = task_manager.resume_task(
        task_id=task.task_id,
        user_input="Payment Completed",
        engine=task_engine,
    )


    assert resume_res.verified is True
    assert resume_res.error is None
    loaded_ctx = fresh_store.load_browser_task_context(task.task_id)
    assert loaded_ctx is not None
    assert loaded_ctx.status == BrowserTaskStateEnum.SUCCEEDED
    assert "CONFIRMATION" in loaded_ctx.completed_milestones or loaded_ctx.current_milestone is None


