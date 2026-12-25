"""Phase P1-B Dynamic UI State Tracking, Calendar, Autocomplete, SPA Wait & Interruption Tests.

Verifies:
1. Runtime-neutral immutable dynamic contracts & SAM_DYNAMIC_UI_STATE_TRACKER rollback toggle.
2. Autocomplete lifecycle (readonly triggers, detached portals, empty/no-results UNAVAILABLE_OR_ERROR).
3. Calendar lifecycle (multi-month navigation, disabled day DATE_UNAVAILABLE, month mismatch block, check-in/out order).
4. Interruptible SPA wait (aborts immediately on SafetyController emergency stop without mutating aria_snapshot).
5. Interruption classification (CAPTCHA/auth/consequential/unrecognized vs safe cookie banner, no blind Escape).
6. Duplicate-risk / irreversible OUTCOME_UNKNOWN enforcement + M3/H3 prompt optimization & token savings.
"""

from __future__ import annotations

import os
import threading
import time

import pytest

os.environ["TESTING"] = "1"

from capabilities.browser.context_builder import (
    BrowserContextBuilder,
    BrowserDecisionPromptBuilder,
    compute_semantic_form_state,
)
from capabilities.browser.decision_engine import DeterministicDecisionProvider
from capabilities.browser.drivers.playwright_aria_adapter import get_aria_snapshot_registry
from capabilities.browser.dynamic_ui_tracker import (
    DynamicUIStateTracker,
    build_action_execution_policy,
    classify_action_safety,
    classify_interruption,
    evaluate_calendar_state,
    normalize_failure_code,
    wait_for_semantic_transition,
)
from capabilities.browser.recovery import BrowserRecoveryManager, RecoveryStrategy
from capabilities.browser.task_manager import BrowserTaskManager
from capabilities.browser.validator import BrowserActionValidator
from config.settings import is_dynamic_ui_state_tracker_enabled
from contracts.browser import (
    ActionSafetyClass,
    BrowserAction,
    BrowserActionResult,
    BrowserActionType,
    BrowserFailureCode,
    BrowserObservation,
    BrowserTaskContext,
    BrowserTaskStateEnum,
    FieldLifecycleState,
    InterruptionCategory,
    SemanticElement,
)
from security.safety_controller import SafetyController, reset_safety_controller, set_safety_controller


def test_p1b_feature_flag_and_immutable_contracts(monkeypatch):
    monkeypatch.delenv("SAM_DYNAMIC_UI_STATE_TRACKER", raising=False)
    assert is_dynamic_ui_state_tracker_enabled() is True
    monkeypatch.setenv("SAM_DYNAMIC_UI_STATE_TRACKER", "0")
    assert is_dynamic_ui_state_tracker_enabled() is False
    monkeypatch.setenv("SAM_DYNAMIC_UI_STATE_TRACKER", "1")

    obs = BrowserObservation(
        observation_id="obs_1",
        url="https://example.test/search",
        browser_session_id="s1",
        tab_id="t1",
        document_epoch=4,
        safety_generation=9,
    )
    ctx = BrowserTaskContext(task_id="t1", goal="Search", variables={"origin": "Bengaluru"})
    fstate = compute_semantic_form_state(ctx, [], visible_text="")
    snap = DynamicUIStateTracker().evaluate(task_context=ctx, observation=obs, form_state=fstate, safety_generation=9)
    with pytest.raises(Exception):
        snap.active_slot = "hacked"  # type: ignore[misc]
    assert snap.safety_generation == 9
    assert snap.observation_epoch == 4


