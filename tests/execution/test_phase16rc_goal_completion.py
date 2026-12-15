"""Phase 16R-C: Browser Intent Admission, Contextual Continuity, Goal Verification & Metadata Tests."""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from agents.main_agent import MainAgent, MainAgentContext
from capabilities.browser.observation_provider import TestBrowserObservationProvider
from capabilities.browser.task_manager import BrowserTaskManager
from capabilities.browser.verification import BrowserVerifier
from contracts.action_result import ActionResult
from contracts.agents.intent import IntentType
from contracts.browser import BrowserGoal, BrowserObservation, SemanticElement
from contracts.planner import PlannedTask, PlannerOutput
from orchestration.planning.planner import Planner
from orchestration.planning.validator import PlanValidationError, PlanValidator


def test_wp1_browser_research_admission_prohibition_and_negative_controls(tmp_path, monkeypatch):
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATABASE_PATH", str(tmp_path / "p16rc_wp1.db"))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(tmp_path / "p16rc_wp1_mem.db"))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(tmp_path / "p16rc_wp1_con.db"))

    ma = MainAgent()
    b04 = "Using Wikipedia, find out who created Python, when it was first released, and explain three important features of Python. Provide the source link."
    b06 = "Open the official Python documentation and find the documentation for asyncio.TaskGroup. Explain how it handles exceptions and give me the documentation link."
    b07 = "Open redBus and find buses from Bengaluru to Chennai on December 12, 2026, departing between 6 AM and noon. Show me the five cheapest available options with operator, departure time, bus type and price. Do not book anything."

    for prompt in (b04, b06, b07):
        dec = ma.classify_sync(MainAgentContext(user_text=prompt, session_id="s_rc1", source="TEXT"))
        assert dec.intent_type == IntentType.ACTIONABLE_TASK
        fb = ma._fallback_classification(MainAgentContext(user_text=prompt, session_id="s_rc1", source="TEXT"), reason="timeout")
        assert fb.intent_type == IntentType.ACTIONABLE_TASK

    # Negative controls must NEVER enter browser execution
    for chat_q in (
        "What is asyncio.TaskGroup?",
        "Who created Python?",
        "Don't open redBus.",
        "What if I opened redBus and searched Bengaluru to Chennai?",
    ):
        dec = ma.classify_sync(MainAgentContext(user_text=chat_q, session_id="s_rc1", source="TEXT"))
        assert dec.intent_type == IntentType.CHAT

    rep_dec = ma.classify_sync(MainAgentContext(user_text='He said "Open Wikipedia and search Python"', session_id="s_rc1", source="TEXT"))
    assert rep_dec.intent_type == IntentType.CLARIFICATION_REQUIRED
    assert rep_dec.metadata.get("reported_speech_blocked") is True


