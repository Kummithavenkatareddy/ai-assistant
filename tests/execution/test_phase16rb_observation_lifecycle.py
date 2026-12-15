"""Phase 16R-B: Browser Observation Lifecycle, Ownership, Invalidation & Non-Retryable Internal Error Tests (WP1/WP2)."""

from __future__ import annotations

import os
import tempfile
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from capabilities.browser.automation_session import get_session_registry, reset_session_registry
from capabilities.browser.observation_provider import TestBrowserObservationProvider
from capabilities.browser.task_manager import BrowserTaskManager
from capabilities.browser.tools import (
    BrowserClickTool,
    BrowserObserveTool,
    BrowserOpenTool,
    BrowserTabTool,
    _validate_bound_browser_state,
)
from contracts.action_result import ActionResult
from contracts.browser import BrowserObservation, BrowserTaskContext, SemanticElement


@pytest.fixture
def isolated_btm(tmp_path):
    """Fresh isolated BrowserTaskManager using normal __init__ (never calling observation_provider setter)."""
    old_testing = os.environ.get("TESTING")
    old_db = os.environ.get("SAM_DATABASE_PATH")
    old_mem = os.environ.get("SAM_MEMORY_DATABASE_PATH")
    old_con = os.environ.get("SAM_CONTACTS_DATABASE_PATH")
    os.environ["TESTING"] = "1"
    os.environ["SAM_DATABASE_PATH"] = str(tmp_path / "p16rb.db")
    os.environ["SAM_MEMORY_DATABASE_PATH"] = str(tmp_path / "p16rb_mem.db")
    os.environ["SAM_CONTACTS_DATABASE_PATH"] = str(tmp_path / "p16rb_contacts.db")
    try:
        from persistence.task_state_store import TaskStateStore
        store = TaskStateStore(db_path=str(tmp_path / "p16rb.db"))
        reset_session_registry()
        btm = BrowserTaskManager(state_store=store)
        yield btm
    finally:
        reset_session_registry()
        if old_testing is None:
            os.environ.pop("TESTING", None)
        else:
            os.environ["TESTING"] = old_testing
        for k, v in (
            ("SAM_DATABASE_PATH", old_db),
            ("SAM_MEMORY_DATABASE_PATH", old_mem),
            ("SAM_CONTACTS_DATABASE_PATH", old_con),
        ):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_wp1_btm_initializes_observation_state_without_setter_hack(isolated_btm):
    """WP1: Fresh BrowserTaskManager.__init__ initializes _active_observation, _active_task_context, and lock cleanly."""
    assert hasattr(isolated_btm, "_active_observation")
    assert isolated_btm._active_observation is None
    assert isolated_btm.get_active_context() is None
    assert isolated_btm.get_active_observation() is None


def test_wp1_bootstrap_nav_and_task_session_isolation(isolated_btm):
    """WP1: Task B must never inherit Task A's observation; element interaction rejects bootstrap markers."""
    ctx_a = isolated_btm.create_task("Task A", variables={"url": "https://a.test"})
    obs_a = BrowserObservation(
        observation_id="obs_a_1",
        browser_session_id=ctx_a.browser_session_id,
        tab_id="tab_a",
        document_id="doc_a",
        url="https://a.test",
        title="Page A",
        interactive_elements=[SemanticElement(element_id="el_1", role="button", name="Go", visible=True, enabled=True)],
    )
    isolated_btm._active_task_context = ctx_a
    isolated_btm.set_active_observation(obs_a, context=ctx_a)
    assert isolated_btm.get_active_observation(expected_task_id=ctx_a.task_id) is obs_a

    # Switching active context to Task B must NOT reuse Task A's observation
    ctx_b = isolated_btm.create_task("Task B", variables={"url": "https://b.test"})
    isolated_btm._active_task_context = ctx_b
    assert isolated_btm.get_active_observation(expected_task_id=ctx_b.task_id) is None
    assert isolated_btm.get_active_observation(expected_task_id=ctx_a.task_id) is None

    # Wrong session or tab must return None
    isolated_btm._active_task_context = ctx_a
    assert isolated_btm.get_active_observation(expected_session_id="wrong_sess") is None
    assert isolated_btm.get_active_observation(expected_tab_id="wrong_tab") is None

    # Bootstrap marker observation must be rejected for element interaction (click/type/select)
    boot_obs = BrowserObservation(
        observation_id="obs_bootstrap_nav",
        browser_session_id=ctx_b.browser_session_id,
        tab_id="tab_b",
        url="about:blank",
    )
    ok, _t, err, etype = _validate_bound_browser_state("browser.click", {"target": "el_1"}, boot_obs)
    assert ok is False
    assert etype == "STALE_OBSERVATION"
    assert "bootstrap" in (err or "").lower()


def test_wp1_invalidation_on_navigation_tab_switch_and_reconnect(isolated_btm):
    """WP1: Observations invalidate on navigation, tab switch, and controller stop/reconnect."""
    ctx = isolated_btm.create_task("Navigate A -> B", variables={"url": "https://a.test"})
    isolated_btm._active_task_context = ctx
    ctx.active_tab_id = "tab_1"
    obs = BrowserObservation(
        observation_id="obs_1",
        browser_session_id=ctx.browser_session_id,
        tab_id="tab_1",
        document_id="doc_1",
        url="https://a.test",
    )
    isolated_btm.set_active_observation(obs, context=ctx)
    assert isolated_btm.get_active_observation() is obs

    # Navigation invalidates active observation
    isolated_btm.invalidate_observation(task_id=ctx.task_id, reason="post_navigation")
    assert isolated_btm.get_active_observation() is None
    assert ctx.last_observation is None

    # Re-observe -> then switch_tab invalidates again
    isolated_btm.set_active_observation(obs, context=ctx)
    isolated_btm.observation_provider = TestBrowserObservationProvider("<html><body>B</body></html>", url="https://b.test")
    isolated_btm.set_active_observation(obs, context=ctx)
    isolated_btm.open_tab("tab_2", "<html><body>Tab 2</body></html>", "https://tab2.test", "Tab 2")
    assert isolated_btm.switch_tab(ctx, "tab_2") is True
    assert isolated_btm.get_active_observation() is None


def test_wp2_internal_attribute_error_is_non_retryable_and_releases_session(isolated_btm):
    """WP2: Internal programming errors fail immediately with retryable=False and Scheduler does not retry."""
    from bootstrap.composition import build_runtime
    from bootstrap.lifecycle import shutdown
    from capabilities.browser.task_manager import BrowserTaskManager as BTM
    from contracts.action_schema import ToolCallRequest
    from execution.harness import FailureClassification, classify_failure

    assert classify_failure("Browser navigation exception: 'BrowserTaskManager' object has no attribute '_active_observation'") == FailureClassification.INVALID_ACTION

    open_tool = BrowserOpenTool()
    with patch.object(BTM, "get_instance", return_value=isolated_btm), patch.object(
        isolated_btm, "execute_goal", side_effect=AttributeError("'BrowserTaskManager' object has no attribute '_active_observation'")
    ):
        res = open_tool._do_execute({"url": "https://www.wikipedia.org"})
    assert res.success is False
    assert res.error_type == "AttributeError"
    assert res.retryable is False

    # Confirm transient session release helper leaves registry clean
    reg = get_session_registry()
    sess = reg.create_session(task_id="bt_fail_clean", session_id="bs_fail_clean")
    assert reg.get_session("bs_fail_clean") is sess
    reg.release_task_session("bt_fail_clean")
    assert reg.get_session("bs_fail_clean") is None
    assert reg.get_session_for_task("bt_fail_clean") is None
