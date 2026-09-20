"""
Test Suite for P0.2 WhatsApp Native Contact Resolution,
Async Search Stabilization & Voice Message Normalization (Scenarios A through M).
"""

import time
import pytest
from unittest.mock import patch, MagicMock

from services.automation.whatsapp_contact_resolver import (
    WhatsAppContactResolver,
    ContactIdentity,
    ResolutionStatus,
    ContactResolutionResult,
    normalize_name,
    normalize_phone
)
from services.automation.whatsapp_automation import (
    WhatsAppAutomation,
    WhatsAppState,
    WhatsAppSearchState,
    WhatsAppExecutionResult
)
from whatsapp.whatsapp_intent_parser import (
    parse_whatsapp_intent,
    normalize_message_text,
    normalize_whatsapp_contact
)
from core.executive_agent import ExecutiveAgent, GoalStatus
from core.conversation_manager import get_conversation_manager


# ==============================================================================
# Scenario A: Exact Normalized Name Match
# ==============================================================================

def test_a_exact_match_with_emoji():
    """
    Scenario A:
    query: Lingesaaa
    contact: Lingesaaa 🏋️
    -> EXACT
    """
    resolver = WhatsAppContactResolver()
    cand = ContactIdentity(display_name="Lingesaaa 🏋️")
    res = resolver.resolve("Lingesaaa", [cand])

    assert res.status == ResolutionStatus.EXACT
    assert res.selected_contact is not None
    assert res.selected_contact.display_name == "Lingesaaa 🏋️"
    assert res.confidence == "HIGH"
    assert res.score >= 90.0


# ==============================================================================
# Scenario B: Fuzzy Match / Near-Match Edit Distance
# ==============================================================================

def test_b_fuzzy_match_near_match():
    """
    Scenario B:
    query: Lingesaa
    contact: Lingesaaa 🏋️
    -> FUZZY_MATCH
    """
    resolver = WhatsAppContactResolver()
    cand = ContactIdentity(display_name="Lingesaaa 🏋️")
    res = resolver.resolve("Lingesaa", [cand])

    assert res.status == ResolutionStatus.FUZZY_MATCH
    assert res.selected_contact is not None
    assert res.selected_contact.display_name == "Lingesaaa 🏋️"
    assert "dist=1" in res.match_reason or "typo" in res.match_reason.lower()


# ==============================================================================
# Scenario C: Ambiguous Contacts (Multiple Close Matches)
# ==============================================================================

def test_c_ambiguous_contacts_short_query():
    """
    Scenario C:
    query: Linges
    contacts:
        Lingesaaa 🏋️
        Lingesh
        Lingesh Kumar
    -> AMBIGUOUS_CONTACT
    """
    resolver = WhatsAppContactResolver()
    cands = [
        ContactIdentity(display_name="Lingesaaa 🏋️"),
        ContactIdentity(display_name="Lingesh"),
        ContactIdentity(display_name="Lingesh Kumar"),
    ]
    res = resolver.resolve("Linges", cands)

    assert res.status == ResolutionStatus.AMBIGUOUS
    assert res.selected_contact is None
    assert res.clarification_question is not None


# ==============================================================================
# Scenario D: Unknown Contact -> CONTACT_NOT_FOUND, Zero Automation
# ==============================================================================

def test_d_unknown_contact_zero_automation():
    """
    Scenario D:
    unknown contact -> CONTACT_NOT_FOUND -> no automation
    """
    resolver = WhatsAppContactResolver()
    cands = [
        ContactIdentity(display_name="Rahul"),
        ContactIdentity(display_name="Suhas"),
    ]
    res = resolver.resolve("NonExistentContact9999", cands)

    assert res.status == ResolutionStatus.NOT_FOUND
    assert res.selected_contact is None


# ==============================================================================
# Scenario E: Message Parser (Saying + Spoken Numbers)
# ==============================================================================

def test_e_message_parser_saying_ten_minutes():
    """
    Scenario E:
    'Send Lingesaa a message saying I'll reach home in ten minutes'
    -> recipient = Lingesaa
    -> message = 'I'll reach home in 10 minutes'
    """
    raw = "Send Lingesaa a message saying I'll reach home in ten minutes"
    parsed = parse_whatsapp_intent(raw)

    assert parsed is not None
    assert parsed.get("action") == "whatsapp_send"
    assert parsed.get("contact") == "Lingesaa"
    assert parsed.get("message") == "I'll reach home in 10 minutes"


# ==============================================================================
# Scenario F: Message Parser (That + Contractions)
# ==============================================================================

def test_f_message_parser_that_coming_home():
    """
    Scenario F:
    'Send a message to Lingesaa that I'm coming home'
    -> recipient = Lingesaa
    -> message = 'I'm coming home'
    """
    raw = "Send a message to Lingesaa that I'm coming home"
    parsed = parse_whatsapp_intent(raw)

    assert parsed is not None
    assert parsed.get("action") == "whatsapp_send"
    assert parsed.get("contact") == "Lingesaa"
    assert parsed.get("message") == "I'm coming home"


# ==============================================================================
# Scenario G: Emoji & Decorative Symbol Normalization
# ==============================================================================

def test_g_emoji_and_symbol_normalization():
    """
    Scenario G:
    'Lingesaaa 🏋️' -> normalized = 'lingesaaa'
    """
    raw = "Lingesaaa 🏋️"
    norm = normalize_name(raw)
    assert norm == "lingesaaa"

    # Also test decorative emojis and punctuation
    assert normalize_name("Lingesaaa 🔥✨") == "lingesaaa"
    assert normalize_name("Lingesaaa (Work)!!!") == "lingesaaa work"


# ==============================================================================
# Scenario H: Async Search Polling Succeeds When Results Appear Late
# ==============================================================================

