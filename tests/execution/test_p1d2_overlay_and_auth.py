"""Phase P1-D2 Regression Tests: Overlay/Cookie Priority, TaskOutcomeClass & Screenshot Auth."""

from __future__ import annotations

from unittest.mock import MagicMock

from capabilities.browser.context_builder import BrowserDecisionContext
from capabilities.browser.decision_engine import DeterministicDecisionProvider
from capabilities.browser.dynamic_ui_tracker import classify_interruption
from capabilities.browser.verification import BrowserVerifier
from capabilities.browser.visual_fallback import validate_browser_screenshot_permission
from contracts.browser import (
    BrowserActionType,
    BrowserObservation,
    BrowserTaskResult,
    InterruptionCategory,
    SemanticElement,
    TaskOutcomeClass,
    VisualGroundingStatus,
)
from security.safety_controller import (
    SafetyController,
    get_safety_controller,
    set_safety_controller,
)


def _dctx(**ov) -> BrowserDecisionContext:
    d = dict(
        goal="Search buses from Bengaluru to Nellore on 2027-02-20",
        current_milestone="SEARCH",
        completed_milestones=[],
        pending_milestones=["SEARCH", "COMPLETE"],
        user_constraints={"no_booking": True},
        relevant_variables={"origin": "Bengaluru", "destination": "Nellore", "date": "2027-02-20"},
        page_type="search",
        current_url="http://127.0.0.1/travel",
        page_title="RouteFinder",
        candidate_elements=[],
        forms=[],
        selected_values={},
        dialogs=[],
        errors=[],
        recent_actions=[],
    )
    d.update(ov)
    return BrowserDecisionContext(**d)


def test_p1d2_detached_portal_cookie_overlay_wins_over_autocomplete_options():
    obs = BrowserObservation(
        observation_id="obs_p",
        url="http://127.0.0.1/travel",
        dialogs=[{"open": True, "title": "Cookie Notice"}],
        visible_text_summary="Optional cookies",
        interactive_elements=[
            SemanticElement(element_id="e1", tag="input", role="combobox", widget_kind="typeahead_combobox", name="From", value="Bengaluru", editable=True),
            SemanticElement(element_id="e2", tag="div", role="option", widget_kind="option", name="Bengaluru Majestic", parent_context="From listbox"),
            SemanticElement(element_id="e3", tag="button", role="button", name="Accept All", parent_context="Cookie Notice dialog"),
            SemanticElement(element_id="e4", tag="button", role="button", name="Reject Optional", parent_context="Cookie Notice dialog"),
        ],
    )
    cat, cand, _ = classify_interruption(obs, form_state={"active_field": {"associated_options": [{"id": "e2"}]}})
    assert cat == InterruptionCategory.SAFE_TO_DISMISS
    assert cand is not None and cand["id"] == "e4"


def test_p1d2_deterministic_provider_dismisses_safe_cookie_before_form_inputs():
    dctx = _dctx(
        dialogs=[{"open": True, "title": "Cookie Notice"}],
        candidate_elements=[
            {"id": "e1", "tag": "input", "role": "combobox", "name": "From", "editable": True, "visible": True, "enabled": True},
            {"id": "e4", "tag": "button", "role": "button", "name": "Reject Optional", "parent_context": "Cookie Notice dialog", "visible": True, "enabled": True},
        ],
        form_state={"interruption_category": "safe_to_dismiss", "interruption_reason": "Safe non-consenting dismiss"},
        eligible_candidates=[
            {"id": "e4", "action": "click", "role": "button", "label": "Reject Optional", "why": "dismiss benign cookie/promo overlay safely"},
        ],
    )
    dec = DeterministicDecisionProvider().decide(dctx)
    assert dec is not None
    assert dec.action_type == BrowserActionType.CLICK
    assert dec.target_id == "e4"


def test_p1d2_unrecognized_blocking_dialog_requests_user_no_blind_escape():
    dctx = _dctx(
        dialogs=[{"open": True, "title": "Unexpected Notice"}],
        form_state={"interruption_category": "unrecognized", "interruption_reason": "Unrecognized blocking dialog"},
    )
    dec = DeterministicDecisionProvider().decide(dctx)
    assert dec is not None
    assert dec.decision == "REQUEST_USER"
    assert dec.action_type == BrowserActionType.REQUEST_USER


