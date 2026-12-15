"""Focused offline unit tests for Phase 16R-E2R2 invariants (WP1-WP4 + OpenVINO cache clean)."""

from __future__ import annotations

import os
import stat
import pathlib

os.environ["TESTING"] = "1"

from capabilities.browser.context_builder import (
    BrowserContextBuilder,
    BrowserDecisionPromptBuilder,
    compute_semantic_form_state,
    values_semantically_equivalent,
    is_non_form_prose_or_faq,
)
from capabilities.browser.recovery import BrowserRecoveryManager, RecoveryStrategy
from capabilities.browser.task_manager import BrowserTaskManager
from capabilities.browser.url_normalizer import (
    extract_browser_goal_metadata,
    extract_browser_search_args,
)
from capabilities.browser.validator import BrowserActionValidator
from capabilities.browser.verification import BrowserVerifier
from contracts.browser import (
    BrowserAction,
    BrowserActionType,
    BrowserObservation,
    BrowserTaskContext,
    SemanticElement,
)
from providers.stt.openvino_whisper import OpenVINOWhisperSTT


def test_wp1_pending_ownership_even_with_empty_options_and_city_equivalence():
    ctx = BrowserTaskContext(
        task_id="bt_e2r2_1",
        goal="Check buses from Bengaluru to Nellore on 2027-01-01",
        variables={"origin": "Bengaluru", "destination": "Nellore", "date": "2027-01-01"},
        active_field_slot="origin",
        active_field_id="obs_2_e1",
        last_action={"action": "fill", "target": "obs_2_e1", "value": "Bengaluru", "success": True},
        field_states={"origin": {"slot": "origin", "lifecycle_state": "PENDING_SUGGESTIONS", "target_id": "obs_2_e1", "entered_value": "Bengaluru", "is_autocomplete": True}},
    )
    el_from = SemanticElement(
        element_id="obs_2_e1",
        tag="input",
        role="combobox",
        widget_kind="typeahead_combobox",
        name="From",
        value="Bengaluru",
        editable=True,
        aria_autocomplete="list",
    )
    el_to = SemanticElement(
        element_id="obs_2_e2",
        tag="input",
        role="combobox",
        widget_kind="typeahead_combobox",
        name="To",
        value="",
        editable=True,
        aria_autocomplete="list",
    )
    el_wrong_opt = SemanticElement(
        element_id="obs_2_e3",
        tag="div",
        role="option",
        widget_kind="option",
        name="Coimbatore",
        text="Coimbatore",
    )
    el_equiv_opt = SemanticElement(
        element_id="obs_2_e4",
        tag="div",
        role="option",
        widget_kind="option",
        name="Bangalore",
        text="Bangalore",
        portal_owner_id="obs_2_e1",
    )
    el_faq = SemanticElement(
        element_id="obs_2_e5",
        tag="button",
        role="button",
        widget_kind="clickable_trigger",
        name="How long does the bus journey take from Bengaluru to Nellore?",
        text="How long does the bus journey take from Bengaluru to Nellore?",
    )
    el_today_btn = SemanticElement(
        element_id="obs_2_e6",
        tag="button",
        role="button",
        widget_kind="button",
        name="Search for Today",
        text="Search for Today",
    )
    obs = BrowserObservation(
        observation_id="obs_2",
        url="https://www.redbus.in/",
        page_type="search",
        interactive_elements=[el_from, el_to, el_wrong_opt, el_equiv_opt, el_faq, el_today_btn],
    )
    # 1. FAQ excluded from semantic form slots & validator
    assert is_non_form_prose_or_faq(el_faq) is True
    assert values_semantically_equivalent("origin", "Bangalore", "Bengaluru") is True
    assert values_semantically_equivalent("origin", "Coimbatore", "Bengaluru") is False

    # Note: with el_equiv_opt visible and owned by obs_2_e1 -> OPTIONS_AVAILABLE on origin;
    # Test also WITHOUT any options visible (PENDING_SUGGESTIONS empty options):
    obs_empty = BrowserObservation(
        observation_id="obs_2",
        url="https://www.redbus.in/",
        page_type="search",
        interactive_elements=[el_from, el_to, el_faq, el_today_btn],
    )
    fs_empty = compute_semantic_form_state(ctx, obs_empty.interactive_elements)
    assert fs_empty["field_lifecycle"]["origin"]["lifecycle_state"] == "PENDING_SUGGESTIONS"
    assert fs_empty["active_field"]["slot"] == "origin"

    val = BrowserActionValidator()
    # Must block switching to 'To' while origin is PENDING_SUGGESTIONS (empty options!)
    r_switch = val.validate_action(
        BrowserAction(action=BrowserActionType.FILL, target="obs_2_e2", value="Nellore", observation_id="obs_2"),
        obs_empty,
        ctx,
    )
    assert not r_switch.is_valid and r_switch.reason == "PENDING_AUTOCOMPLETE_SELECTION"

    # Must block FAQ button click in form
    r_faq = val.validate_action(
        BrowserAction(action=BrowserActionType.CLICK, target="obs_2_e5", observation_id="obs_2"),
        obs_empty,
        ctx,
    )
    assert not r_faq.is_valid and r_faq.reason in ("PENDING_AUTOCOMPLETE_SELECTION", "FAQ_OR_PROSE_NOT_FORM_CONTROL")

    # Must block alternate submit "Search for Today" when goal requests 2027-01-01
    r_today = val.validate_action(
        BrowserAction(action=BrowserActionType.CLICK, target="obs_2_e6", observation_id="obs_2"),
        obs_empty,
        ctx,
    )
    assert not r_today.is_valid and r_today.reason == "CRITERIA_MISMATCH"

    # Must block keyboard Enter submit when prerequisites missing
    r_enter = val.validate_action(
        BrowserAction(action=BrowserActionType.PRESS_KEY, value="Enter", observation_id="obs_2"),
        obs_empty,
        ctx,
    )
    assert not r_enter.is_valid and r_enter.reason == "PREREQUISITES_UNSATISFIED"

    # Must block selecting wrong city "Coimbatore" when origin='Bengaluru'
    r_wrong = val.validate_action(
        BrowserAction(action=BrowserActionType.CLICK, target="obs_2_e3", observation_id="obs_2"),
        obs,
        ctx,
    )
    assert not r_wrong.is_valid and r_wrong.reason == "OPTION_VALUE_MISMATCH"

    # Must allow equivalent city "Bangalore" for origin='Bengaluru' and recognize VERIFIED_COMMITTED after op
    r_equiv = val.validate_action(
        BrowserAction(action=BrowserActionType.CLICK, target="obs_2_e4", observation_id="obs_2"),
        obs,
        ctx,
    )
    assert r_equiv.is_valid

    ctx.verified_completed_operations.append({
        "action": "click",
        "slot": "origin",
        "selected_option": "Bangalore",
        "selection_committed": True,
        "verified": True,
    })
    obs_post = BrowserObservation(
        observation_id="obs_3",
        url="https://www.redbus.in/",
        page_type="search",
        interactive_elements=[
            SemanticElement(element_id="obs_3_e1", tag="input", role="combobox", widget_kind="typeahead_combobox", name="From", value="Bangalore", editable=True),
            SemanticElement(element_id="obs_3_e2", tag="input", role="combobox", widget_kind="typeahead_combobox", name="To", value="", editable=True),
        ],
    )
    fs_post = compute_semantic_form_state(ctx, obs_post.interactive_elements, verified_ops=ctx.verified_completed_operations)
    assert fs_post["field_lifecycle"]["origin"]["lifecycle_state"] == "VERIFIED_COMMITTED"


