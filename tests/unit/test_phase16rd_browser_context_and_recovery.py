"""
Focused Phase 16R-D offline regression suite covering WP1-WP6 corrections:
- WP1: Explicit source vs topic alias separation, open-page follow-ups, linked sessions
- WP2: Unified bus search routing under perform_web_task, zero 'january' discovery bug
- WP3: Wrong-source and inability-to-answer completion rejection + deep section extraction
- WP4: CAPTCHA / unusual-traffic CHECKPOINT -> BLOCKED/WAITING_FOR_USER transitions,
       PendingInteraction registration, zero duplicate challenge retries, and resume validation
- WP5: SAMBrowserProfileStore visibility/profile persistence + owned-only foreground helper
- WP6: VerifierAgent session/correlation IDs, non-negative TTS reset on repeat speak,
       'in red bus' fragment clarification/continuity, and structured decision records
"""

from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)


# ---------------------------------------------------------------------------
# WP1: Source vs Topic Integrity & Contextual Open-Page Follow-ups
# ---------------------------------------------------------------------------

def test_wp1_explicit_source_beats_topic_alias():
    from capabilities.browser.url_normalizer import (
        extract_browser_goal_metadata,
        extract_explicit_source_site,
        looks_like_autonomous_web_task,
    )

    q1 = "Explain the python documentation opened in Wikipedia."
    assert extract_explicit_source_site(q1) == "wikipedia"
    meta = extract_browser_goal_metadata(q1)
    assert meta["site"] == "wikipedia"
    assert meta["source_constraint"] == "wikipedia"
    assert "wikipedia.org" in meta["required_domains"]
    assert "docs.python.org" not in str(meta["url"]).lower()
    assert meta["prefers_open_page"] is True
    assert looks_like_autonomous_web_task(q1) is True

    q2 = "Can you just go through the Wikipedia document that has opened and tell me who began working on Python in late 1980s?"
    assert extract_explicit_source_site(q2) == "wikipedia"
    meta2 = extract_browser_goal_metadata(q2)
    assert "wikipedia.org" in meta2["required_domains"]
    assert meta2["prefers_open_page"] is True
    assert looks_like_autonomous_web_task(q2) is True


def test_wp1_main_agent_resolves_dec12_open_wikipedia_followups():
    from agents.main_agent import MainAgent, MainAgentContext
    from contracts.agents.intent import IntentType

    agent = MainAgent()
    ctx = MainAgentContext(
        user_text="",
        session_id="sess_682006f2",
        conversation_id="default_conv",
        turn_id="t_2",
        source="VOICE",
        recent_artifacts=[
            {
                "task_id": "task_wiki_1",
                "url": "https://en.wikipedia.org/wiki/Python_(programming_language)",
                "title": "Python (programming language) - Wikipedia",
                "verified": True,
            }
        ],
    )

    d1 = agent._classify_deterministic(
        "Can you just go through the Wikipedia document that has opened and tell me who began working on Python in late 1980s?",
        ctx,
    )
    assert d1 is not None
    assert d1.intent_type == IntentType.ACTIONABLE_TASK
    assert d1.metadata.get("resolved_url") == "https://en.wikipedia.org/wiki/Python_(programming_language)"
    assert d1.metadata.get("reuse_open_page") is True
    assert "wikipedia.org" in (d1.metadata.get("required_domains") or [])

    d2 = agent._classify_deterministic(
        "Explain the python documentation opened in Wikipedia.",
        ctx,
    )
    assert d2 is not None
    assert d2.intent_type == IntentType.ACTIONABLE_TASK
    assert d2.metadata.get("resolved_url") == "https://en.wikipedia.org/wiki/Python_(programming_language)"
    assert "docs.python.org" not in d2.normalized_user_request.lower()

    # Cross-domain safety: GitHub artifact must NOT satisfy an explicit Wikipedia open-page reference
    ctx_wrong = MainAgentContext(
        user_text="",
        session_id="sess_682006f2",
        recent_artifacts=[{"task_id": "t_gh", "url": "https://github.com/python/cpython", "verified": True}],
    )
    d3 = agent._classify_deterministic(
        "Can you just go through the Wikipedia document that has opened and tell me about it?",
        ctx_wrong,
    )
    assert d3 is not None
    assert d3.intent_type == IntentType.CLARIFICATION_REQUIRED


# ---------------------------------------------------------------------------
# WP2: Bus Search Routing & Parameter Integrity
# ---------------------------------------------------------------------------

