"""
Regression tests for sam — P0.2 CRITICAL FIX
Non-blocking confirmation, zero resource locks during WAITING_FOR_USER,
action capability registration, explicit permissions, and no-replan loop.
"""

import time
import threading
from unittest.mock import MagicMock, patch
import pytest

from core.models import ActionResult
from core.goal import Goal, GoalStatus
from core.confirmation_manager import ConfirmationManager, get_confirmation_manager
from core.executive_agent import ExecutiveAgent, get_required_resources_for_action
from security.permission_manager import PermissionManager, RiskLevel, get_permission_manager
from services.action_executor import ActionExecutor
from browser.website_adapters.youtube import YouTubeAdapter
from browser.browser_state import BrowserVerificationStatus


# ---------------------------------------------------------------------------
# Test 1: browser_navigate_section has an explicit SAFE classification
# ---------------------------------------------------------------------------

def test_browser_navigate_section_permission_is_safe():
    pm = PermissionManager()
    perm = pm.evaluate({"action": "browser_navigate_section", "parameters": {"section": "comedy videos"}})
    assert perm.risk == RiskLevel.SAFE, f"Expected SAFE, got {perm.risk}"
    assert perm.is_allowed is True


# ---------------------------------------------------------------------------
# Test 2: Audit: All registered browser actions have explicit permission mapping
# ---------------------------------------------------------------------------

def test_all_registered_capabilities_have_permission_mapping():
    pm = PermissionManager()
    registered_actions = [
        "browser_open", "browser_search", "browser_navigate_section",
        "browser_switch_tab", "browser_new_tab", "github_repo_search",
        "website_search", "movie_search", "bus_search", "browser_play",
        "play_video", "browser_intent", "open_app", "close_app",
        "prime_video_transaction", "hotstar_subscription", "bookmyshow_booking",
        "abhibus_booking", "redbus_booking", "browser_payment", "browser_purchase"
    ]
    for action in registered_actions:
        perm = pm.evaluate({"action": action, "parameters": {}})
        assert perm.reason != "Unrecognized action type. Treat as dangerous.", (
            f"Action '{action}' fell through to unhandled default!"
        )


# ---------------------------------------------------------------------------
# Test 3: YouTubeAdapter navigates section deterministically
# ---------------------------------------------------------------------------

def test_youtube_adapter_navigate_section_deterministic():
    adapter = YouTubeAdapter()
    
    # Mock search so we don't open real Chrome in headless unit test
    with patch.object(adapter, "search") as mock_search:
        mock_search.return_value = ActionResult(
            success=True,
            action="youtube_search",
            message="Searched YouTube for 'comedy videos'",
            data={"query": "comedy videos", "website": "youtube"},
            verified=True,
            verification_status=BrowserVerificationStatus.RESULTS_VISIBLE.value
        )
        res = adapter.navigate_section("comedy videos")
        assert res.success is True
        assert res.action == "youtube_navigate_section"
        assert res.verification_status == "RESULTS_VISIBLE"
        assert mock_search.called is True


def test_youtube_adapter_navigate_known_feed():
    adapter = YouTubeAdapter()
    
    with patch.object(adapter.nav_manager, "navigate") as mock_nav:
        mock_nav.return_value = ActionResult(
            success=True,
            action="browser_navigate",
            message="Navigated",
            verified=True,
            verification_status="OK"
        )
        res = adapter.navigate_section("trending")
        assert res.success is True
        assert res.action == "youtube_navigate_section"
        assert "trending" in str(res.data.get("url"))


# ---------------------------------------------------------------------------
# Test 4: ActionExecutor confirmation is completely non-blocking
# ---------------------------------------------------------------------------

def test_action_executor_non_blocking_confirmation():
    speech_mock = MagicMock()
    executor = ActionExecutor(speech_mock)
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear(reason="test_init")
    
    # Use "git push" — classified DANGEROUS → CONFIRMATION_REQUIRED by terminal risk engine.
    # ("dir" is SAFE and executes directly without triggering confirmation.)
    goal = Goal("Run terminal command", plan=[{"action": "terminal_run", "command": "git push"}])
    
    start = time.time()
    exec_res = executor.execute({
        "action": "terminal_run",
        "parameters": {"command": "git push", "goal_id": goal.goal_id}
    })
    elapsed = time.time() - start
    
    # Assert returns immediately (< 0.5s) without blocking for speech/voice
    assert elapsed < 0.5, f"ActionExecutor blocked for {elapsed:.2f}s instead of returning immediately!"
    assert exec_res.get("status_string") == "waiting_user", (
        f"Expected 'waiting_user', got '{exec_res.get('status_string')}'. "
        f"Full result: {exec_res}"
    )
    assert exec_res.get("error_type") == "CONFIRMATION_REQUIRED"
    assert conf_mgr.has_pending() is True
    assert speech_mock.listen_quick.called is False


