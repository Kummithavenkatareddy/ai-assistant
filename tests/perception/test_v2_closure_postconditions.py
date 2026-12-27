"""Phase V2 Closure Tests: Generic State-Transition Postconditions & Safety Preservation."""

from __future__ import annotations

from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer
from capabilities.browser.verification import BrowserVerifier
from contracts.perception import (
    CompactSceneTriage,
    DeterministicObstructionReport,
    ObstructionKind,
    TriageTriState,
)


def test_generic_feed_refresh_postcondition_no_hardcoded_keywords():
    da = DOMAnalyzer()
    before_obs = da.analyze_observation(
        "<html><body><main><h1>Feed</h1><button>Refresh</button><div id='feed'></div></main></body></html>",
        url="http://127.0.0.1/feed", title="Feed", obs_id="pre",
    )
    after_obs = da.analyze_observation(
        "<html><body><main><h1>Feed</h1><div id='feed'><h2>Entries</h2><p>Alpha | Active</p></div></main></body></html>",
        url="http://127.0.0.1/feed", title="Feed", obs_id="post",
    )
    pc = {"kind": "content_changed_and_loaded", "previous_fingerprint": before_obs.fingerprint}

    # Unchanged DOM must FAIL even if VLM claims clear!
    clear_vlm = CompactSceneTriage(overlay="none", blocking=TriageTriState.NO, loading=TriageTriState.NO, error=TriageTriState.NO, handoff="none", raw_valid=True)
    ok_same, msg_same, _ = BrowserVerifier.verify_milestone_goal_aware(
        "REFRESH", before_obs, expected_postcondition=pc, triage=clear_vlm, force_enabled=True,
    )
    assert ok_same is False and "did not change" in msg_same.lower()

    # Changed DOM with loading complete must PASS cleanly (no hardcoded "Loaded Items"!)
    ok_chg, _msg_chg, det_chg = BrowserVerifier.verify_milestone_goal_aware(
        "REFRESH", after_obs, expected_postcondition=pc, triage=clear_vlm, force_enabled=True,
    )
    assert ok_chg is True and det_chg["fingerprint_changed"] is True

    # Blocking overlay still prevents visible_access completion!
    blk = DeterministicObstructionReport(obstruction_kind=ObstructionKind.RESULT_REGION_OBSTRUCTED, blocking_overlay_detected=True)
    ok_blk, _, _ = BrowserVerifier.verify_milestone_goal_aware(
        "REFRESH", after_obs, expected_postcondition=pc, obstruction=blk, force_enabled=True,
    )
    assert ok_blk is False

    # Material error still blocks completion!
    err_obs = da.analyze_observation(
        "<html><body><main><h1>Feed</h1><div role='alert'>Error: Gateway down</div><p>Alpha</p></main></body></html>",
        url="http://127.0.0.1/feed", title="Feed", obs_id="err",
    )
    ok_err, _, _ = BrowserVerifier.verify_milestone_goal_aware(
        "REFRESH", err_obs, expected_postcondition=pc, force_enabled=True,
    )
    assert ok_err is False


def test_generic_document_filter_and_value_postconditions():
    da = DOMAnalyzer()
    doc_obs = da.analyze_observation(
        "<html><body><main><h1>OpenVINO INT4 NPU Guide</h1><p>Use enable_cache=True.</p></main></body></html>",
        url="http://127.0.0.1/docs/openvino-int4-npu", title="OpenVINO INT4 NPU Guide", obs_id="d1",
    )
    ok_doc, _, _ = BrowserVerifier.verify_milestone_goal_aware(
        "DOC", doc_obs,
        expected_postcondition={"kind": "document_retrieved", "previous_url": "http://127.0.0.1/docs", "required_qualifiers": ["INT4", "NPU"]},
        force_enabled=True,
    )
    assert ok_doc is True

    ok_val, _, _ = BrowserVerifier.verify_milestone_goal_aware(
        "CODE", doc_obs,
        expected_postcondition={"kind": "value_visible", "expected_value": "enable_cache=True"},
        force_enabled=True,
    )
    assert ok_val is True

    ok_miss, _, _ = BrowserVerifier.verify_milestone_goal_aware(
        "CODE", doc_obs,
        expected_postcondition={"kind": "value_visible", "expected_value": "MISSING-TOKEN-99"},
        force_enabled=True,
    )
    assert ok_miss is False

    flt_obs = da.analyze_observation(
        "<html><body><label><input id='flt-free' type='checkbox' checked/> Free Cancellation</label><p>Garden Residency</p></body></html>",
        url="http://127.0.0.1/stay", title="Stays", obs_id="f1",
    )
    ok_flt, _, _ = BrowserVerifier.verify_milestone_goal_aware(
        "FILTER", flt_obs,
        expected_postcondition={"kind": "filter_committed", "filter_label": "Free Cancellation", "excluded_substrings": ["Non-refundable"]},
        force_enabled=True,
    )
    assert ok_flt is True