def test_wp2_redbus_plan_consolidated_under_perform_web_task_with_exact_fields():
    from orchestration.planning.planner import Planner
    from interaction.sessions.context import SessionContext, TurnContext

    planner = Planner(model_manager=None)
    sess = SessionContext(session_id="sess_test")
    turn = TurnContext(turn_id="turn_1", session_id="sess_test", user_input="")

    goal = "Check available buses from Bangalore to Nellore on January 1st 2027 in redBus."
    out = planner._try_heuristic_plan(goal, sess.session_id, turn.turn_id)
    assert out is not None
    assert len(out.tasks) == 1
    step = out.tasks[0]
    assert step.tool_name == "browser.perform_web_task"
    args = step.tool_args
    v = args.get("variables") or {}
    c = args.get("constraints") or {}
    assert args.get("url") == "https://www.redbus.in"
    assert v.get("site") == "redbus"
    assert v.get("origin") in ("Bangalore", "Bengaluru")
    assert v.get("destination") == "Nellore"
    assert v.get("date") == "2027-01-01"
    assert v.get("operation") == "availability_search"
    assert c.get("no_booking") is True
    assert "redbus.in" in (c.get("required_domains") or [])


def test_wp2_january_never_misclassified_as_platform(tmp_path):
    from capabilities.browser.task_manager import BrowserTaskManager
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    from persistence.task_state_store import TaskStateStore
    from contracts.browser import BrowserGoal

    db_file = str(tmp_path / "wp2_tasks.db")
    store = TaskStateStore(db_path=db_file)
    provider = TestBrowserObservationProvider(
        html="<html><title>redBus</title><body><p>Available buses from Bangalore to Nellore</p></body></html>",
        url="https://www.redbus.in/",
        title="redBus",
    )
    btm = BrowserTaskManager(state_store=store, observation_provider=provider)

    with patch("capabilities.browser.task_manager.get_platform_discovery") as mock_disc:
        res = btm.execute_goal(
            BrowserGoal(
                goal_type="web_task",
                platform="redbus",
                origin="Bangalore",
                destination="Nellore",
                date="2027-01-01",
                milestones=["NAVIGATE", "INTERACT", "COMPLETE"],
                variables={"site": "redbus", "origin": "Bangalore", "destination": "Nellore", "date": "2027-01-01"},
                constraints={"required_domains": ["redbus.in"], "no_booking": True},
                raw_text="Check available buses from Bangalore to Nellore on January 1st 2027 in redBus.",
            ),
            max_steps=1,
        )
        # Known redbus URL resolved directly without falling back to PlatformDiscovery('january')
        mock_disc.assert_not_called()
        assert res.data is not None


# ---------------------------------------------------------------------------
# WP3: Wrong-Source & Inability-to-Answer Completion Rejection
# ---------------------------------------------------------------------------

def test_wp3_rejects_wrong_domain_and_inability_to_answer(tmp_path):
    from capabilities.browser.task_manager import BrowserTaskManager
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    from contracts.browser import BrowserObservation, BrowserTaskContext, BrowserTaskStateEnum
    from persistence.task_state_store import TaskStateStore

    store = TaskStateStore(db_path=str(tmp_path / "wp3.db"))
    provider = TestBrowserObservationProvider(
        html="<html><title>Python 3.14 documentation</title><body><main><p>Official Python docs</p></main></body></html>",
        url="https://docs.python.org/3/",
        title="3.14.2 Documentation",
    )
    btm = BrowserTaskManager(state_store=store, observation_provider=provider)
    ctx = BrowserTaskContext(
        task_id="btask_wrong_src",
        goal="Explain the python documentation opened in Wikipedia.",
        status=BrowserTaskStateEnum.VERIFYING,
        constraints={"required_domains": ["wikipedia.org"], "deliverables": ["grounded_answer"]},
    )
    obs = BrowserObservation(
        observation_id="obs_1",
        url="https://docs.python.org/3/",
        title="3.14.2 Documentation",
        visible_text_summary="Official Python documentation homepage",
    )

    res = btm._build_grounded_completion(ctx, obs, step=2)
    assert res.verified is False
    assert res.error == "GoalEvidenceIncomplete"
    assert res.data.get("goal_criteria_verified") is False
    assert ctx.status == BrowserTaskStateEnum.FAILED

    # Even if domain is unverified or not constrained, inability text must never pass as COMPLETED
    assert btm._is_answer_inability_or_mismatch(
        "There is no evidence in the verified page content; docs.python.org/3/ is not a Wikipedia page."
    ) is True


# ---------------------------------------------------------------------------
# WP4: CAPTCHA Transitions, PendingInteraction Registration & Resume Guard
# ---------------------------------------------------------------------------

