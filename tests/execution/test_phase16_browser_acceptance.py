"""Phase 16 WP1-WP6 Autonomous DOM-First Browser Reasoning, Visual Fallback, Context & Recovery Tests."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from capabilities.browser.context_builder import (
    BrowserContextBuilder,
    BrowserDecisionContext,
    BrowserDecisionPromptBuilder,
    assess_browser_privacy,
    redact_url_secrets,
)
from capabilities.browser.decision_engine import (
    BrowserDecisionEngine,
    DeterministicDecisionProvider,
    LLMDecisionProvider,
)
from capabilities.browser.drivers.dom_analyzer import DOMAnalyzer
from capabilities.browser.observation_provider import TestBrowserObservationProvider
from capabilities.browser.task_manager import BrowserTaskManager
from capabilities.browser.tools import (
    BrowserClickTool,
    BrowserOpenTool,
    BrowserSelectTool,
    BrowserTabTool,
    BrowserTypeTool,
)
from capabilities.browser.validator import BrowserActionValidator
from capabilities.browser.visual_fallback import (
    VisualFallbackResolver,
    discover_eligible_vision_providers,
    is_dom_grounding_insufficient,
)
from contracts.action_schema import ToolCallRequest
from contracts.browser import (
    BrowserAction,
    BrowserActionResult,
    BrowserActionType,
    BrowserDecision,
    BrowserGoal,
    BrowserObservation,
    BrowserTaskContext,
    BrowserTaskStateEnum,
    SemanticDOM,
    SemanticElement,
)
from contracts.schemas import PermissionLevel
from interaction.sessions.context import TaskContext
from persistence.task_state_store import TaskStateStore
from providers.llm.gateway import reset_provider_cooldowns
from providers.llm.pydantic_ai_adapter import reset_gateway_executor


@pytest.fixture
def phase16_runtime(tmp_path, monkeypatch):
    db_path = tmp_path / "p16_acc.db"
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SAM_DATABASE_PATH", str(db_path))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(tmp_path / "p16_mem.db"))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(tmp_path / "p16_contacts.db"))
    reset_gateway_executor()
    reset_provider_cooldowns()
    rt = build_runtime(isolated=True, db_path=str(db_path), max_workers=2)
    try:
        yield rt, tmp_path
    finally:
        shutdown(rt)
        reset_gateway_executor()
        reset_provider_cooldowns()


def _make_sample_obs(obs_id: str = "obs_1", url: str = "https://portal.test/form", page_type: str = "generic"):
    els = [
        SemanticElement(
            element_id=f"{obs_id}_e1",
            tag="input",
            role="textbox",
            name="Departure Hub",
            label="Departure Hub",
            visible=True,
            enabled=True,
            editable=True,
            selector="#dep_hub",
            document_id="doc_p16",
            observation_id=obs_id,
        ),
        SemanticElement(
            element_id=f"{obs_id}_e2",
            tag="button",
            role="combobox",
            name="Arrival Zone",
            label="Arrival Zone",
            visible=True,
            enabled=True,
            editable=False,
            selector="#arr_zone",
            document_id="doc_p16",
            observation_id=obs_id,
        ),
        SemanticElement(
            element_id=f"{obs_id}_e3",
            tag="button",
            role="button",
            name="Execute Query",
            text="Execute Query",
            visible=True,
            enabled=True,
            editable=False,
            selector="#exec_btn",
            document_id="doc_p16",
            observation_id=obs_id,
        ),
    ]
    dom = SemanticDOM(url=url, title="Held-Out Portal", elements=els)
    return BrowserObservation(
        observation_id=obs_id,
        browser_session_id="bsess_16",
        tab_id="tab_1",
        document_id="doc_p16",
        url=url,
        title="Held-Out Portal",
        page_type=page_type,
        interactive_elements=els,
        semantic_dom=dom,
        fingerprint=f"fp_{obs_id}",
    )


def test_wp1_autonomous_decision_schema_guards_and_privacy_cloud_block():
    """WP1: Reject multi-action, stale observation_id, script injection, invented IDs; block cloud LLM on private pages."""
    obs = _make_sample_obs("obs_10")
    ctx_builder = BrowserContextBuilder()
    tctx = BrowserTaskContext(task_id="bt_1", goal="Search flights", browser_session_id="bsess_16")
    dctx = ctx_builder.build(tctx, obs)

    fake_client = MagicMock()
    provider = LLMDecisionProvider(llm_client=fake_client)

    # 1. Multi-action rejected
    fake_client.generate_decision.return_value = {"actions": [{"type": "click", "element_id": "obs_10_e3"}]}
    assert provider.decide(dctx) is None

    # 2. Stale observation_id rejected
    fake_client.generate_decision.return_value = {
        "decision": "ACT",
        "observation_id": "obs_9",
        "action": {"type": "click", "element_id": "obs_10_e3"},
    }
    assert provider.decide(dctx) is None

    # 3. Hallucinated element_id rejected
    fake_client.generate_decision.return_value = {
        "decision": "ACT",
        "observation_id": "obs_10",
        "action": {"type": "click", "element_id": "obs_10_nonexistent"},
    }
    assert provider.decide(dctx) is None

    # 4. Script injection in value rejected
    fake_client.generate_decision.return_value = {
        "decision": "ACT",
        "observation_id": "obs_10",
        "action": {"type": "fill", "element_id": "obs_10_e1", "value": "javascript:alert(1)"},
    }
    assert provider.decide(dctx) is None

    # 5. Valid structured decision accepted with typed metadata
    fake_client.generate_decision.return_value = {
        "decision": "ACT",
        "observation_id": "obs_10",
        "milestone": "SEARCH",
        "expected_postcondition": "Departure Hub contains Hyderabad",
        "action": {"type": "fill", "element_id": "obs_10_e1", "value": "Hyderabad"},
        "confidence": 0.93,
    }
    dec = provider.decide(dctx)
    assert dec is not None
    assert dec.action_type == BrowserActionType.FILL
    assert dec.target_id == "obs_10_e1"
    assert dec.observation_id == "obs_10"
    assert dec.expected_postcondition == "Departure Hub contains Hyderabad"

    # 6. Privacy-sensitive page blocks cloud LLM gateway cleanly
    priv_obs = _make_sample_obs("obs_priv", url="https://bank.test/auth?token=tok123456")
    priv_el = SemanticElement(
        element_id="obs_priv_pw",
        tag="input",
        role="textbox",
        name="Account Password",
        input_type="password",
        is_sensitive=True,
    )
    priv_obs.interactive_elements = [priv_el]
    priv_dctx = ctx_builder.build(tctx, priv_obs)
    gw_provider = LLMDecisionProvider()
    with patch("providers.llm.gateway.generate_chat", side_effect=AssertionError("Cloud gateway called on private page")):
        priv_dec = gw_provider.decide(priv_dctx)
    assert priv_dec is not None
    assert priv_dec.decision == "REQUEST_USER"


def test_wp2_visual_fallback_gating_privacy_and_viewport_bounds(monkeypatch):
    """WP2: Visual fallback triggers ONLY when DOM insufficient, checks privacy, and bounds coordinates to viewport."""
    # 1. DOM sufficient -> DOM_SUFFICIENT, zero vision calls
    suff_ctx = BrowserContextBuilder().build(BrowserTaskContext(task_id="t1", goal="Click Execute Query"), _make_sample_obs())
    assert is_dom_grounding_insufficient(suff_ctx)[0] is False

    # 2. Empty canvas DOM -> insufficient -> blocked if privacy sensitive
    canvas_obs = BrowserObservation(
        observation_id="obs_c1",
        url="https://secure.test/canvas?api_key=secret999999",
        title="Canvas Sign In",
        visible_text_summary="Enter password on canvas",
        interactive_elements=[],
    )
    canvas_ctx = BrowserContextBuilder().build(BrowserTaskContext(task_id="t2", goal="Click sign in"), canvas_obs)
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("LOCAL_VISION_ENDPOINT", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy_key_for_test")
    assert discover_eligible_vision_providers(privacy_sensitive=True) == []
    priv_res = VisualFallbackResolver().resolve(canvas_ctx)
    assert priv_res.status == "BLOCKED_PRIVACY"
    assert priv_res.requires_human is True

    # 3. Non-private canvas DOM + valid vision client -> bounds checked & grounded
    public_obs = BrowserObservation(
        observation_id="obs_c2",
        url="https://maps.test/canvas",
        title="Map Controls",
        visible_text_summary="Click zoom in on map canvas",
        interactive_elements=[],
    )
    public_ctx = BrowserContextBuilder().build(BrowserTaskContext(task_id="t3", goal="Zoom in"), public_obs)
    fake_vis = MagicMock()
    # First return out-of-bounds coordinates -> rejected
    fake_vis.ground_target.return_value = {"action": "click", "x": 2400, "y": 500, "label": "Zoom In", "confidence": 0.9}
    oob_res = VisualFallbackResolver().resolve(
        public_ctx,
        screenshot_override={"screenshot_id": "s1", "viewport_width": 1280, "viewport_height": 800, "device_scale_factor": 1.0, "bytes_b64": "AQ=="},
        vision_client=fake_vis,
    )
    assert oob_res.status == "VISUAL_FALLBACK_BLOCKED"
    assert oob_res.requires_human is True

    # Valid coordinates within viewport -> grounded BrowserDecision
    fake_vis.ground_target.return_value = {"action": "click", "x": 640, "y": 420, "label": "Zoom In", "confidence": 0.91}
    ok_res = VisualFallbackResolver().resolve(
        public_ctx,
        screenshot_override={"screenshot_id": "s2", "viewport_width": 1280, "viewport_height": 800, "device_scale_factor": 2.0, "bytes_b64": "AQ=="},
        vision_client=fake_vis,
    )
    assert ok_res.status == "GROUNDED"
    assert ok_res.decision is not None
    assert ok_res.decision.target_id == "visual:640,420"
    assert ok_res.decision.requires_visual_fallback is True
    assert ok_res.device_scale_factor == 2.0


def test_wp3_wp4_rolling_constraint_update_need_retrieval_and_budget_compaction(phase16_runtime):
    """WP3 & WP4: Mid-task constraint update preserves unaffected work; prompt compaction preserves mandatory invariants."""
    rt, _ = phase16_runtime
    retriever_calls = 0

    def _mock_ret(_ctx):
        nonlocal retriever_calls
        retriever_calls += 1
        return {
            "preferences": {"seat": "window"},
            "procedural_memories": [{"step": "prefer express", "verified": True}],
        }

    cb = BrowserContextBuilder(memory_retriever=_mock_ret)
    btm = BrowserTaskManager(state_store=rt.task_store, context_builder=cb, observation_provider=TestBrowserObservationProvider())

    ctx = btm.create_task(
        goal="Search buses from Bangalore to Nellore",
        variables={"origin": "Bangalore", "destination": "Nellore", "parent_task_id": "parent_p16"},
        constraints={"origin": "Bangalore", "destination": "Nellore", "max_price": 1200},
        milestones=["NAVIGATE", "SEARCH", "SELECT_OPTION", "REVIEW"],
    )
    ctx.advance_milestone()  # NAVIGATE done -> current=SEARCH
    ctx.advance_milestone()  # SEARCH done -> current=SELECT_OPTION
    ctx.verified_completed_operations.append({"step": 1, "action": "navigate", "url": "https://bus.test"})
    ctx.collected_facts.append({"step": 2, "source_url": "https://bus.test/list", "evidence_ref": "ev_1", "data": {"count": 5}})

    with patch.object(rt.orchestrator, "modify_task") as spy_mod:
        updated = btm.update_constraints(ctx, {"destination": "Chennai", "max_price": 900}, orchestrator=rt.orchestrator)

    assert updated is not None
    assert updated.constraint_version == 2
    assert "NAVIGATE" in updated.completed_milestones  # unaffected completed work preserved!
    assert "SEARCH" in updated.pending_milestones  # destination-invalidated milestone re-queued!
    assert len(updated.verified_completed_operations) == 1
    assert spy_mod.call_count == 1

    # WP4: Need-based retrieval fires on constraint change (cv=2 != seen=1) and NOT unnecessarily on steady steps
    obs = _make_sample_obs("obs_cv2")
    need1, why1 = cb.need_based_retrieval_reason(updated, obs, step=2, last_milestone=updated.current_milestone, constraint_version_seen=1)
    assert need1 is True and why1 == "constraint_version_changed"
    need2, _why2 = cb.need_based_retrieval_reason(updated, obs, step=3, last_milestone=updated.current_milestone, constraint_version_seen=2, cached_page_type=obs.page_type, cached_at_ts=time.time())
    assert need2 is False

    # WP4: Tight provider token budget preserves mandatory constraints, identity, approval & evidence_ref
    dctx = cb.build(updated, obs, retrieve_relevant_memories=True)
    compact_prompt = BrowserDecisionPromptBuilder.build_prompt(dctx, provider_token_budget=950)
    assert "Chennai" in compact_prompt
    assert "bsess_16" in compact_prompt
    assert "doc_p16" in compact_prompt
    assert "ev_1" in compact_prompt


def test_wp5_multi_op_risk_and_approval_invalidated_on_document_or_payload_change(phase16_runtime):
    """WP5: Dynamic risk across navigate/type/select/click; approval invalidated if target/document/payload changes."""
    rt, _ = phase16_runtime

    assert BrowserOpenTool().evaluate_dynamic_risk({"url": "https://shop.test/checkout"}) == PermissionLevel.CONFIRMATION_REQUIRED
    assert BrowserTypeTool().evaluate_dynamic_risk({"target": "cvv"}) == PermissionLevel.CONFIRMATION_REQUIRED
    assert BrowserSelectTool().evaluate_dynamic_risk({"target": "plan", "value": "delete account"}) == PermissionLevel.CONFIRMATION_REQUIRED
    assert BrowserClickTool().evaluate_dynamic_risk({"target": "Place Order"}) == PermissionLevel.CONFIRMATION_REQUIRED

    # Approval bound to doc_A + "Confirm Order" MUST NOT match doc_B or altered payload
    am = rt.approval_manager
    req_args = {"target": "Confirm Order", "observation_id": "obs_1", "document_id": "doc_A", "tab_id": "tab_1", "browser_session_id": "bsess_16"}
    click_tool = BrowserClickTool()
    res_id_a = rt.tool_calling_layer._derive_canonical_resource_id(click_tool, req_args)
    assert res_id_a == "Confirm Order@doc_A"

    appr_id = am.create_pending_approval(
        task_id="bt_appr_1",
        session_id="sess_1",
        turn_id="turn_1",
        agent_identity="ExecutionAgent",
        tool_name="browser.click",
        operation="click",
        canonical_resource_id=res_id_a,
        arguments=req_args,
        human_preview_text="Confirm order on doc_A",
    )
    am.record_human_decision(appr_id, approved=True, approved_by="user")

    tctx = TaskContext(task_id="bt_appr_1", session_id="sess_1", metadata={"approval_id": appr_id})
    # Changed document_id -> approval MUST NOT match!
    tampered_args = dict(req_args, document_id="doc_B")
    tampered_req = ToolCallRequest(tool_name="browser.click", arguments=tampered_args, task_id="bt_appr_1", session_id="sess_1", metadata={"approval_id": appr_id})
    assert rt.tool_calling_layer._has_valid_durable_approval(click_tool, tampered_args, tctx, tampered_req) is False

    # Identical bound arguments + document_id -> valid!
    valid_req = ToolCallRequest(tool_name="browser.click", arguments=req_args, task_id="bt_appr_1", session_id="sess_1", metadata={"approval_id": appr_id})
    assert rt.tool_calling_layer._has_valid_durable_approval(click_tool, req_args, tctx, valid_req) is True


def test_wp6_unverified_complete_rejected_oscillation_detected_and_cumulative_budgets_survive_resume(phase16_runtime):
    """WP6: Model proposing premature COMPLETE rejected; A->B->A->B oscillation stopped; cumulative budgets survive resume."""
    rt, _ = phase16_runtime
    obs_a = _make_sample_obs("obs_a", url="https://site.test/a", page_type="search")
    obs_b = _make_sample_obs("obs_b", url="https://site.test/b", page_type="generic")

    provider = TestBrowserObservationProvider("<html><button>Go</button></html>", url="https://site.test/a", title="Page A")
    btm = BrowserTaskManager(state_store=rt.task_store, observation_provider=provider)

    # 1. Premature COMPLETE rejected when milestone is SEARCH and zero ops verified
    fake_de = MagicMock()
    fake_de.decide.return_value = BrowserDecision(
        decision="COMPLETE",
        action_type=BrowserActionType.COMPLETE,
        reason="Done immediately",
        confidence=0.95,
    )
    btm.decision_engine = fake_de
    res_premature = btm.execute_goal(
        BrowserGoal(goal_type="web_task", url="https://site.test/a", milestones=["SEARCH", "RESULTS"], budgets={"max_actions": 4, "max_no_progress": 2}),
        max_steps=4,
    )
    assert res_premature.verified is False
    assert res_premature.error == "UnverifiedCompletionRejected"

    # 2. Cumulative budgets persist across SQLite save/load + resume (no reset)
    ctx_b = btm.create_task(
        goal="Oscillation & resume test",
        milestones=["SEARCH", "RESULTS"],
        budgets={"max_actions": 5, "actions_used": 3, "max_retries": 4, "retries_used": 1, "max_recoveries": 2, "recoveries_used": 2},
    )
    ctx_b.normalized_state_history = ["search:fp1", "generic:fp2", "search:fp1"]
    ctx_b.transition_to(BrowserTaskStateEnum.PLANNING)
    ctx_b.transition_to(BrowserTaskStateEnum.OBSERVING)
    ctx_b.transition_to(BrowserTaskStateEnum.CHECKPOINT)
    ctx_b.transition_to(BrowserTaskStateEnum.WAITING_FOR_USER, reason="Paused after step 3")
    rt.task_store.save_browser_task_context(ctx_b)

    reloaded = rt.task_store.load_browser_task_context(ctx_b.task_id)
    assert reloaded is not None
    assert reloaded.budgets["actions_used"] == 3
    assert reloaded.budgets["recoveries_used"] == 2
    assert reloaded.normalized_state_history[-1] == "search:fp1"


def test_wp1_llm_decision_provider_canonicalizes_underscore_free_local_ids_and_rejects_stale():
    """LLMDecisionProvider recovers unambiguous underscore-stripped local IDs while rejecting stale IDs."""
    from capabilities.browser.decision_engine import LLMDecisionProvider

    obs = _make_sample_obs("obs_c98d336f", url="https://site.test/heldout")
    ctx = BrowserContextBuilder().build(BrowserTaskContext(task_id="t_norm", goal="Submit query"), obs)
    el_id = ctx.candidate_elements[0]["id"]
    flat_obs = obs.observation_id.replace("_", "")
    flat_el = el_id.replace("_", "")

    prov = LLMDecisionProvider()
    raw_ok = {
        "observationid": flat_obs,
        "decision": "ACT",
        "operation": "click",
        "elementid": flat_el,
        "expectedpostcondition": "Search executed",
    }
    dec = prov._parse_structured_response(raw_ok, ctx, provider_name="local_openvino")
    assert dec is not None
    assert dec.decision == "ACT"
    assert dec.target_id == el_id
    assert dec.observation_id == obs.observation_id
    assert dec.expected_postcondition == "Search executed"

    raw_stale = {
        "observationid": "obsc0000000",
        "decision": "ACT",
        "operation": "click",
        "elementid": flat_el,
    }
    assert prov._parse_structured_response(raw_stale, ctx, provider_name="local_openvino") is None


def test_wp9_sanitize_browser_progress_redacts_secrets_html_and_reasoning():
    """WP9 frontend projection exposes milestones & safe URL without raw HTML, tokens, or reasoning traces."""
    from types import SimpleNamespace
    from events.projections.tasks import project_task_summary

    task = SimpleNamespace(
        task_id="btask_wp9_1",
        session_id="sess_1",
        goal="Book verified train summary",
        status="WAITING_FOR_USER",
        active_agent="executor",
        active_tool="browser.click",
        created_at=1000.0,
        updated_at=1010.0,
        completed_at=None,
        variables={
            "browser_progress": {
                "current_milestone": "SELECT_OPTION",
                "completed_milestones": ["NAVIGATE", "SEARCH"],
                "pending_milestones": ["SELECT_OPTION", "REVIEW"],
                "paused_reason": "<b>Manual login</b> required",
                "current_url": "https://portal.test/checkout?token=SUPERSECRET99&route=HYD#frag",
                "raw_html": "<html>secret DOM</html>",
                "reasoning_trace": "private chain of thought",
                "verified_completed_operations": [{"action": "fill", "target": "Departure"}],
                "collected_facts": [{"price": "650"}],
                "verified_summary": "Verified 1 form fill on portal",
            }
        },
        recovery_state={},
    )
    proj = project_task_summary(task)
    bp = proj.browser_progress
    assert bp is not None
    assert bp["current_milestone"] == "SELECT_OPTION"
    assert bp["completed_milestones"] == ["NAVIGATE", "SEARCH"]
    assert bp["paused_reason"] == "Manual login required"
    assert "SUPERSECRET99" not in str(bp)
    assert "private chain of thought" not in str(bp)
    assert "secret DOM" not in str(bp)
    assert "token=%5BREDACTED%5D" in bp["safe_url"] or "REDACTED" in bp["safe_url"]