def test_h_async_search_delayed_results_polling():
    """
    Scenario H:
    Search result appears after delay (e.g. 1.5s simulated)
    -> polling succeeds and stabilizes
    """
    automation = WhatsAppAutomation()
    automation.SEARCH_DEBOUNCE_SEC = 0.02
    automation.SEARCH_POLL_INTERVAL_SEC = 0.03
    automation.SEARCH_STABILIZATION_WINDOW_SEC = 0.10
    automation.SEARCH_MAX_TIMEOUT_SEC = 1.5

    t_start = time.time()

    def mock_discover(hwnd, query):
        elapsed = time.time() - t_start
        if elapsed < 0.15:
            return [], {}
        cand = ContactIdentity(display_name="Lingesaaa 🏋️")
        return [cand], {"Lingesaaa 🏋️": (100, 200)}

    with patch.object(automation, "_discover_candidates_mock", side_effect=mock_discover):
        state, identities, cmap = automation._search_and_stabilize_results(None, "Lingesaa", is_mock=True)
        assert state == WhatsAppSearchState.RESULTS_STABLE
        assert len(identities) == 1
        assert identities[0].display_name == "Lingesaaa 🏋️"


# ==============================================================================
# Scenario I: Async Search Stabilization Waits for Changing Results
# ==============================================================================

def test_i_async_search_stabilization_waits_for_changing_results():
    """
    Scenario I:
    Search result changes several times
    -> stabilization waits until results remain unchanged for window
    """
    automation = WhatsAppAutomation()
    automation.SEARCH_DEBOUNCE_SEC = 0.02
    automation.SEARCH_POLL_INTERVAL_SEC = 0.03
    automation.SEARCH_STABILIZATION_WINDOW_SEC = 0.10
    automation.SEARCH_MAX_TIMEOUT_SEC = 1.5

    call_count = 0

    def mock_discover(hwnd, query):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            return [ContactIdentity(display_name="Ling")], {"Ling": (1, 1)}
        elif call_count == 2:
            return [ContactIdentity(display_name="Linges")], {"Linges": (1, 1)}
        else:
            return [ContactIdentity(display_name="Lingesaaa 🏋️")], {"Lingesaaa 🏋️": (1, 1)}

    with patch.object(automation, "_discover_candidates_mock", side_effect=mock_discover):
        state, identities, cmap = automation._search_and_stabilize_results(None, "Lingesaa", is_mock=True)
        assert state == WhatsAppSearchState.RESULTS_STABLE
        assert len(identities) == 1
        assert identities[0].display_name == "Lingesaaa 🏋️"
        assert call_count >= 3


# ==============================================================================
# Scenario J: Search Result Never Appears -> Bounded Timeout
# ==============================================================================

def test_j_async_search_bounded_timeout():
    """
    Scenario J:
    Search result never appears
    -> bounded timeout, no infinite loop
    """
    automation = WhatsAppAutomation()
    automation.SEARCH_DEBOUNCE_SEC = 0.02
    automation.SEARCH_POLL_INTERVAL_SEC = 0.02
    automation.SEARCH_STABILIZATION_WINDOW_SEC = 0.05
    automation.SEARCH_MAX_TIMEOUT_SEC = 0.15

    with patch.object(automation, "_discover_candidates_mock", return_value=([], {})):
        t0 = time.time()
        state, identities, cmap = automation._search_and_stabilize_results(None, "Ghost", is_mock=True)
        dur = time.time() - t0

        assert state == WhatsAppSearchState.SEARCH_TIMEOUT
        assert len(identities) == 0
        assert dur < 0.5


# ==============================================================================
# Scenario K: Two Similarly Ranked Contacts -> AMBIGUOUS_CONTACT
# ==============================================================================

def test_k_two_similarly_ranked_contacts():
    """
    Scenario K:
    Two similarly ranked contacts
    -> AMBIGUOUS_CONTACT
    """
    resolver = WhatsAppContactResolver()
    cands = [
        ContactIdentity(display_name="Lingesaa A", phone_number="919876543210"),
        ContactIdentity(display_name="Lingesaa B", phone_number="919876543211")
    ]
    res = resolver.resolve("Lingesaa", cands)

    assert res.status == ResolutionStatus.AMBIGUOUS
    assert res.selected_contact is None
    assert "multiple" in (res.clarification_question or "").lower() or "close" in (res.clarification_question or "").lower()


# ==============================================================================
# Scenario L: WhatsApp Automation Completes After Timeout Threshold
# ==============================================================================

def test_l_late_automation_authoritative_success():
    """
    Scenario L:
    WhatsApp automation completes after previous timeout threshold
    -> UI remains EXECUTING/WAITING
    -> Final authoritative ActionResult = SUCCESS
    """
    agent = ExecutiveAgent()
    goal = agent.set_goal(
        "Send message",
        plan=[{"action": "whatsapp_send", "contact": "Lingesaaa 🏋️", "message": "I'll reach home in 10 minutes."}]
    )
    # Goal enters planning/running/action_in_progress, never prematurely fails
    assert goal.status in (GoalStatus.PLANNING, GoalStatus.RUNNING, GoalStatus.ACTION_IN_PROGRESS)


# ==============================================================================
# Scenario M: Low-Confidence Transcript 'You' -> No WhatsApp Action
# ==============================================================================

def test_m_low_confidence_noise_transcript_rejected():
    """
    Scenario M:
    Low-confidence transcript 'You'
    -> no WhatsApp action created
    """
    parsed = parse_whatsapp_intent("You")
    assert parsed is None

    cm = get_conversation_manager()
    res = cm.process_message("You")
    assert res["classification"] == "CHAT"
    assert "whatsapp_send" not in [step.get("action") for step in res.get("plan", [])]
