"""
Unit and Integration Test Suite for Buddy P1.0 Browser Automation Engine.

Covers tests A through X:
A. open youtube
B. open youtube twice -> reuse session
C. youtube search
D. youtube search + result verification
E. youtube play matching result
F. open prime video
G. prime search
H. open hotstar
I. hotstar search
J. BookMyShow movie search
K. BookMyShow city handling
L. AbhiBus origin/destination/date parsing
M. redBus search
N. tomorrow date normalization
O. ambiguous city
P. login required
Q. captcha required
R. verification unavailable
S. ActionResult consistency
T. browser cancellation
U. browser task interruption
V. no coordinate clicking when CDP works
W. no vision when deterministic strategy works
X. no duplicate browser tabs unnecessarily
"""

import pytest
import time
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch, PropertyMock

from core.models import ActionResult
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
from services.browser.browser_capability_registry import BrowserCapabilityRegistry
from services.browser.capabilities.youtube import YouTubeCapability
from services.browser.capabilities.prime_video import PrimeVideoCapability
from services.browser.capabilities.hotstar import HotstarCapability
from services.browser.capabilities.bookmyshow import BookMyShowCapability
from services.browser.capabilities.abhibus import AbhiBusCapability
from services.browser.capabilities.redbus import RedBusCapability
from services.browser.capabilities.generic_navigation import GenericNavigationCapability
from services.browser.capabilities.generic_search import GenericSearchCapability
from browser.browser_controller import BrowserController, BrowserVerificationResult


# =========================================================================
# TEST A: Open YouTube
# =========================================================================
def test_a_open_youtube():
    """Verify opening YouTube via YouTubeCapability produces verified success."""
    cap = YouTubeCapability()
    intent = BrowserIntent(action="OPEN_WEBSITE", site="youtube")
    mock_session = MagicMock()
    mock_session.navigate_to.return_value = True
    mock_session.active_url = "https://www.youtube.com"

    res = cap.execute(intent, mock_session)

    assert res.success is True
    assert res.action == "browser_open"
    assert res.data["site"] == "youtube"
    assert res.verified is True
    assert res.verification_status in ("OK", "DOMAIN_MATCH")
    mock_session.navigate_to.assert_called_once_with("https://www.youtube.com")


# =========================================================================
# TEST B: Open YouTube twice -> reuse session
# =========================================================================
def test_b_open_youtube_twice_reuse_session():
    """Verify session deduplication reuses an active tab instead of creating duplicates."""
    session = BrowserSession()
    mock_context = MagicMock()
    mock_page1 = MagicMock()
    mock_page1.url = "https://www.youtube.com/watch?v=123"
    mock_context.pages = [mock_page1]

    session.context = mock_context
    session.active_page = mock_page1

    page, is_reused = session.find_or_reuse_tab("youtube.com")

    assert is_reused is True
    assert page == mock_page1
    mock_page1.bring_to_front.assert_called_once()
    mock_context.new_page.assert_not_called()


# =========================================================================
# TEST C: YouTube search
# =========================================================================
def test_c_youtube_search():
    """Verify executing YouTube search formats query and queries videos."""
    cap = YouTubeCapability()
    intent = BrowserIntent(action="SEARCH", site="youtube", query="python tutorials")
    mock_session = MagicMock()
    mock_session.navigate_to.return_value = True

    mock_page = MagicMock()
    mock_renderer = MagicMock()
    mock_renderer.locator.return_value.first.inner_text.return_value = "Python for Beginners - Full Course"
    mock_renderer.locator.return_value.first.get_attribute.return_value = "/watch?v=mock"
    mock_renderer.locator.return_value.first.is_visible.return_value = True
    mock_page.locator.return_value.all.return_value = [mock_renderer]
    mock_session.active_page = mock_page

    res = cap.execute(intent, mock_session)

    assert res.success is True
    assert res.action == "browser_search"
    assert res.data["query"] == "python tutorials"
    assert res.verified is True
    assert res.verification_status == "RESULTS_FOUND"