def test_p1b_calendar_wrong_month_navigation_and_disabled_date_rejection():
    elems = [
        SemanticElement(
            element_id="obs_5_e1",
            tag="button",
            role="button",
            widget_kind="custom_calendar",
            name="Date of Journey",
            aria_expanded=True,
        ),
        SemanticElement(
            element_id="obs_5_e2",
            tag="button",
            role="button",
            name="Next month",
            text="Next month",
            parent_context="Calendar dialog December 2026",
        ),
        SemanticElement(
            element_id="obs_5_e3",
            tag="button",
            role="gridcell",
            name="15",
            text="15",
            parent_context="Calendar dialog December 2026",
        ),
    ]
    ctx = BrowserTaskContext(
        task_id="cal_1",
        goal="Search buses from Bengaluru to Nellore on 2027-01-15",
        variables={"origin": "Bengaluru", "destination": "Nellore", "date": "2027-01-15"},
        current_milestone="INTERACT",
    )
    obs = BrowserObservation(
        observation_id="obs_5",
        url="https://bus.test/search",
        page_type="search",
        visible_text_summary="Calendar December 2026 14 15 16",
        interactive_elements=elems,
    )
    # Deterministic engine must navigate to next month, NOT click day 15 in December 2026
    dctx = BrowserContextBuilder().build(ctx, obs, retrieve_relevant_memories=False)
    # Force date slot next after origin/dest satisfied conceptually via direct matcher test:
    cal_dec = DeterministicDecisionProvider()._match_search_inputs(
        dctx.candidate_elements,
        {"date": "2027-01-15"},
    )
    assert cal_dec is not None
    assert cal_dec.action_type == BrowserActionType.CLICK
    assert cal_dec.target_id == "obs_5_e2"

    # Validator blocks clicking day 15 while December 2026 is visible
    vr_wrong_mo = BrowserActionValidator().validate_action(
        BrowserAction(action=BrowserActionType.CLICK, target="obs_5_e3", observation_id="obs_5"),
        obs,
        ctx,
    )
    assert vr_wrong_mo.is_valid is False
    assert vr_wrong_mo.reason == "CALENDAR_MONTH_MISMATCH"

    # Now advance header to January 2027 with day 15 disabled -> DATE_UNAVAILABLE
    obs_jan_dis = BrowserObservation(
        observation_id="obs_6",
        url="https://bus.test/search",
        page_type="search",
        visible_text_summary="Calendar January 2027",
        interactive_elements=[
            SemanticElement(
                element_id="obs_6_e3",
                tag="button",
                role="gridcell",
                name="15",
                text="15",
                enabled=True,
                attributes={"aria-disabled": "true"},
                parent_context="Calendar dialog January 2027",
            ),
        ],
    )
    vr_dis = BrowserActionValidator().validate_action(
        BrowserAction(action=BrowserActionType.CLICK, target="obs_6_e3", observation_id="obs_6"),
        obs_jan_dis,
        ctx,
    )
    assert vr_dis.is_valid is False
    assert vr_dis.reason == "DATE_UNAVAILABLE"

    # Check-out preceding check-in fails closed
    cal_ord = evaluate_calendar_state([], "", "2027-01-10", checkin_date_str="2027-01-15")
    assert cal_ord["day_unavailable"] is True
    assert cal_ord["failure_code"] == BrowserFailureCode.DATE_UNAVAILABLE.value


def test_p1b_interruption_classification_and_no_blind_escape():
    # 1. CAPTCHA never dismissed
    obs_cap = BrowserObservation(
        observation_id="obs_cap",
        url="https://site.test/check",
        page_type="captcha",
        visible_text_summary="Please complete reCAPTCHA to verify you are human",
        interactive_elements=[SemanticElement(element_id="obs_cap_e1", tag="button", role="button", name="Close", parent_context="dialog")],
    )
    cat, cand, _ = classify_interruption(obs_cap)
    assert cat == InterruptionCategory.CAPTCHA_REQUIRED
    assert cand is None
    rec_cap = BrowserRecoveryManager().evaluate_recovery(
        BrowserTaskContext(task_id="rc1", goal="Search", current_milestone="INTERACT"),
        BrowserAction(action=BrowserActionType.CLICK, target="obs_cap_e9"),
        "ELEMENT_OCCLUDED",
        obs_cap,
    )
    assert rec_cap.strategy == RecoveryStrategy.ASK_USER
    assert rec_cap.can_continue is False

    # 2. Unrecognized modal never gets blind Escape
    obs_unk = BrowserObservation(
        observation_id="obs_unk",
        url="https://site.test/app",
        dialogs=[{"open": True, "title": "System Configuration Notice"}],
        visible_text_summary="System Configuration Notice: choose an option",
        interactive_elements=[SemanticElement(element_id="obs_unk_e1", tag="button", role="button", name="Proceed", parent_context="dialog")],
    )
    rec_unk = BrowserRecoveryManager().evaluate_recovery(
        BrowserTaskContext(task_id="rc2", goal="Search", current_milestone="INTERACT"),
        BrowserAction(action=BrowserActionType.CLICK, target="obs_unk_e9"),
        "ELEMENT_OCCLUDED: intercepted pointer events",
        obs_unk,
    )
    assert rec_unk.action is None or rec_unk.action.action != BrowserActionType.PRESS_KEY

    # 3. Tracking opt-in ("Accept Cookies") is CONSEQUENTIAL (never auto-clicked); non-consenting Reject/Close is SAFE_TO_DISMISS
    obs_cookie_optin = BrowserObservation(
        observation_id="obs_ck_opt",
        url="https://site.test/app",
        dialogs=[{"open": True, "title": "Cookie Consent"}],
        visible_text_summary="We use cookies to improve experience",
        interactive_elements=[
            SemanticElement(element_id="obs_ck_e1", tag="button", role="button", name="Accept Cookies", parent_context="cookie banner dialog")
        ],
    )
    cat_ck_opt, cand_ck_opt, _ = classify_interruption(obs_cookie_optin)
    assert cat_ck_opt == InterruptionCategory.CONSEQUENTIAL
    assert cand_ck_opt is None

    obs_cookie_safe = BrowserObservation(
        observation_id="obs_ck_safe",
        url="https://site.test/app",
        dialogs=[{"open": True, "title": "Cookie Consent"}],
        visible_text_summary="We use cookies to improve experience",
        interactive_elements=[
            SemanticElement(element_id="obs_ck_e1", tag="button", role="button", name="Accept Cookies", parent_context="cookie banner dialog"),
            SemanticElement(element_id="obs_ck_e2", tag="button", role="button", name="Reject Optional", parent_context="cookie banner dialog"),
        ],
    )
    cat_ck, cand_ck, _ = classify_interruption(obs_cookie_safe)
    assert cat_ck == InterruptionCategory.SAFE_TO_DISMISS
    assert cand_ck and cand_ck["id"] == "obs_ck_e2"