def test_wp4_captcha_pause_legal_transition_and_resume_validation(tmp_path):
    from capabilities.browser.task_manager import BrowserTaskManager
    from capabilities.browser.observation_provider import TestBrowserObservationProvider
    from contracts.browser import BrowserTaskContext, BrowserTaskStateEnum
    from interaction.pending.pending_interaction import get_pending_interaction_manager, reset_pending_interaction_manager
    from persistence.task_state_store import TaskStateStore

    reset_pending_interaction_manager()
    try:
        store = TaskStateStore(db_path=str(tmp_path / "wp4.db"))
        captcha_html = (
            "<html><head><title>Sorry</title></head>"
            "<body><p>Our systems have detected unusual traffic from your computer network.</p>"
            "<div class='g-recaptcha'></div></body></html>"
        )
        provider = TestBrowserObservationProvider(
            html=captcha_html,
            url="https://www.google.com/sorry/index?continue=https://www.google.com/search?q=january",
            title="https://www.google.com/sorry/index",
        )
        btm = BrowserTaskManager(state_store=store, observation_provider=provider)

        # Verify CHECKPOINT -> BLOCKED is now legal too
        c_chk = BrowserTaskContext(task_id="btask_chk", goal="Test", status=BrowserTaskStateEnum.CHECKPOINT)
        c_chk.transition_to(BrowserTaskStateEnum.BLOCKED, reason="Policy block")
        assert c_chk.status == BrowserTaskStateEnum.BLOCKED

        ctx = btm.create_task(
            goal="Search example test",
            variables={"session_id": "sess_wp4", "parent_task_id": "parent_wp4", "scheduler_step_id": "step_wp4"},
            milestones=["NAVIGATE", "INTERACT", "COMPLETE"],
        )
        res = btm.execute_task_loop(ctx, max_steps=3)
        assert res.verified is False
        assert res.error is None
        assert res.data.get("waiting_for_user") is True
        assert res.data.get("captcha_required") is True
        assert ctx.status == BrowserTaskStateEnum.WAITING_FOR_USER

        # PendingInteraction must be registered cleanly for the frontend BrowserInteractionCard
        pim = get_pending_interaction_manager()
        pi = pim.get_by_task_id(ctx.task_id)
        assert pi is not None
        assert pi.question_type == "HUMAN_VERIFICATION"
        assert pi.known_entities.get("scheduler_step_id") == "step_wp4"

        # If user clicks Resume while CAPTCHA is STILL active, reject completion and remain WAITING_FOR_USER
        res_still = btm.resume_task(ctx.task_id, user_input="Done", max_steps=3)
        assert res_still.data.get("waiting_for_user") is True
        assert btm.state_store.load_browser_task_context(ctx.task_id).status == BrowserTaskStateEnum.WAITING_FOR_USER

        # Now clear the challenge page and verify resume succeeds smoothly
        provider._html = "<html><head><title>Result Page</title></head><body><main><p>Guido van Rossum began working on Python in late 1980s at CWI.</p></main></body></html>"
        provider._url = "https://en.wikipedia.org/wiki/Python_(programming_language)"
        provider._title = "Python (programming language) - Wikipedia"
        ctx_saved = btm.state_store.load_browser_task_context(ctx.task_id)
        ctx_saved.constraints = {"deliverables": ["grounded_answer"], "required_domains": ["wikipedia.org"]}
        ctx_saved.current_milestone = "INTERACT"
        btm.state_store.save_browser_task_context(ctx_saved)

        res_ok = btm.resume_task(ctx.task_id, user_input="Done", max_steps=3)
        assert res_ok.verified is True
        assert "1980s" in (res_ok.data.get("answer") or "") or "Wikipedia" in (res_ok.data.get("answer") or "")
    finally:
        reset_pending_interaction_manager()


# ---------------------------------------------------------------------------
# WP5: Profile & Visibility Persistence + Owned Foreground Verification
# ---------------------------------------------------------------------------