# =========================================================================
# TEST D: YouTube search result verification
# =========================================================================
def test_d_youtube_search_result_verification():
    """Verify state-based result polling detects result containers."""
    mock_page = MagicMock()
    mock_page.locator.return_value.count.return_value = 5

    verif = BrowserVerifier.verify_search_results(
        mock_page,
        container_selectors=["ytd-video-renderer"],
        query="python",
        timeout_sec=1.0
    )

    assert verif.verified is True
    assert verif.verification_status == "RESULTS_FOUND"
    assert verif["result_count"] == 5


# =========================================================================
# TEST E: YouTube play matching result
# =========================================================================
def test_e_youtube_play_matching_result():
    """Verify fuzzy selection ranks requested channel over generic first result."""
    cap = YouTubeCapability()
    intent = BrowserIntent(
        action="PLAY",
        site="youtube",
        query="Python tutorial",
        channel="freeCodeCamp"
    )
    mock_session = MagicMock()
    mock_session.navigate_to.return_value = True

    mock_page = MagicMock()
    # Candidate 1: Generic result
    r1 = MagicMock()
    r1_title = MagicMock()
    r1_title.inner_text.return_value = "Python in 100 Seconds"
    r1_title.get_attribute.return_value = "/watch?v=1"
    r1_ch = MagicMock()
    r1_ch.inner_text.return_value = "Fireship"
    r1_ch.is_visible.return_value = True

    # Candidate 2: Targeted channel match
    r2 = MagicMock()
    r2_title = MagicMock()
    r2_title.inner_text.return_value = "Python for Beginners"
    r2_title.get_attribute.return_value = "/watch?v=2"
    r2_ch = MagicMock()
    r2_ch.inner_text.return_value = "freeCodeCamp.org"
    r2_ch.is_visible.return_value = True

    def mock_loc(sel):
        m = MagicMock()
        if "title" in sel:
            m.first = r1_title
        else:
            m.first = r1_ch
        return m

    def mock_loc2(sel):
        m = MagicMock()
        if "title" in sel:
            m.first = r2_title
        else:
            m.first = r2_ch
        return m

    r1.locator.side_effect = mock_loc
    r2.locator.side_effect = mock_loc2

    mock_page.locator.return_value.all.return_value = [r1, r2]
    mock_session.active_page = mock_page

    res = cap.execute(intent, mock_session)

    assert res.success is True
    assert res.action == "browser_play"
    assert res.verified is True
    assert res.verification_status == "PLAYING"
    assert "freeCodeCamp" in res.data["channel"]


# =========================================================================
# TEST F: Open Prime Video
# =========================================================================
def test_f_open_prime_video():
    """Verify Prime Video home navigation and domain match."""
    cap = PrimeVideoCapability()
    intent = BrowserIntent(action="OPEN_WEBSITE", site="prime")
    mock_session = MagicMock()
    mock_session.navigate_to.return_value = True
    mock_session.active_url = "https://www.primevideo.com"

    res = cap.execute(intent, mock_session)

    assert res.success is True
    assert res.action == "browser_open"
    assert res.verified is True
    mock_session.navigate_to.assert_called_once_with("https://www.primevideo.com")


# =========================================================================
# TEST G: Prime search + Transaction Safeguard
# =========================================================================
def test_g_prime_search():
    """Verify Prime Video search discovery and safety check on Buy/Rent."""
    cap = PrimeVideoCapability()
    intent_search = BrowserIntent(action="SEARCH", site="prime", query="The Boys")
    mock_session = MagicMock()
    mock_session.navigate_to.return_value = True
    mock_session.detect_friction_state.return_value = None

    mock_page = MagicMock()
    mock_card = MagicMock()
    mock_card.inner_text.return_value = "The Boys - Season 4"
    mock_page.locator.return_value.all.return_value = [mock_card]
    mock_session.active_page = mock_page

    res = cap.execute(intent_search, mock_session)
    assert res.success is True
    assert res.verified is True
    assert "The Boys - Season 4" in res.data["titles"]

    # Transaction safeguard test
    intent_buy = BrowserIntent(action="SEARCH", site="prime", query="The Boys", raw_text="buy The Boys on prime")
    res_buy = cap.execute(intent_buy, mock_session)
    assert res_buy.success is False
    assert res_buy.error_type == BrowserErrorType.PERMISSION_REQUIRED.value