def test_p1b_autocomplete_no_results_and_empty_error_state():
    ctx = BrowserTaskContext(
        task_id="ac_err",
        goal="Search buses from Atlantis to Moon",
        variables={"origin": "Atlantis", "destination": "Moon", "date": "2027-01-15"},
        active_field_slot="origin",
        last_action={"action": "type", "target": "obs_2_e1", "value": "Atlantis"},
        field_states={"origin": {"lifecycle_state": "PENDING_SUGGESTIONS", "is_autocomplete": True}},
    )
    obs = BrowserObservation(
        observation_id="obs_2",
        url="https://bus.test/",
        visible_text_summary="From Atlantis No suggestions found for Atlantis",
        interactive_elements=[
            SemanticElement(element_id="obs_2_e1", tag="input", role="combobox", widget_kind="typeahead_combobox", name="From", value="Atlantis", editable=True),
            SemanticElement(element_id="obs_2_e9", tag="button", role="button", widget_kind="button", name="Search Buses"),
        ],
    )
    dctx = BrowserContextBuilder().build(ctx, obs, retrieve_relevant_memories=False)
    assert dctx.form_state["field_lifecycle"]["origin"]["lifecycle_state"] == FieldLifecycleState.UNAVAILABLE_OR_ERROR.value
    assert dctx.form_state["submission_ready"] is False
    assert dctx.eligible_candidates[0]["action"] == "blocked"


def test_p1b_safety_interruptible_spa_wait_and_snapshot_preservation():
    sc = SafetyController(isolated=True)
    set_safety_controller(sc)
    try:
        reg = get_aria_snapshot_registry()
        reg.clear_all()
        epoch_before = reg.get_current_epoch(browser_session_id="s_wait", page_id="t_wait")

        class _SlowSpinnerCtrl:
            def run_on_thread(self, fn):
                return (False, "loading_in_progress")

        def _trigger_stop():
            time.sleep(0.12)
            sc.trigger_emergency_stop(source="test_p1b_wait", reason="stop_mid_wait")

        t = threading.Thread(target=_trigger_stop, daemon=True)
        t.start()
        t0 = time.monotonic()
        ready, reason = wait_for_semantic_transition(
            _SlowSpinnerCtrl(),
            "loading_settled",
            timeout_s=2.5,
            poll_interval_s=0.04,
            safety_generation=sc.safety_generation,
            browser_session_id="s_wait",
        )
        elapsed = time.monotonic() - t0
        t.join(timeout=1.0)
        assert ready is False
        assert "SAFETY_BLOCKED" in reason
        assert elapsed < 1.0
        assert reg.get_current_epoch(browser_session_id="s_wait", page_id="t_wait") == epoch_before
    finally:
        reset_safety_controller()


