"""Phase 16R-A WP1-WP5 Automated Production-Path Regression & Admission Tests."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agents.main_agent import MainAgentContext, _is_private_preference_query
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from capabilities.browser.drivers.browser_lifecycle import (
    BrowserAttachmentPolicy,
    BrowserLifecycleManager,
    SAMBrowserProfileStore,
)
from capabilities.browser.navigation_lifecycle import BrowserNavigationLifecycle
from contracts.action_result import ActionResult
from contracts.browser import BrowserTaskContext
from core.app_resolver import get_app_resolver
from interaction.sessions.manager import SessionContext, TurnContext


@pytest.fixture
def isolated_p16ra_runtime(tmp_path, monkeypatch):
    db_path = tmp_path / "p16ra.db"
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SAM_DATABASE_PATH", str(db_path))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(tmp_path / "p16ra_mem.db"))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(tmp_path / "p16ra_contacts.db"))
    rt = build_runtime(isolated=False, db_path=str(db_path), max_workers=2)
    try:
        yield rt, tmp_path
    finally:
        shutdown(rt)


def test_wp1_main_agent_and_planner_distinctions(isolated_p16ra_runtime):
    """WP1: Website nav, browser launch, web search, autonomous research, desktop launch, chat, and negations separate cleanly."""
    rt, _ = isolated_p16ra_runtime
    ma = rt.main_agent
    planner = rt.orchestrator.get_planner() if hasattr(rt.orchestrator, "get_planner") else None
    if planner is None:
        from orchestration.planning.planner import Planner
        planner = Planner(tool_registry=rt.tool_registry)

    sess = SessionContext(session_id="s_p16ra")

    # 1. Website navigation -> ACTIONABLE_TASK + browser.open (never desktop.open_app)
    for phrase, exp_url in (
        ("Open Wikipedia in Chrome.", "https://www.wikipedia.org"),
        ("Open GitHub in Chrome.", "https://github.com"),
        ("Open https://example.com in Chrome.", "https://example.com"),
    ):
        dec = ma.classify_sync(MainAgentContext(user_text=phrase, session_id="s_p16ra", source="TEXT"))
        assert dec.intent_type.value == "ACTIONABLE_TASK", phrase
        assert dec.metadata.get("layer") == "L1_DETERMINISTIC", phrase
        plan = planner.plan(sess, TurnContext(turn_id=f"t_{hash(phrase)}", session_id="s_p16ra"), phrase)
        assert len(plan.tasks) == 1
        assert plan.tasks[0].tool_name == "browser.open"
        assert plan.tasks[0].tool_args["url"] == exp_url

    # 2. Browser launch ("Open Chrome") -> browser.open about:blank
    chrome_dec = ma.classify_sync(MainAgentContext(user_text="Open Chrome.", session_id="s_p16ra", source="TEXT"))
    assert chrome_dec.intent_type.value == "ACTIONABLE_TASK"
    chrome_plan = planner.plan(sess, TurnContext(turn_id="t_chrome", session_id="s_p16ra"), "Open Chrome.")
    assert chrome_plan.tasks[0].tool_name == "browser.open"
    assert chrome_plan.tasks[0].tool_args["url"] == "about:blank"

    # 3. Desktop app launch ("Open Notepad") -> desktop.open_app
    note_dec = ma.classify_sync(MainAgentContext(user_text="Open Notepad.", session_id="s_p16ra", source="TEXT"))
    assert note_dec.intent_type.value == "ACTIONABLE_TASK"
    note_plan = planner.plan(sess, TurnContext(turn_id="t_note", session_id="s_p16ra"), "Open Notepad.")
    assert note_plan.tasks[0].tool_name == "desktop.open_app"
    assert note_plan.tasks[0].tool_args["app_name"].lower() == "notepad"

    # 4. Web search -> browser.search with separate site + query
    srch_dec = ma.classify_sync(MainAgentContext(user_text="Search Wikipedia for Python programming", session_id="s_p16ra", source="TEXT"))
    assert srch_dec.intent_type.value == "ACTIONABLE_TASK"
    srch_plan = planner.plan(sess, TurnContext(turn_id="t_srch", session_id="s_p16ra"), "Search Wikipedia for Python programming")
    assert srch_plan.tasks[0].tool_name == "browser.search"
    assert srch_plan.tasks[0].tool_args["site"] == "wikipedia"
    assert srch_plan.tasks[0].tool_args["query"] == "Python programming"

    # 5. Historical 149-char Wikipedia Python research -> must NOT hit private memory clarification
    q_149 = "Using Wikipedia, search for the Python programming language and tell me who created it, when it was first released, and provide the source page link."
    assert len(q_149) == 149
    assert _is_private_preference_query(q_149) is False
    dec_149 = ma.classify_sync(MainAgentContext(user_text=q_149, session_id="s_p16ra", source="TEXT"))
    assert dec_149.intent_type.value == "ACTIONABLE_TASK"
    plan_149 = planner.plan(sess, TurnContext(turn_id="t_149", session_id="s_p16ra"), q_149)
    assert plan_149.tasks[0].tool_name == "browser.perform_web_task"
    assert plan_149.tasks[0].tool_args["site"] == "wikipedia"

    # 6. Informational chat & explicit negation -> CHAT with zero browser invocations
    chat_dec = ma.classify_sync(MainAgentContext(user_text="What is Wikipedia?", session_id="s_p16ra", source="TEXT"))
    assert chat_dec.intent_type.value == "CHAT"

    neg_dec = ma.classify_sync(MainAgentContext(user_text="Don't open Wikipedia.", session_id="s_p16ra", source="TEXT"))
    assert neg_dec.intent_type.value == "CHAT"
    assert neg_dec.metadata.get("negated_command_blocked") is True


def test_wp1_app_resolver_never_fuzzy_matches_web_targets_to_chrome():
    """WP1: AppResolver must reject 'Wikipedia in Chrome' instead of fuzzy-matching Chrome.exe."""
    resolver = get_app_resolver()
    resolved, conf, method = resolver.resolve("Wikipedia in Chrome")
    assert resolved is None
    assert conf == 0.0
    assert method == "rejected_web_target"


def test_wp2_profile_selection_public_vs_account_and_blank_dest_fail_closed(tmp_path):
    """WP2: Public read-only uses default managed profile automatically; account-specific prompts user; blank destination fails closed."""
    store = SAMBrowserProfileStore(root_dir=tmp_path / "profiles")
    store.ensure_profile("sam_default", "SAM Default")
    store.ensure_profile("sam_work", "Work Profile")
    lm = BrowserLifecycleManager(profile_store=store)

    prof_pub, sel_pub = lm.resolve_profile(session_id="s_pub", require_account_profile=False)
    assert sel_pub is None
    assert prof_pub is not None
    assert prof_pub.profile_id == "sam_default"

    prof_acc, sel_acc = lm.resolve_profile(session_id="s_acc", require_account_profile=True)
    assert prof_acc is None
    assert sel_acc is not None
    assert sel_acc.requires_profile_selection is True

    # Blank actual URL must NOT verify target_domain="wikipedia.org"
    nav = BrowserNavigationLifecycle()
    fake_engine = MagicMock()
    fake_engine.navigate.return_value = SimpleNamespace(success=True)
    fake_engine.wait_for.return_value = True
    fake_engine.inspect_page.return_value = ("<html></html>", "about:blank", "")
    ctx = BrowserTaskContext(task_id="bt_blank", goal="Navigate to https://www.wikipedia.org")
    sess = MagicMock(active_tab_id="tab_1", session_id="bs_1")
    ok, _obs, verif = nav.execute(ctx, sess, "https://www.wikipedia.org", engine=fake_engine)
    assert ok is False
    assert verif.verified is False
    assert verif.status == "NOT_MATCHED"


def test_wp3_wp4_provenance_source_text_and_error_details_preserved(isolated_p16ra_runtime, caplog):
    """WP3 & WP4: TEXT submissions preserve source=TEXT in request_context, failures preserve error_details and emit SAM_RESPONSE."""
    from fastapi.testclient import TestClient
    from server.app import app
    from server.auth import get_session_token
    from providers.llm.gateway import generate_chat
    import time

    rt, _ = isolated_p16ra_runtime
    captured_sources = []

    def _fake_classify(ctx, cancellation_token=None):
        from core.request_context import get_request_metadata
        captured_sources.append(get_request_metadata().get("source"))
        return rt.main_agent.__class__.classify_sync(rt.main_agent, ctx, cancellation_token=cancellation_token)

    user_events = []
    rt.event_bus.subscribe("USER_EVENT", lambda _t, d: user_events.append(d), owner_id="test_p16ra")

    client = TestClient(app)
    tok = get_session_token()
    headers = {"X-Session-Token": tok} if tok else {}

    with patch.object(rt.main_agent, "classify_sync", side_effect=_fake_classify), \
         patch("capabilities.browser.tools.BrowserOpenTool._do_execute", return_value=ActionResult.execution_failure(action="browser.open", error="Simulated attachment failure: Chrome port unreachable", error_type="NoUsableCDPSession", retryable=False)):
        res = client.post("/api/commands", json={"source": "TEXT", "text": "Open Wikipedia in Chrome.", "metadata": {"session_id": "sess_wp4"}}, headers=headers)
        assert res.status_code == 200
        deadline = time.time() + 10.0
        tasks = []
        while time.time() < deadline:
            tl = client.get("/api/tasks?session_id=sess_wp4", headers=headers).json()["tasks"]
            if tl and tl[0]["status"] == "FAILED":
                tasks = tl
                break
            time.sleep(0.1)

    assert captured_sources == ["TEXT"]
    assert tasks
    det = client.get(f"/api/tasks/{tasks[0]['task_id']}", headers=headers).json()
    final_res = (det.get("recovery_state") or {}).get("final_result") or {}
    assert final_res.get("error_details") is not None
    assert "Simulated attachment failure" in str(final_res["error_details"].get("primary_error", ""))
    assert final_res.get("summary") != "Task outcome: FAILED"
    # Verify visible SAM_RESPONSE failure notification was emitted for TEXT session
    sam_notifs = [e for e in user_events if (e.get("data", e) if isinstance(e, dict) else {}).get("type") == "SAM_RESPONSE"]
    assert sam_notifs
    assert any("Simulated attachment failure" in str(e) for e in sam_notifs)



def test_wp3_cold_classification_and_timeout_fallback_preserves_browser_navigation(isolated_p16ra_runtime):
    """WP3: Unloaded cold local model routes simple browser nav at Layer 1 (<50ms) and timeout fallback preserves browser_navigation."""
    import time
    from interaction.sessions.context import SessionContext, TurnContext
    from orchestration.planning.planner import Planner

    rt, _ = isolated_p16ra_runtime
    ma = rt.main_agent
    planner = Planner(tool_registry=rt.tool_registry)
    sess = SessionContext(session_id="s_wp3")

    # 1. With unloaded local model runtime, B01 completes sub-50ms via Layer 1
    ma._local_routing_runtime = None
    t0 = time.perf_counter()
    dec = ma.classify_sync(MainAgentContext(user_text="Open Wikipedia in Chrome.", session_id="s_wp3", source="TEXT"))
    dur_ms = (time.perf_counter() - t0) * 1000.0
    assert dec.intent_type.value == "ACTIONABLE_TASK"
    assert dec.metadata.get("layer") == "L1_DETERMINISTIC"
    assert dur_ms < 50.0

    # 2. Even if L1 is bypassed and L2/model hits TimeoutError -> _fallback_classification preserves browser_navigation
    ctx = MainAgentContext(user_text="Open Wikipedia in Chrome.", session_id="s_wp3", source="TEXT")
    fb = ma._fallback_classification(ctx, reason="model_timeout_after_12s")
    assert fb.intent_type.value == "ACTIONABLE_TASK"
    assert fb.metadata.get("fallback_domain") == "browser_navigation"

    # 3. Planner STILL plans browser.open (not desktop.open_app) from fallback decision
    plan = planner.plan(sess, TurnContext(turn_id="t_fb", session_id="s_wp3"), fb.normalized_user_request)
    assert len(plan.tasks) == 1
    assert plan.tasks[0].tool_name == "browser.open"
    assert plan.tasks[0].tool_args["url"] == "https://www.wikipedia.org"