def test_wp2_plan_validator_rejects_navigation_only_plan_and_verifies_fragment(tmp_path, monkeypatch):
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATABASE_PATH", str(tmp_path / "p16rc_wp2.db"))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(tmp_path / "p16rc_wp2_mem.db"))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(tmp_path / "p16rc_wp2_con.db"))

    b06 = "Open the official Python documentation and find the documentation for asyncio.TaskGroup. Explain how it handles exceptions and give me the documentation link."
    validator = PlanValidator()
    nav_only_plan = PlannerOutput(
        plan_id="plan_bad_nav",
        session_id="s_rc2",
        turn_id="t1",
        goal=b06,
        tasks=[
            PlannedTask(task_id="step_1", goal="Open docs", tool_name="browser.open", tool_args={"url": "https://docs.python.org/3/library/asyncio.html"}),
            PlannedTask(task_id="step_2", goal="Open anchor", tool_name="browser.open", tool_args={"url": "https://docs.python.org/3/library/asyncio.html#asyncio.TaskGroup"}, dependencies=["step_1"]),
        ],
    )
    with pytest.raises(PlanValidationError, match="navigation-only"):
        validator.validate(nav_only_plan)

    # Heuristic planner produces single autonomous browser.perform_web_task preserving fragments & deliverables
    from interaction.sessions.context import SessionContext, TurnContext
    planner = Planner()
    out = planner.plan(SessionContext(session_id="s_rc2"), TurnContext(turn_id="t1", user_input=b06), b06)
    assert len(out.tasks) == 1
    assert out.tasks[0].tool_name == "browser.perform_web_task"
    assert "asyncio.TaskGroup" in (out.tasks[0].tool_args.get("constraints", {}).get("required_fragments") or [])

    # BrowserVerifier refuses to verify empty-evidence perform_web_task even with URL
    ver = BrowserVerifier()
    empty_res = ActionResult.execution_success(action="browser.perform_web_task", data={"url": "https://docs.python.org/3/", "goal_criteria_verified": False}, verified=False)
    verified_empty = ver.verify(empty_res, context={"action": "browser.perform_web_task"})
    assert verified_empty.verified is False

    # BrowserTaskManager checks fragment presence before completion
    from persistence.task_state_store import TaskStateStore
    store = TaskStateStore(db_path=str(tmp_path / "p16rc_wp2.db"))
    btm = BrowserTaskManager(state_store=store, observation_provider=TestBrowserObservationProvider())
    ctx = btm.create_task(goal=b06, constraints={"required_fragments": ["asyncio.TaskGroup"], "deliverables": ["grounded_answer", "source_link"]})
    obs_no_frag = BrowserObservation(observation_id="o1", url="https://docs.python.org/3/library/asyncio.html", title="asyncio — Asynchronous I/O", visible_text_summary="Top index page without TaskGroup section.")
    ok1, _ = btm._evaluate_goal_completion_criteria(ctx, obs_no_frag, btm._extract_grounded_page_evidence(ctx, obs_no_frag))
    assert ok1 is False


def test_wp3_contextual_followup_and_wp4_thread_metadata_propagation(tmp_path, monkeypatch):
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATABASE_PATH", str(tmp_path / "p16rc_wp3.db"))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(tmp_path / "p16rc_wp3_mem.db"))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(tmp_path / "p16rc_wp3_con.db"))

    ma = MainAgent()
    b05 = "From that same article, explain Python's design philosophy in three points."

    # Without verified prior artifact -> asks focused clarification
    dec_missing = ma.classify_sync(MainAgentContext(user_text=b05, session_id="s_rc3_empty", source="TEXT", recent_artifacts=[]))
    assert dec_missing.intent_type == IntentType.CLARIFICATION_REQUIRED
    assert "article" in (dec_missing.user_facing_clarification or "").lower()

    # Unverified artifact (verified=False) must NOT count
    dec_unver = ma.classify_sync(MainAgentContext(user_text=b05, session_id="s_rc3_unver", source="TEXT", recent_artifacts=[{"url": "https://en.wikipedia.org/wiki/Python_(programming_language)", "verified": False}]))
    assert dec_unver.intent_type == IntentType.CLARIFICATION_REQUIRED

    # Verified completed browser artifact -> resolves cleanly to anchored ACTIONABLE_TASK
    dec_ok = ma.classify_sync(MainAgentContext(
        user_text=b05,
        session_id="s_rc3_ok",
        source="TEXT",
        recent_artifacts=[{"task_id": "t_prev", "url": "https://en.wikipedia.org/wiki/Python_(programming_language)", "title": "Python (programming language) - Wikipedia", "verified": True}],
    ))
    assert dec_ok.intent_type == IntentType.ACTIONABLE_TASK
    assert dec_ok.metadata.get("resolved_url") == "https://en.wikipedia.org/wiki/Python_(programming_language)"

    # WP4: ContextVar request_context survives BoundedAgentCallRunner worker thread boundary
    from agents._concurrency import BoundedAgentCallRunner
    from core.request_context import get_request_id, get_request_metadata, task_scope

    runner = BoundedAgentCallRunner(max_workers=2, max_in_flight=4)
    try:
        with task_scope(request_id="req_text_meta_1", source="TEXT", session_id="sess_rc_text", trigger="USER_COMMAND", user_initiated=True):
            seen = runner.run_sync(lambda: (get_request_id(), get_request_metadata()))
        assert seen[0] == "req_text_meta_1"
        assert seen[1]["source"] == "TEXT"
        assert seen[1]["session_id"] == "sess_rc_text"
    finally:
        runner.shutdown(wait=False)