def test_p1b_duplicate_risk_action_classification_and_failure_taxonomy():
    submit_el = SemanticElement(element_id="obs_1_e4", tag="button", role="button", name="Apply Coupon")
    pay_el = SemanticElement(element_id="obs_1_e5", tag="button", role="button", name="Pay Now")
    search_el = SemanticElement(element_id="obs_1_e6", tag="button", role="button", name="Search Buses")

    assert classify_action_safety(BrowserAction(action=BrowserActionType.CLICK, target="obs_1_e4"), element=submit_el) == ActionSafetyClass.DUPLICATE_RISK
    assert classify_action_safety(BrowserAction(action=BrowserActionType.CLICK, target="obs_1_e5"), element=pay_el) == ActionSafetyClass.IRREVERSIBLE
    assert classify_action_safety(BrowserAction(action=BrowserActionType.CLICK, target="obs_1_e6"), element=search_el) == ActionSafetyClass.REVERSIBLE

    pol = build_action_execution_policy(BrowserAction(action=BrowserActionType.CLICK, target="obs_1_e4"), element=submit_el)
    assert pol.allow_blind_retry is False
    assert pol.max_retries == 0

    assert normalize_failure_code("CALENDAR_MONTH_MISMATCH") == BrowserFailureCode.POSTCONDITION_NOT_MET
    assert normalize_failure_code("DATE_UNAVAILABLE: disabled") == BrowserFailureCode.DATE_UNAVAILABLE
    assert normalize_failure_code("PENDING_AUTOCOMPLETE_SELECTION") == BrowserFailureCode.AUTOCOMPLETE_PENDING
    assert normalize_failure_code("STALE_SNAPSHOT_GENERATION") == BrowserFailureCode.STALE_SNAPSHOT


def test_p1b_prompt_compaction_and_m3_h3_guidance():
    # M3 guidance + prompt token reduction
    ctx_m3 = BrowserTaskContext(
        task_id="p1b_m3",
        goal="Search buses from Bengaluru to Nellore on 2027-01-01",
        variables={"origin": "Bengaluru", "destination": "Nellore", "date": "2027-01-01"},
        active_field_slot="origin",
        last_action={"action": "fill", "target": "obs_2_e1", "value": "Bengaluru", "success": True},
        field_states={"origin": {"lifecycle_state": "PENDING_SUGGESTIONS", "is_autocomplete": True}},
    )
    obs_m3 = BrowserObservation(
        observation_id="obs_2",
        url="https://bus.test/",
        page_type="search",
        visible_text_summary="From Bengaluru To Search",
        interactive_elements=[
            SemanticElement(element_id="obs_2_e1", tag="input", role="combobox", widget_kind="typeahead_combobox", name="From", value="Bengaluru", editable=True),
            SemanticElement(element_id="obs_2_e2", tag="input", role="combobox", widget_kind="typeahead_combobox", name="To", value="", editable=True),
        ],
    )
    dctx_m3 = BrowserContextBuilder().build(ctx_m3, obs_m3, retrieve_relevant_memories=False)
    prompt_m3 = BrowserDecisionPromptBuilder.build_prompt(dctx_m3)
    assert "[EMPTY INPUT - fill before submitting]" not in prompt_m3
    assert "action.type='wait', element_id='obs_2'" in prompt_m3
    assert "APPROVAL: {}" not in prompt_m3
    assert "[UNTRUSTED_WEBPAGE_DATA" in prompt_m3
    assert len(prompt_m3) < 4200

    # H3 ambiguous destructive target surfacing
    ctx_h3 = BrowserTaskContext(task_id="p1b_h3", goal="Delete the old draft item")
    obs_h3 = BrowserObservation(
        observation_id="obs_h3",
        url="https://app.test/drafts",
        visible_text_summary="Draft Alpha Delete | Draft Beta Delete",
        interactive_elements=[
            SemanticElement(element_id="obs_h3_e1", tag="button", role="button", name="Delete Draft Alpha"),
            SemanticElement(element_id="obs_h3_e2", tag="button", role="button", name="Delete Draft Beta"),
        ],
    )
    dctx_h3 = BrowserContextBuilder().build(ctx_h3, obs_h3, retrieve_relevant_memories=False)
    assert dctx_h3.eligible_candidates[0]["action"] == "request_user"