# =========================================================================
# TEST H: Open Hotstar
# =========================================================================
def test_h_open_hotstar():
    """Verify opening JioHotstar."""
    cap = HotstarCapability()
    intent = BrowserIntent(action="OPEN_WEBSITE", site="hotstar")
    mock_session = MagicMock()
    mock_session.navigate_to.return_value = True
    mock_session.active_url = "https://www.hotstar.com"

    res = cap.execute(intent, mock_session)

    assert res.success is True
    assert res.action == "browser_open"
    assert res.verified is True


# =========================================================================
# TEST I: Hotstar search + Subscription Safeguard
# =========================================================================
def test_i_hotstar_search():
    """Verify Hotstar content search and subscription transaction safeguard."""
    cap = HotstarCapability()
    intent = BrowserIntent(action="SEARCH", site="hotstar", query="cricket")
    mock_session = MagicMock()
    mock_session.navigate_to.return_value = True
    mock_session.detect_friction_state.return_value = None

    mock_page = MagicMock()
    mock_card = MagicMock()
    mock_card.inner_text.return_value = "ICC Cricket World Cup Highlights"
    mock_page.locator.return_value.all.return_value = [mock_card]
    mock_session.active_page = mock_page

    res = cap.execute(intent, mock_session)
    assert res.success is True
    assert res.verified is True

    # Subscription safeguard
    intent_sub = BrowserIntent(action="SEARCH", site="hotstar", query="cricket", raw_text="subscribe to hotstar")
    res_sub = cap.execute(intent_sub, mock_session)
    assert res_sub.success is False
    assert res_sub.error_type == BrowserErrorType.PERMISSION_REQUIRED.value


# =========================================================================
# TEST J: BookMyShow movie search + Booking Safeguard
# =========================================================================
def test_j_bookmyshow_movie_search():
    """Verify BookMyShow movie search and autonomous payment safeguard."""
    cap = BookMyShowCapability()
    intent = BrowserIntent(action="SEARCH_MOVIE", site="bookmyshow", query="Avatar", city="Bengaluru")
    mock_session = MagicMock()
    mock_session.navigate_to.return_value = True

    mock_page = MagicMock()
    mock_page.locator.return_value.first.is_visible.return_value = False
    mock_page.locator.return_value.all.return_value = [MagicMock()]
    mock_session.active_page = mock_page

    res = cap.execute(intent, mock_session)
    assert res.success is True
    assert res.data["movie"] == "Avatar"
    assert res.data["city"] == "Bengaluru"

    # Booking safeguard
    intent_pay = BrowserIntent(action="SEARCH_MOVIE", site="bookmyshow", query="Avatar", raw_text="book tickets for Avatar")
    res_pay = cap.execute(intent_pay, mock_session)
    assert res_pay.success is False
    assert res_pay.error_type == BrowserErrorType.PERMISSION_REQUIRED.value


# =========================================================================
# TEST K: BookMyShow city handling
# =========================================================================
def test_k_bookmyshow_city_handling():
    """Verify normalization of city aliases."""
    city_blr, ambig_blr = normalize_city("Bangalore")
    assert city_blr == "Bengaluru"
    assert ambig_blr is False

    city_bom, ambig_bom = normalize_city("Bombay")
    assert city_bom == "Mumbai"
    assert ambig_bom is False

    city_mad, ambig_mad = normalize_city("Madras")
    assert city_mad == "Chennai"
    assert ambig_mad is False


# =========================================================================
# TEST L: AbhiBus origin/destination/date parsing
# =========================================================================
def test_l_abhibus_origin_destination_date_parsing():
    """Verify parsing of 'find buses from Bangalore to Hyderabad tomorrow'."""
    cmd = "find buses from Bangalore to Hyderabad tomorrow"
    intent = parse_browser_intent(cmd)

    assert intent is not None
    assert intent.action == "SEARCH_BUS"
    assert intent.origin == "Bengaluru"
    assert intent.destination == "Hyderabad"

    tomorrow_expected = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    assert intent.travel_date == tomorrow_expected