# ---------------------------------------------------------------------------
# Test 5: Zero resource locks held while in WAITING_FOR_USER
# ---------------------------------------------------------------------------

def test_zero_resource_locks_held_during_waiting_for_user():
    agent = ExecutiveAgent()
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear(reason="test_lock_init")
    
    # Use "git push" — DANGEROUS → CONFIRMATION_REQUIRED ("dir" is SAFE and doesn't trigger confirmation)
    goal = Goal("Test Terminal", plan=[{"action": "terminal_run", "command": "git push"}])
    
    # Verify DESKTOP_INPUT and all resource locks are free initially
    for lock_name, lock in agent.resource_locks.items():
        assert lock.locked() is False, f"Lock {lock_name} is already locked!"
    
    # Execute a step that triggers confirmation
    with patch("services.assistant_manager.assistant") as mock_asst:
        mock_asst.executor = ActionExecutor(MagicMock())
        res = agent.execute_step({"action": "terminal_run", "command": "git push"}, goal=goal)
        
        # Verify status transitioned to WAITING_FOR_USER
        assert res.get("status") in (GoalStatus.WAITING_FOR_USER, "WAITING_FOR_USER"), (
            f"Expected WAITING_FOR_USER, got '{res.get('status')}'. Full result: {res}"
        )
        
        # Verify all resource locks are released
        for lock_name, lock in agent.resource_locks.items():
            assert lock.locked() is False, f"Lock {lock_name} was held during WAITING_FOR_USER!"


# ---------------------------------------------------------------------------
# Test 6: Asynchronous resume upon confirmation ("yes")
# ---------------------------------------------------------------------------

def test_confirmation_action_resume_asynchronous():
    agent = ExecutiveAgent()
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear(reason="test_resume_init")
    
    goal = Goal("Test Terminal", plan=[{"action": "terminal_run", "command": "echo hello"}])
    with goal.lock:
        goal.status = GoalStatus.WAITING_FOR_USER
    agent.goals[goal.goal_id] = goal
    
    # Register pending confirmation
    conf_mgr.register_confirmation(
        goal_id=goal.goal_id,
        action_name="terminal_run",
        prompt_text="Execute echo?",
        parameters={"command": "echo hello"},
        timeout=30.0
    )
    
    # User confirms: resolve_with_answer returns immediately
    start = time.time()
    outcome = conf_mgr.resolve_with_answer("yes")
    assert outcome == "CONFIRMED"
    assert (time.time() - start) < 0.1
    assert conf_mgr.is_action_confirmed(goal.goal_id, "terminal_run") is True
    
    # Resume goal: launches worker thread without blocking caller
    with patch.object(agent, "_start_goal_execution") as mock_start:
        resumed = agent.resume_goal(goal_id=goal.goal_id)
        assert len(resumed) > 0
        assert mock_start.called is True
        assert goal.status == "RUNNING"


# ---------------------------------------------------------------------------
# Test 7: Confirmation rejection ("no") transitions goal to CANCELLED
# ---------------------------------------------------------------------------

def test_confirmation_rejected_cancels_goal():
    agent = ExecutiveAgent()
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear(reason="test_reject_init")
    
    goal = Goal("Test Terminal", plan=[{"action": "terminal_run", "command": "dir"}])
    with goal.lock:
        goal.status = GoalStatus.WAITING_FOR_USER
    agent.goals[goal.goal_id] = goal
    
    conf_mgr.register_confirmation(
        goal_id=goal.goal_id,
        action_name="terminal_run",
        prompt_text="Proceed?",
        parameters={"command": "dir"},
        timeout=30.0
    )
    
    outcome = conf_mgr.resolve_with_answer("no")
    assert outcome == "REJECTED"
    
    cancelled = agent.cancel_goal(goal_id=goal.goal_id, reason="User rejected via UI")
    assert len(cancelled) > 0
    assert goal.status == GoalStatus.CANCELLED


# ---------------------------------------------------------------------------
# Test 8: Confirmation timeout
# ---------------------------------------------------------------------------

def test_confirmation_timeout_clears_pending():
    conf_mgr = ConfirmationManager()
    pending = conf_mgr.register_confirmation(
        goal_id="g_timeout",
        action_name="terminal_run",
        prompt_text="Proceed?",
        parameters={},
        timeout=0.01  # expires almost immediately
    )
    time.sleep(0.02)
    assert pending.is_expired is True
    assert conf_mgr.get_pending() is None
    assert pending.result == "TIMEOUT"


# ---------------------------------------------------------------------------
# Test 9: Unknown and duplicate confirmation phrases
# ---------------------------------------------------------------------------