def test_wp5_profile_store_visibility_and_owned_foreground_isolation(tmp_path):
    from capabilities.browser.drivers.browser_lifecycle import SAMBrowserProfileStore
    from capabilities.browser.drivers.chrome.chrome_window_manager import ChromeWindowInfo, ChromeWindowManager

    store = SAMBrowserProfileStore(root_dir=tmp_path / "profiles")
    assert store.get_visibility_preference() == "visible"
    assert store.set_visibility_preference("background") == "background"
    # Reload from disk to verify persistence across restarts
    store2 = SAMBrowserProfileStore(root_dir=tmp_path / "profiles")
    assert store2.get_visibility_preference() == "background"
    store2.set_visibility_preference("visible")
    assert SAMBrowserProfileStore(root_dir=tmp_path / "profiles").get_visibility_preference() == "visible"

    # Owned PID isolation: never touch personal Chrome window PID 9999 when owned_pid is 1234
    cwm = ChromeWindowManager()
    personal_win = ChromeWindowInfo(hwnd=101, title="Personal Gmail - Google Chrome", pid=9999, is_visible=True, is_iconic=False, is_focused=True)
    with patch.object(cwm, "enumerate_chrome_windows", return_value=[personal_win]), \
         patch.object(cwm, "get_foreground_hwnd", return_value=101), \
         patch.object(cwm, "focus_chrome") as mock_focus:
        out = cwm.focus_owned_chrome(owned_pid=1234)
        assert out["verified"] is False
        assert out["status"] == ChromeWindowManager.CHROME_NOT_FOUND
        mock_focus.assert_not_called()


# ---------------------------------------------------------------------------
# WP6: Telemetry Correlation, TTS Latency Clamp & Fragment Continuity
# ---------------------------------------------------------------------------

def test_wp6_verifier_correlation_latency_and_fragment_continuity():
    from agents.verifier_agent import VerifierAgent
    from contracts.action_result import ActionResult
    from core import latency_instrumentation
    from core.request_context import task_scope
    from agents.main_agent import MainAgent, MainAgentContext
    from contracts.agents.intent import IntentType

    # 1. VerifierAgent fills non-empty session_id & correlation_id from ExecutionContext / request scope
    emitted = []
    va = VerifierAgent()
    task = MagicMock(task_id="t_v1", attempt_id="att_v1", tool_name="browser.open", metadata={})
    res = ActionResult.execution_success(action="browser.open", message="ok", data={"url": "https://example.com"})
    ctx = MagicMock(session_id="sess_verify_1", request_id="req_verify_1", turn_id="turn_1", input_context={})
    with patch("agents.verifier_agent.emit_event", side_effect=lambda et, ed: emitted.append((et, ed))), \
         task_scope(request_id="req_verify_1", task_id="t_v1", session_id="sess_verify_1"):
        va.verify_task(task, res, context=ctx)
    assert emitted
    for _et, payload in emitted:
        assert payload["session_id"] == "sess_verify_1"
        assert payload["correlation_id"] == "req_verify_1"

    # 2. Multi-speak on same request_id resets stale downstream TTS timestamps -> zero negative latency
    latency_instrumentation.clear_metrics()
    latency_instrumentation.mark("req_tts_1", "TTS_REQUEST_START", 100.0)
    latency_instrumentation.mark("req_tts_1", "TTS_FIRST_AUDIO_READY", 101.2)
    latency_instrumentation.mark("req_tts_1", "AUDIO_PLAYBACK_START", 101.25)
    latency_instrumentation.mark("req_tts_1", "TTS_REQUEST_START", 112.0)
    s1 = latency_instrumentation.get_stage_summary("req_tts_1")
    assert "tts_synth_latency_ms" not in s1["metrics_ms"]
    assert "audio_start_latency_ms" not in s1["metrics_ms"]
    latency_instrumentation.mark("req_tts_1", "TTS_FIRST_AUDIO_READY", 113.1)
    s2 = latency_instrumentation.get_stage_summary("req_tts_1")
    assert 1099.0 <= s2["metrics_ms"]["tts_synth_latency_ms"] <= 1101.0

    # 3. 'in red bus' standalone targeted clarification vs pending clarification continuation
    ma = MainAgent()
    dec_standalone = ma._classify_deterministic("in red bus", MainAgentContext(user_text="in red bus", session_id="s1"))
    assert dec_standalone is not None
    assert dec_standalone.intent_type == IntentType.CLARIFICATION_REQUIRED
    assert "redbus" in dec_standalone.user_facing_clarification.lower()

    dec_cont = ma._classify_deterministic(
        "in red bus",
        MainAgentContext(
            user_text="in red bus",
            session_id="s1",
            pending_interaction={
                "workflow_type": "clarification",
                "original_request": "Check available buses from Bangalore to Nellore tomorrow",
            },
        ),
    )
    assert dec_cont is not None
    assert dec_cont.intent_type == IntentType.ACTIONABLE_TASK
    assert "redbus" in dec_cont.normalized_user_request.lower()
    assert "Bangalore" in dec_cont.normalized_user_request