# =========================================================================
# TEST M: redBus search + Safeguard
# =========================================================================
def test_m_redbus_search():
    """Verify redBus bus search and booking safeguard."""
    cap = RedBusCapability()
    intent = BrowserIntent(
        action="SEARCH_BUS",
        site="redbus",
        origin="Bengaluru",
        destination="Chennai",
        travel_date="2026-10-02"
    )
    mock_session = MagicMock()
    mock_session.navigate_to.return_value = True
    mock_session.detect_friction_state.return_value = None

    mock_page = MagicMock()
    mock_page.locator.return_value.all.return_value = [MagicMock(), MagicMock()]
    mock_session.active_page = mock_page

    res = cap.execute(intent, mock_session)
    assert res.success is True
    assert res.data["bus_count"] == 2

    # Safeguard test
    intent_book = BrowserIntent(action="SEARCH_BUS", site="redbus", raw_text="book the 8 PM bus")
    res_book = cap.execute(intent_book, mock_session)
    assert res_book.success is False
    assert res_book.error_type == BrowserErrorType.PERMISSION_REQUIRED.value


# =========================================================================
# TEST N: Date normalization
# =========================================================================
def test_n_tomorrow_date_normalization():
    """Verify deterministic calendar calculations for relative terms."""
    now = datetime(2026, 9, 20, 15, 0, 0)
    assert normalize_date("today", reference_date=now) == "2026-09-20"
    assert normalize_date("tomorrow", reference_date=now) == "2026-09-21"
    assert normalize_date("day after tomorrow", reference_date=now) == "2026-09-22"


# =========================================================================
# TEST O: Ambiguous city
# =========================================================================
def test_o_ambiguous_city():
    """Verify ambiguous or missing cities are flagged."""
    city, is_ambig = normalize_city("city")
    assert is_ambig is True

    city_empty, is_ambig_empty = normalize_city("")
    assert city_empty == ""


# =========================================================================
# TEST P: Login required friction
# =========================================================================
def test_p_login_required():
    """Verify detection of mandatory login pages."""
    session = BrowserSession()
    mock_page = MagicMock()
    mock_page.url = "https://in.bookmyshow.com/login"
    mock_page.title.return_value = "Sign In - BookMyShow"
    mock_page.evaluate.return_value = "sign in to continue to bookmyshow"

    err = session.detect_friction_state(mock_page)
    assert err == BrowserErrorType.LOGIN_REQUIRED


# =========================================================================
# TEST Q: CAPTCHA required friction
# =========================================================================
def test_q_captcha_required():
    """Verify detection of Cloudflare and CAPTCHA challenge screens."""
    session = BrowserSession()
    mock_page = MagicMock()
    mock_page.url = "https://www.example.com"
    mock_page.title.return_value = "Just a moment... Cloudflare"

    err = session.detect_friction_state(mock_page)
    assert err == BrowserErrorType.CAPTCHA_REQUIRED


# =========================================================================
# TEST R: Verification unavailable contract
# =========================================================================
def test_r_verification_unavailable():
    """
    Verify that when navigation succeeds but verification is unavailable,
    success=True, verified=False, verification_status='UNAVAILABLE'.
    Must NOT convert to action failure.
    """
    cap = GenericNavigationCapability()
    intent = BrowserIntent(action="OPEN_WEBSITE", site="generic", url="https://internal.test.local")
    mock_session = MagicMock()
    mock_session.navigate_to.return_value = True
    mock_session.detect_friction_state.return_value = None
    mock_session.active_page = None
    mock_session.active_url = ""

    res = cap.execute(intent, mock_session)

    assert res.success is True
    assert res.verified is False
    assert res.verification_status == "UNAVAILABLE"