def test_wp2_wp3_entity_qualifiers_chrome_exclusion_and_disambig_interact():
    goal = "Using Wikipedia, find who created Python programming, when it was first released and explain three important features of Python."
    args = extract_browser_search_args(goal)
    meta = extract_browser_goal_metadata(goal)
    assert "programming" in args.get("query", "").lower()
    assert "programming" in (meta.get("entity_qualifiers") or [])

    ctx = BrowserTaskContext(
        task_id="bt_e2r2_wiki",
        goal=goal,
        variables={"query": args["query"], "entity_qualifiers": meta["entity_qualifiers"]},
        constraints={"required_domains": ["wikipedia.org"], "entity_qualifiers": meta["entity_qualifiers"], "deliverables": ["grounded_answer", "source_link"]},
        collected_facts=[{"step": 1, "source_url": "https://en.wikipedia.org/wiki/Python", "data": {"section_text": "Python may refer to:"}}],
    )
    el_voice = SemanticElement(element_id="obs_2_e1", tag="button", role="button", name="Search by voice", text="Search by voice")
    el_skip = SemanticElement(element_id="obs_2_e2", tag="a", role="link", name="Skip to main content", text="Skip to main content", href="#content")
    el_snake = SemanticElement(element_id="obs_2_e3", tag="a", role="link", name="Pythonidae", text="Pythonidae", href="https://en.wikipedia.org/wiki/Pythonidae")
    el_prog = SemanticElement(element_id="obs_2_e4", tag="a", role="link", name="Python (programming language)", text="Python (programming language)", href="https://en.wikipedia.org/wiki/Python_(programming_language)")

    obs_disamb = BrowserObservation(
        observation_id="obs_2",
        url="https://en.wikipedia.org/wiki/Python",
        title="Python - Wikipedia",
        page_type="generic",
        visible_text_summary="Python may refer to: Python (programming language), a general-purpose programming language. Pythonidae, nonvenomous snakes.",
        interactive_elements=[el_voice, el_skip, el_snake, el_prog],
    )
    ok_int, _, _ = BrowserVerifier.verify_milestone("INTERACT", obs_disamb, ctx)
    assert not ok_int

    obs_snake = BrowserObservation(
        observation_id="obs_3",
        url="https://en.wikipedia.org/wiki/Pythonidae",
        title="Pythonidae - Wikipedia",
        page_type="generic",
        visible_text_summary="Pythonidae, commonly known simply as pythons, are a family of nonvenomous snakes.",
        interactive_elements=[],
    )
    ok_snake, _, _ = BrowserVerifier.verify_milestone("INTERACT", obs_snake, ctx)
    assert not ok_snake

    dctx = BrowserContextBuilder().build(ctx, obs_disamb)
    elig_ids = [e["id"] for e in dctx.eligible_candidates]
    cand_ids = [c["id"] for c in dctx.candidate_elements]
    assert "obs_2_e1" not in cand_ids
    assert "obs_2_e2" not in cand_ids
    assert elig_ids[0] == "obs_2_e4"