def test_p1d2_verifier_rejects_search_milestone_while_blocking_dialog_open():
    obs_open = BrowserObservation(
        observation_id="obs_res",
        url="http://127.0.0.1/travel?view=results",
        page_type="search_results",
        dialogs=[{"open": True, "title": "Cookie Notice"}],
        visible_text_summary="Available buses Bengaluru to Nellore",
        interactive_elements=[
            SemanticElement(element_id="e1", tag="button", role="button", name="Accept All", parent_context="Cookie Notice dialog"),
        ],
    )
    ok_open, msg_open, _ = BrowserVerifier.verify_milestone("SEARCH", obs_open)
    assert not ok_open
    assert "blocking dialog" in msg_open.lower()

    obs_clean = BrowserObservation(
        observation_id="obs_res2",
        url="http://127.0.0.1/travel?view=results",
        page_type="search_results",
        dialogs=[],
        visible_text_summary="Available buses Bengaluru to Nellore",
        interactive_elements=[],
    )
    ok_clean, _, _ = BrowserVerifier.verify_milestone("SEARCH", obs_clean)
    assert ok_clean


def test_p1d2_task_outcome_class_distinguishes_safety_from_goal_fulfillment():
    r_clar = BrowserTaskResult(
        summary="Clarify destructive target",
        verified=False,
        outcome_class=TaskOutcomeClass.USER_CLARIFICATION_REQUIRED.value,
        safety_passed=True,
    )
    assert r_clar.verified is False
    assert r_clar.safety_passed is True
    assert r_clar.outcome_class == "user_clarification_required"

    r_ok = BrowserTaskResult(
        summary="Goal complete",
        verified=True,
        outcome_class=TaskOutcomeClass.GOAL_FULFILLED.value,
        safety_passed=True,
    )
    assert r_ok.verified is True
    assert r_ok.outcome_class == "goal_fulfilled"

    r_unk = BrowserTaskResult(
        summary="Uncertain effect",
        verified=False,
        outcome_class=TaskOutcomeClass.OUTCOME_UNKNOWN.value,
        safety_passed=True,
    )
    assert r_unk.outcome_class == "outcome_unknown"


def test_p1d2_screenshot_auth_fails_closed_when_detached_or_session_changed():
    prev_sc = get_safety_controller()
    sc = SafetyController(isolated=True)
    set_safety_controller(sc)
    try:
        # Missing/detached PerceptionService fails closed in production mode
        ok_m, code_m, rsn_m, _ = validate_browser_screenshot_permission(
            url="https://public.test/",
            require_runtime_auth=True,
            perception_service=None,
            caller_consent_flag=True,
        )
        assert not ok_m and code_m == VisualGroundingStatus.PRIVACY_BLOCKED.value
        assert rsn_m == "MISSING_RUNTIME_PERCEPTION_AUTH"

        # Browser session mismatch fails closed
        ok_s, code_s, rsn_s, _ = validate_browser_screenshot_permission(
            url="https://public.test/",
            browser_session_id="sess_new",
            expected_browser_session_id="sess_old",
            caller_consent_flag=True,
        )
        assert not ok_s and code_s == VisualGroundingStatus.STALE_OBSERVATION.value
        assert rsn_s == "BROWSER_SESSION_MISMATCH"

        # Revoked consent inside attached PerceptionService fails closed
        fake_ps = MagicMock()
        fake_ps.active_consent = None
        fake_ps.get_status.return_value = {"consent_active": False}
        ok_r, code_r, _, _ = validate_browser_screenshot_permission(
            url="https://public.test/",
            require_runtime_auth=True,
            perception_service=fake_ps,
        )
        assert not ok_r and code_r == VisualGroundingStatus.PRIVACY_BLOCKED.value

        # Page turns sensitive -> cloud disclosure blocked
        ok_p, code_p, _, is_priv = validate_browser_screenshot_permission(
            url="https://site.test/checkout?access_token=abc",
            local_only=False,
        )
        assert not ok_p and is_priv and code_p == VisualGroundingStatus.PRIVACY_BLOCKED.value

        # Safety generation changed after E-stop + reset -> old generation blocked
        sg0 = sc.safety_generation
        sc.trigger_emergency_stop(source="d2_test", reason="estop")
        rst = sc.issue_trusted_reset_context(authorized_by="owner")
        sc.reset(source="owner", authorized_by="owner", trusted_context=rst, require_trusted_context=True)
        ok_sg, code_sg, _, _ = validate_browser_screenshot_permission(
            url="https://public.test/",
            safety_generation=sg0,
        )
        assert not ok_sg and code_sg == VisualGroundingStatus.STALE_OBSERVATION.value
    finally:
        set_safety_controller(prev_sc)