# =========================================================================
# TEST S: ActionResult consistency
# =========================================================================
def test_s_actionresult_consistency():
    """Verify ActionResult maintains standard dictionary subclass shape and attributes."""
    res = create_browser_success(
        action="browser_search",
        message="Search completed",
        site="youtube",
        data={"query": "python", "result_count": 10},
        duration_ms=45.2,
        verified=True,
        verification_status="RESULTS_FOUND"
    )

    assert res.success is True
    assert res.action == "browser_search"
    assert res.data["site"] == "youtube"
    assert res.data["query"] == "python"
    assert res.duration_ms == 45.2
    assert res.execution_time == 0.045
    assert res.verified is True
    assert res.verification_status == "RESULTS_FOUND"
    assert res == "success"
    assert res["success"] is True


# =========================================================================
# TEST T: Browser cancellation
# =========================================================================
def test_t_browser_cancellation():
    """Verify session cancellation token interrupts running browser tasks."""
    session = BrowserSession()
    session.cancel()
    assert session.is_cancelled() is True

    with pytest.raises(InterruptedError):
        session.check_cancelled()

    session.reset_cancellation()
    assert session.is_cancelled() is False


# =========================================================================
# TEST U: Browser task interruption
# =========================================================================
def test_u_browser_task_interruption():
    """Verify task cancellation passes through ActionExecutor cleanly."""
    from services.action_executor import ActionExecutor
    mock_speech = MagicMock()
    executor = ActionExecutor(mock_speech)

    with patch("browser.browser_controller.execute_intent", side_effect=InterruptedError("Cancelled")):
        res = executor.execute({
            "action": "website_search",
            "parameters": {"site": "youtube", "query": "python"}
        })

        assert res.success is False
        assert res.error_type == "EXCEPTION"


# =========================================================================
# TEST V: No coordinate clicking when CDP works
# =========================================================================
def test_v_no_coordinate_clicking_when_cdp_works():
    """Verify that browser capabilities execute deterministically via locators without coordinate clicking."""
    cap = YouTubeCapability()
    intent = BrowserIntent(action="SEARCH", site="youtube", query="python")
    mock_session = MagicMock()
    mock_session.navigate_to.return_value = True

    mock_page = MagicMock()
    mock_renderer = MagicMock()
    mock_renderer.locator.return_value.first.inner_text.return_value = "Python Video"
    mock_renderer.locator.return_value.first.is_visible.return_value = True
    mock_page.locator.return_value.all.return_value = [mock_renderer]
    mock_session.active_page = mock_page

    with patch("automation.mouse_controller.MouseController.click") as mock_mouse_click:
        res = cap.execute(intent, mock_session)
        assert res.success is True
        mock_mouse_click.assert_not_called()


# =========================================================================
# TEST W: No vision when deterministic strategy works
# =========================================================================
def test_w_no_vision_when_deterministic_strategy_works():
    """Verify VisionManager is not invoked when deterministic browser capability succeeds."""
    cap = GenericSearchCapability()
    intent = BrowserIntent(action="SEARCH", site="google", query="weather")
    mock_session = MagicMock()
    mock_session.navigate_to.return_value = True
    mock_session.active_page = MagicMock()

    with patch("core.vision_manager.VisionManager.capture_and_analyze") as mock_vision:
        res = cap.execute(intent, mock_session)
        assert res.success is True
        mock_vision.assert_not_called()


# =========================================================================
# TEST X: No duplicate browser tabs unnecessarily
# =========================================================================
def test_x_no_duplicate_browser_tabs_unnecessarily():
    """Verify that opening an already-open site focuses the existing tab without new_page()."""
    session = BrowserSession()
    mock_context = MagicMock()
    mock_yt_page = MagicMock()
    mock_yt_page.url = "https://www.youtube.com/feed/trending"
    mock_context.pages = [mock_yt_page]
    session.context = mock_context
    session.active_page = mock_yt_page

    with patch.object(session, "ensure_connected", return_value=True):
        page, reused = session.find_or_reuse_tab("https://www.youtube.com")

        assert reused is True
        assert page == mock_yt_page
        mock_context.new_page.assert_not_called()