def test_wp3_recovery_ignores_skip_to_content_and_dialog_misclassification():
    rec = BrowserRecoveryManager(max_retries_per_milestone=3)
    ctx = BrowserTaskContext(task_id="bt_e2r2_rec", goal="Open MakeMyTrip", current_milestone="INTERACT")
    obs = BrowserObservation(
        observation_id="obs_4",
        url="https://www.google.com/search?q=makemytrip",
        page_type="search_results",
        interactive_elements=[
            SemanticElement(element_id="obs_4_e1", tag="a", role="link", name="Skip to main content", text="Skip to main content"),
            SemanticElement(element_id="obs_4_e2", tag="a", role="link", name="MakeMyTrip Official", text="MakeMyTrip"),
        ],
    )
    d1 = rec.evaluate_recovery(ctx, BrowserAction(action=BrowserActionType.CLICK, target="obs_4_e2"), "Live element revalidation failed: ELEMENT_OCCLUDED: covered by div.promo", obs)
    assert d1.strategy == RecoveryStrategy.REOBSERVE_AND_REPLAN
    assert d1.action is None

    d2 = rec.evaluate_recovery(ctx, BrowserAction(action=BrowserActionType.CLICK, target="obs_4_e2"), "Live element revalidation failed: ELEMENT_OCCLUDED: covered by div#spch.spch.rwfRXb", obs)
    assert d2.action is not None and d2.action.action == BrowserActionType.PRESS_KEY and d2.action.value == "Escape"


def test_wp4_prompt_size_bounded_and_stale_target_rejected():
    # Even with huge extracted facts + accumulated failed strategies, prompt must stay bounded & clean of stale obs_4 refs
    big_prose = "Python overview sentence. " * 250
    ctx = BrowserTaskContext(
        task_id="bt_e2r2_wp4",
        goal="Explain Python programming",
        recent_actions=[
            {"action": "extract", "target": "obs_4", "value": "", "success": True},
            {"action": "click", "target": "obs_4_e12", "value": "", "success": False},
        ],
        collected_facts=[
            {"step": i, "source_url": "https://en.wikipedia.org/wiki/Python_(programming_language)", "observation_id": f"obs_{i}", "evidence_ref": f"ev_{i}", "data": {"excerpt": big_prose, "section_text": big_prose}}
            for i in range(1, 5)
        ],
        failed_strategies=[
            {"step": i, "action": "complete", "reason": "Current page is a disambiguation page " + ("x" * 200)}
            for i in range(1, 6)
        ],
    )
    obs = BrowserObservation(
        observation_id="obs_9",
        url="https://en.wikipedia.org/wiki/Python_(programming_language)",
        page_type="generic",
        visible_text_summary="Python is a high-level programming language.",
        interactive_elements=[
            SemanticElement(element_id=f"obs_9_e{i}", tag="a", role="link", name=f"Link {i} sample label", text=f"Link {i} sample label")
            for i in range(1, 35)
        ],
    )
    dctx = BrowserContextBuilder().build(ctx, obs)
    prompt = BrowserDecisionPromptBuilder.build_prompt(dctx, max_prompt_chars=8000)
    assert len(prompt) <= 8000
    assert '"target": "obs_4"' not in prompt
    assert '"target": "obs_4_e12"' not in prompt

    val = BrowserActionValidator()
    bad_ext = val.validate_action(BrowserAction(action=BrowserActionType.EXTRACT, target="obs_4", observation_id="obs_9"), obs, ctx)
    assert not bad_ext.is_valid and bad_ext.reason == "DOM_CHANGED_STALE_ELEMENT"
    good_ext = val.validate_action(BrowserAction(action=BrowserActionType.EXTRACT, observation_id="obs_9"), obs, ctx)
    assert good_ext.is_valid


def test_openvino_clean_cache_handles_readonly_windows_blobs(tmp_path: pathlib.Path):
    cdir = tmp_path / "ov_cache"
    cdir.mkdir()
    blob = cdir / "123456.blob"
    blob.write_bytes(b"blobdata")
    os.chmod(blob, stat.S_IREAD)
    manifest = cdir / "cache_manifest.json"
    manifest.write_text("{}", encoding="utf-8")

    stt = OpenVINOWhisperSTT(model_path=str(tmp_path), device="NPU", enable_cache=True)
    stt._clean_cache_dir(str(cdir))
    assert not blob.exists()
    assert not manifest.exists()