def test_unknown_and_duplicate_confirmation():
    conf_mgr = ConfirmationManager()
    conf_mgr.register_confirmation(
        goal_id="g_dup",
        action_name="terminal_run",
        prompt_text="Proceed?",
        parameters={},
        timeout=30.0
    )
    
    # Unknown utterance
    outcome = conf_mgr.resolve_with_answer("what is the weather today")
    assert outcome is None
    assert conf_mgr.has_pending() is True
    
    # First valid confirmation
    outcome1 = conf_mgr.resolve_with_answer("yes")
    assert outcome1 == "CONFIRMED"
    assert conf_mgr.has_pending() is False
    
    # Duplicate confirmation
    outcome2 = conf_mgr.resolve_with_answer("yes")
    assert outcome2 is None


# ---------------------------------------------------------------------------
# Test 10: Unsupported action returns CAPABILITY_NOT_SUPPORTED immediately
#           without replan loop and without vision fallback
# ---------------------------------------------------------------------------

def test_unsupported_action_no_vision_no_replan():
    agent = ExecutiveAgent()
    goal = Goal("Test Unsupported", plan=[{"action": "completely_unsupported_action"}])
    
    # Mock assistant executor to return CAPABILITY_NOT_SUPPORTED
    mock_executor = MagicMock()
    mock_executor.execute.return_value = {
        "success": False,
        "action": "completely_unsupported_action",
        "error_type": "CAPABILITY_NOT_SUPPORTED",
        "verification_status": "CAPABILITY_NOT_SUPPORTED",
        "failure_reason": "Capability not supported."
    }
    
    # Mock BrowserController to prevent real Chrome connection attempts that hang in CI
    mock_browser_ctrl = MagicMock()
    mock_browser_ctrl.get_browser_pages_info.return_value = []
    
    with patch("services.assistant_manager.assistant") as mock_asst, \
         patch("core.local_model_engine.get_local_model_engine") as mock_vlm, \
         patch("browser.browser_controller.BrowserController.get", return_value=mock_browser_ctrl), \
         patch("core.executive_agent._query_ai_gateway", return_value='{"action": "goal_completed", "parameters": {}}'), \
         patch.object(agent, "_replan_on_failure") as mock_replan:
        
        mock_asst.executor = mock_executor
        
        # 1. execute_step must bypass vision
        res = agent.execute_step({"action": "completely_unsupported_action"}, goal=goal)
        assert res.get("success") is False
        assert res.get("error_type") == "CAPABILITY_NOT_SUPPORTED"
        assert mock_vlm.called is False, "Vision Grounding was invoked for an unsupported capability!"
        
        # 2. _execute_goal_loop_inner must skip replan
        with goal.lock:
            goal.status = "RUNNING"
            goal.task_queue = [{"action": "completely_unsupported_action"}]
            
        agent._execute_goal_loop_inner(goal)
        assert mock_replan.called is False, "Replan was invoked on CAPABILITY_NOT_SUPPORTED!"
        assert goal.status in (GoalStatus.FAILED, "FAILED")


# ---------------------------------------------------------------------------
# Test 11: GUI thread safety invariant
# ---------------------------------------------------------------------------

def test_gui_thread_never_waits_for_action():
    """
    Simulates GUI thread dispatching a confirmed action.
    Ensures GUI thread returns in milliseconds while action execution
    happens in the background worker thread.
    """
    agent = ExecutiveAgent()
    conf_mgr = get_confirmation_manager()
    conf_mgr.clear(reason="test_gui_thread")
    
    goal = Goal("Slow browser action", plan=[{"action": "browser_open", "url": "https://www.youtube.com"}])
    with goal.lock:
        goal.status = GoalStatus.WAITING_FOR_USER
    agent.goals[goal.goal_id] = goal
    
    conf_mgr.register_confirmation(
        goal_id=goal.goal_id,
        action_name="browser_open",
        prompt_text="Open YouTube?",
        parameters={"url": "https://www.youtube.com"},
        timeout=30.0
    )
    
    worker_started_event = threading.Event()
    worker_can_finish_event = threading.Event()
    
    def fake_goal_loop(g):
        worker_started_event.set()
        worker_can_finish_event.wait(timeout=2.0)
    
    start_time = time.time()
    
    # GUI Thread handles confirmation:
    outcome = conf_mgr.resolve_with_answer("yes")
    assert outcome == "CONFIRMED"
    
    with patch.object(agent, "_execute_goal_loop", side_effect=fake_goal_loop):
        agent.resume_goal(goal_id=goal.goal_id)
        gui_elapsed = time.time() - start_time
        
        # GUI thread must return essentially immediately
        assert gui_elapsed < 0.2, f"GUI thread blocked for {gui_elapsed:.2f}s!"
        
        # Background worker must be running concurrently
        assert worker_started_event.wait(timeout=1.0) is True
        worker_can_finish_event.set()
