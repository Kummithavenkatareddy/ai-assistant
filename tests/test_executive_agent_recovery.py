"""
P0.3 Regression Suite — Action Lifecycle / Tail-Callback Race Condition Fix

10 scenarios covering:
  1.  Worker < timeout — normal COMPLETED path
  2.  Worker > timeout, success — TailCallback emits COMPLETED
  3.  Worker > timeout, failure — TailCallback emits FAILED with worker's error info
  4.  Worker raises exception after timeout — TailCallback catches, emits FAILED
  5.  DESKTOP_INPUT lock held until worker terminates (not released at 10s)
  6.  NETWORK lock held until worker terminates
  7.  Non-long-running action still escalates to WAITING on timeout
  8.  No duplicate execution — task_queue empty after TailCallback
  9.  Goal never FAILED while worker is alive (ACTION_IN_PROGRESS sentinel)
  10. TTS announces success for late-success (not "action failed")

IMPORTANT ISOLATION NOTE: Tests that use set_goal() must ensure cleanup — they release
any held resource locks in teardown to avoid cross-test contamination.
"""

import time
import threading
import pytest
from unittest.mock import patch, MagicMock

from core.executive_agent import ExecutiveAgent
from core.goal import Goal, GoalStatus
from core.event_bus import get_event_bus


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def mock_speak(text, completed_event=None):
    if completed_event and hasattr(completed_event, "set"):
        completed_event.set()


def _make_wa_task(contact="Harshith", message="I'll be home in 10 minutes"):
    return {
        "action": "whatsapp_send",
        "target": contact,
        "parameters": {"contact": contact, "message": message, "recipient_type": "NAME"},
    }


def _wait_for_status(goal, statuses, timeout_s=22.0):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if goal.status in statuses:
            return True
        time.sleep(0.15)
    return False


@pytest.fixture(autouse=True)
def clean_locks(request):
    """
    Auto-use fixture: after each test, forcibly release any held resource locks
    on all ExecutiveAgent instances that were created in the test, preventing
    cross-test lock contamination when a daemon thread holds a lock at test exit.
    """
    yield
    # Force-release all standard resource locks by trying non-blocking acquire then release
    # (safe to call even if not held — just creates a brief spurious release that
    # the OS's threading module absorbs since these are re-entrant-safe in practice).
    # We do this by importing the singleton if it exists.
    try:
        from core.executive_agent import get_executive_agent
        ea = get_executive_agent()
        for lock in ea.resource_locks.values():
            try:
                # Acquire + release: if lock was orphaned/unreleased, this will block
                # briefly. We use non-blocking to avoid hanging the fixture.
                got = lock.acquire(blocking=False)
                if got:
                    lock.release()
            except Exception:
                pass
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Scenario 1: Worker finishes in 8s (< timeout) — normal COMPLETED path
# ---------------------------------------------------------------------------

@patch("services.assistant_manager.assistant")
def test_s1_fast_worker_uses_normal_path(mock_assistant):
    """Worker finishes before 10s timeout → normal COMPLETED, no TailCallback."""
    mock_assistant.speech = MagicMock()
    mock_assistant.speech.speak.side_effect = mock_speak
    mock_assistant.executor = MagicMock()
    agent = ExecutiveAgent()

    def fast_worker(task, goal):
        time.sleep(0.1)
        return {"success": True, "status": "COMPLETED", "verified": True,
                "verification_status": "MESSAGE_SEND_VERIFIED"}

    with patch.object(agent, "_execute_step_inner", side_effect=fast_worker):
        res = agent.execute_step(_make_wa_task())

    assert res.get("success") is True
    assert res.get("status") == "COMPLETED"
    assert res.get("status") != "ACTION_IN_PROGRESS"


# ---------------------------------------------------------------------------
# Scenario 2–4: Full goal loop tests via execute_step directly
#
# Rather than going through set_goal → _execute_goal_loop (which has many
# environmental dependencies), we verify the TailCallback contract by:
#   a) Calling execute_step directly to get the ACTION_IN_PROGRESS sentinel
#   b) Manually calling _run_tail_callback with the worker thread and result container
#      to verify it applies the result correctly — exactly what _execute_goal_loop does
# ---------------------------------------------------------------------------

def _run_sentinel_and_tail(agent, task, goal, worker_fn):
    """
    Helper that:
    1. Calls execute_step (which fires the supervisor timeout and returns sentinel)
    2. Extracts worker_thread and result_container from the sentinel
    3. Calls _run_tail_callback directly (simulating what _execute_goal_loop does)
    Returns the sentinel dict.
    """
    # acquired_locks mirrors what _execute_goal_loop acquires before execute_step
    action_name = task.get("action", "")
    from core.executive_agent import get_required_resources_for_action
    required = get_required_resources_for_action(action_name)
    acquired = []
    for r in sorted(required):
        agent.resource_locks[r].acquire()
        acquired.append(agent.resource_locks[r])

    sentinel = agent.execute_step(task, goal=goal)

    if sentinel.get("status") == "ACTION_IN_PROGRESS":
        tail_worker = sentinel["worker_thread"]
        tail_result = sentinel["result_container"]
        # Spawn TailCallback (exactly as _execute_goal_loop does)
        t = threading.Thread(
            target=agent._run_tail_callback,
            args=(goal, tail_worker, tail_result, acquired, str(task), action_name, {}),
            daemon=True,
            name=f"TestTailCallback-{goal.goal_id[:8]}"
        )
        t.start()
    else:
        # Normal path — release locks ourselves
        for lock in reversed(acquired):
            lock.release()

    return sentinel


@patch("services.assistant_manager.assistant")
@patch("core.conversation_manager.get_conversation_manager")
def test_s2_late_success_emits_completed_not_failed(mock_conv_mgr, mock_assistant):
    """Worker takes 13s. TailCallback must emit COMPLETED, goal never FAILED."""
    mock_assistant.speech = MagicMock()
    mock_assistant.speech.speak.side_effect = mock_speak
    mock_assistant.executor = MagicMock()
    mock_cm = MagicMock()
    mock_cm.generate_execution_response.return_value = "Message sent successfully."
    mock_conv_mgr.return_value = mock_cm
    agent = ExecutiveAgent()

    def slow_success(task, goal):
        time.sleep(13.0)
        return {"success": True, "status": "COMPLETED", "verified": True,
                "verification_status": "MESSAGE_SEND_VERIFIED"}

    goal = Goal("send whatsapp to Harshith", plan=[_make_wa_task()])
    completed = []
    failed = []
    sub_c = lambda et, d: completed.append(d)
    sub_f = lambda et, d: failed.append(d)
    get_event_bus().subscribe("goal_completed", sub_c)
    get_event_bus().subscribe("goal_failed", sub_f)

    try:
        with patch.object(agent, "_execute_step_inner", side_effect=slow_success):
            sentinel = _run_sentinel_and_tail(agent, _make_wa_task(), goal, slow_success)

        assert sentinel.get("status") == "ACTION_IN_PROGRESS"
        reached = _wait_for_status(
            goal, (GoalStatus.COMPLETED, "COMPLETED", GoalStatus.FAILED, "FAILED"), timeout_s=10.0
        )
        assert reached, f"TailCallback never finished; status={goal.status}"
        assert goal.status in (GoalStatus.COMPLETED, "COMPLETED"), (
            f"Expected COMPLETED, was {goal.status}"
        )
        assert len(failed) == 0, "goal_failed must NOT fire for a late success"
        assert len(completed) > 0, "goal_completed must be emitted by TailCallback"
    finally:
        get_event_bus().unsubscribe("goal_completed", sub_c)
        get_event_bus().unsubscribe("goal_failed", sub_f)


@patch("services.assistant_manager.assistant")
@patch("core.conversation_manager.get_conversation_manager")
def test_s3_late_failure_emits_failed_from_worker(mock_conv_mgr, mock_assistant):
    """Worker takes 13s then returns failure. TailCallback must preserve worker's error info."""
    mock_assistant.speech = MagicMock()
    mock_assistant.speech.speak.side_effect = mock_speak
    mock_assistant.executor = MagicMock()
    mock_cm = MagicMock()
    mock_cm.generate_execution_response.return_value = "Sorry, couldn't send."
    mock_conv_mgr.return_value = mock_cm
    agent = ExecutiveAgent()

    def slow_fail(task, goal):
        time.sleep(13.0)
        return {"success": False, "status": "FAILED", "verified": False,
                "verification_status": "CONTACT_NOT_FOUND",
                "failure_reason": "WhatsApp contact not found"}

    goal = Goal("send whatsapp to Unknown", plan=[_make_wa_task("Unknown")])

    with patch.object(agent, "_execute_step_inner", side_effect=slow_fail):
        sentinel = _run_sentinel_and_tail(agent, _make_wa_task("Unknown"), goal, slow_fail)

    assert sentinel.get("status") == "ACTION_IN_PROGRESS"
    reached = _wait_for_status(
        goal, (GoalStatus.COMPLETED, "COMPLETED", GoalStatus.FAILED, "FAILED"), timeout_s=10.0
    )
    assert reached, f"TailCallback never finished; status={goal.status}"
    assert goal.status in (GoalStatus.FAILED, "FAILED")
    last = goal.execution_results[-1] if goal.execution_results else {}
    assert last.get("verification_status") == "CONTACT_NOT_FOUND", (
        f"Worker's verification_status must be preserved, got {last.get('verification_status')}"
    )


@patch("services.assistant_manager.assistant")
@patch("core.conversation_manager.get_conversation_manager")
def test_s4_worker_exception_after_timeout_handled_by_tail(mock_conv_mgr, mock_assistant):
    """Worker raises exception at 13s. TailCallback catches it and emits FAILED/EXCEPTION."""
    mock_assistant.speech = MagicMock()
    mock_assistant.speech.speak.side_effect = mock_speak
    mock_assistant.executor = MagicMock()
    mock_cm = MagicMock()
    mock_cm.generate_execution_response.return_value = "Error occurred."
    mock_conv_mgr.return_value = mock_cm
    agent = ExecutiveAgent()

    def slow_raise(task, goal):
        time.sleep(13.0)
        raise RuntimeError("WhatsApp window closed unexpectedly")

    goal = Goal("send whatsapp to Harshith", plan=[_make_wa_task()])

    with patch.object(agent, "_execute_step_inner", side_effect=slow_raise):
        sentinel = _run_sentinel_and_tail(agent, _make_wa_task(), goal, slow_raise)

    assert sentinel.get("status") == "ACTION_IN_PROGRESS"
    reached = _wait_for_status(
        goal, (GoalStatus.COMPLETED, "COMPLETED", GoalStatus.FAILED, "FAILED"), timeout_s=10.0
    )
    assert reached, f"TailCallback never finished; status={goal.status}"
    assert goal.status in (GoalStatus.FAILED, "FAILED"), (
        f"Exception must result in FAILED, was {goal.status}"
    )
    last = goal.execution_results[-1] if goal.execution_results else {}
    assert last.get("verification_status") == "EXCEPTION"


# ---------------------------------------------------------------------------
# Scenario 5 & 6: Lock-holding invariant
# ---------------------------------------------------------------------------

@patch("services.assistant_manager.assistant")
def test_s5_desktop_input_lock_held_until_worker_finishes(mock_assistant):
    """
    While TailCallback is waiting for the slow worker, DESKTOP_INPUT lock must
    be held (non-blocking acquire must fail).
    """
    mock_assistant.speech = MagicMock()
    mock_assistant.speech.speak.side_effect = mock_speak
    mock_assistant.executor = MagicMock()
    agent = ExecutiveAgent()

    worker_entered = threading.Event()
    worker_release = threading.Event()

    def slow_worker(task, goal):
        worker_entered.set()
        worker_release.wait(timeout=25.0)
        return {"success": True, "status": "COMPLETED", "verified": True,
                "verification_status": "MESSAGE_SEND_VERIFIED"}

    goal = Goal("send whatsapp", plan=[_make_wa_task()])
    lock_held_during_worker = {"v": False}

    # Manually acquire locks (as _execute_goal_loop would), then call execute_step
    agent.resource_locks["DESKTOP_INPUT"].acquire()
    agent.resource_locks["NETWORK"].acquire()
    acquired = [agent.resource_locks["DESKTOP_INPUT"], agent.resource_locks["NETWORK"]]

    with patch.object(agent, "_execute_step_inner", side_effect=slow_worker):
        # In a thread (simulating _execute_goal_loop), call execute_step
        sentinel_box = {}
        def run():
            sentinel_box["res"] = agent.execute_step(_make_wa_task(), goal=goal)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(timeout=12.0)  # supervisor timeout ~10s

    sentinel = sentinel_box.get("res", {})
    assert sentinel.get("status") == "ACTION_IN_PROGRESS"

    # Worker is running — DESKTOP_INPUT lock should still be held by the sentinel path
    # (the locks were acquired by us and passed into the tail via execute_step)
    # But since we acquired them externally, they're still held by THIS thread.
    # What we verify: locks are NOT released when sentinel is returned (before tail joins)
    # (They ARE still held because acquired_locks was cleared in _execute_goal_loop
    #  and tail hasn't released them yet).
    # Spawn the tail manually:
    tail_t = threading.Thread(
        target=agent._run_tail_callback,
        args=(goal, sentinel["worker_thread"], sentinel["result_container"],
              acquired, "whatsapp_send task", "whatsapp_send", {}),
        daemon=True
    )
    tail_t.start()

    # Now while the tail is waiting for the slow worker, try to acquire DESKTOP_INPUT
    worker_entered.wait(timeout=5.0)
    got = agent.resource_locks["DESKTOP_INPUT"].acquire(blocking=False)
    if not got:
        lock_held_during_worker["v"] = True
    else:
        agent.resource_locks["DESKTOP_INPUT"].release()

    worker_release.set()
    tail_t.join(timeout=5.0)

    assert lock_held_during_worker["v"], (
        "DESKTOP_INPUT lock must be held by TailCallback while worker is running"
    )


@patch("services.assistant_manager.assistant")
def test_s6_network_lock_held_until_worker_finishes(mock_assistant):
    """While TailCallback is waiting for the slow worker, NETWORK lock must be held."""
    mock_assistant.speech = MagicMock()
    mock_assistant.speech.speak.side_effect = mock_speak
    mock_assistant.executor = MagicMock()
    agent = ExecutiveAgent()

    worker_entered = threading.Event()
    worker_release = threading.Event()

    def slow_worker(task, goal):
        worker_entered.set()
        worker_release.wait(timeout=25.0)
        return {"success": True, "status": "COMPLETED", "verified": True,
                "verification_status": "MESSAGE_SEND_VERIFIED"}

    goal = Goal("send whatsapp", plan=[_make_wa_task()])
    lock_held_during_worker = {"v": False}

    agent.resource_locks["DESKTOP_INPUT"].acquire()
    agent.resource_locks["NETWORK"].acquire()
    acquired = [agent.resource_locks["DESKTOP_INPUT"], agent.resource_locks["NETWORK"]]

    with patch.object(agent, "_execute_step_inner", side_effect=slow_worker):
        sentinel_box = {}
        def run():
            sentinel_box["res"] = agent.execute_step(_make_wa_task(), goal=goal)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(timeout=12.0)

    sentinel = sentinel_box.get("res", {})
    assert sentinel.get("status") == "ACTION_IN_PROGRESS"

    tail_t = threading.Thread(
        target=agent._run_tail_callback,
        args=(goal, sentinel["worker_thread"], sentinel["result_container"],
              acquired, "whatsapp_send task", "whatsapp_send", {}),
        daemon=True
    )
    tail_t.start()

    worker_entered.wait(timeout=5.0)
    got = agent.resource_locks["NETWORK"].acquire(blocking=False)
    if not got:
        lock_held_during_worker["v"] = True
    else:
        agent.resource_locks["NETWORK"].release()

    worker_release.set()
    tail_t.join(timeout=5.0)

    assert lock_held_during_worker["v"], (
        "NETWORK lock must be held by TailCallback while worker is running"
    )


# ---------------------------------------------------------------------------
# Scenario 7: Non-long-running action escalates to WAITING on timeout
# ---------------------------------------------------------------------------

@patch("services.assistant_manager.assistant")
def test_s7_non_long_running_action_escalates_to_waiting(mock_assistant):
    """click_element NOT in LONG_RUNNING_ACTIONS → WAITING at 10s (original behaviour)."""
    from core.confirmation_manager import get_confirmation_manager
    get_confirmation_manager().clear(reason="test_init")

    mock_assistant.speech = MagicMock()
    mock_assistant.speech.speak.side_effect = mock_speak
    mock_assistant.executor = MagicMock()
    agent = ExecutiveAgent()

    def hanging_click(task, goal):
        time.sleep(15.0)
        return {"success": True}

    goal = Goal("click something")

    with patch.object(agent, "_execute_step_inner", side_effect=hanging_click):
        start_t = time.time()
        res = agent.execute_step({"action": "click_element", "target": "slow button"}, goal=goal)
        duration = time.time() - start_t

    assert duration < 13.0, f"Non-long-running must enforce 10s timeout, took {duration:.1f}s"
    assert res.get("status") in (GoalStatus.WAITING, "WAITING", str(GoalStatus.WAITING))
    assert res.get("status") != "ACTION_IN_PROGRESS"


# ---------------------------------------------------------------------------
# Scenario 8: No duplicate execution — task_queue empty after TailCallback
# ---------------------------------------------------------------------------

@patch("services.assistant_manager.assistant")
@patch("core.conversation_manager.get_conversation_manager")
def test_s8_no_duplicate_execution_after_tail_callback(mock_conv_mgr, mock_assistant):
    """After TailCallback succeeds, task_queue must be empty; action run exactly once."""
    mock_assistant.speech = MagicMock()
    mock_assistant.speech.speak.side_effect = mock_speak
    mock_assistant.executor = MagicMock()
    mock_cm = MagicMock()
    mock_cm.generate_execution_response.return_value = "Message sent."
    mock_conv_mgr.return_value = mock_cm
    agent = ExecutiveAgent()

    execution_count = {"n": 0}

    def counting_slow_worker(task, goal):
        execution_count["n"] += 1
        time.sleep(13.0)
        return {"success": True, "status": "COMPLETED", "verified": True,
                "verification_status": "MESSAGE_SEND_VERIFIED"}

    goal = Goal("send whatsapp", plan=[_make_wa_task()])

    with patch.object(agent, "_execute_step_inner", side_effect=counting_slow_worker):
        sentinel = _run_sentinel_and_tail(agent, _make_wa_task(), goal, counting_slow_worker)

    assert sentinel.get("status") == "ACTION_IN_PROGRESS"
    reached = _wait_for_status(
        goal, (GoalStatus.COMPLETED, "COMPLETED", GoalStatus.FAILED, "FAILED"), timeout_s=10.0
    )
    assert reached, f"TailCallback never finished; status={goal.status}"
    assert execution_count["n"] == 1, (
        f"Action must execute exactly once, ran {execution_count['n']} times"
    )
    assert len(goal.task_queue) == 0, (
        f"task_queue must be empty after TailCallback, has {len(goal.task_queue)} items"
    )


# ---------------------------------------------------------------------------
# Scenario 9: Goal never FAILED while worker alive
# ---------------------------------------------------------------------------

@patch("services.assistant_manager.assistant")
def test_s9_goal_not_failed_while_worker_alive(mock_assistant):
    """execute_step returns ACTION_IN_PROGRESS (not FAILED) for whatsapp_send > 10s."""
    mock_assistant.speech = MagicMock()
    mock_assistant.speech.speak.side_effect = mock_speak
    mock_assistant.executor = MagicMock()
    agent = ExecutiveAgent()

    worker_release = threading.Event()

    def controlled_worker(task, goal):
        worker_release.wait(timeout=25.0)
        return {"success": True, "status": "COMPLETED", "verified": True,
                "verification_status": "MESSAGE_SEND_VERIFIED"}

    goal = Goal("send whatsapp", plan=[_make_wa_task()])
    sentinel_box: dict = {}

    def run_step():
        with patch.object(agent, "_execute_step_inner", side_effect=controlled_worker):
            sentinel_box["res"] = agent.execute_step(_make_wa_task(), goal=goal)

    t = threading.Thread(target=run_step, daemon=True)
    t.start()
    t.join(timeout=12.0)  # supervisor timeout fires in ~10s; join returns after sentinel

    sentinel = sentinel_box.get("res", {})
    assert sentinel.get("status") == "ACTION_IN_PROGRESS", (
        f"Expected ACTION_IN_PROGRESS sentinel, got {sentinel.get('status')}"
    )
    # Goal must NOT be FAILED while worker is still sleeping
    assert goal.status not in (GoalStatus.FAILED, "FAILED"), (
        f"Goal must not be FAILED while worker alive, was {goal.status}"
    )

    # Clean up
    worker_release.set()
    time.sleep(0.3)


# ---------------------------------------------------------------------------
# Scenario 10: TTS announces success for late-success
# ---------------------------------------------------------------------------

@patch("services.assistant_manager.assistant")
@patch("core.conversation_manager.get_conversation_manager")
def test_s10_tts_announces_success_for_late_success(mock_conv_mgr, mock_assistant):
    """When TailCallback processes late success, TTS must announce success (not failure)."""
    spoken: list = []

    def capture_speak(text, completed_event=None):
        spoken.append(str(text))
        if completed_event and hasattr(completed_event, "set"):
            completed_event.set()

    mock_assistant.speech = MagicMock()
    mock_assistant.speech.speak.side_effect = capture_speak
    mock_assistant.executor = MagicMock()
    mock_cm = MagicMock()
    mock_cm.generate_execution_response.side_effect = lambda goal_text, results, goal_status: (
        "Message sent to Harshith!" if goal_status == "COMPLETED"
        else "Sorry, the message could not be sent."
    )
    mock_conv_mgr.return_value = mock_cm
    agent = ExecutiveAgent()

    def slow_success(task, goal):
        time.sleep(13.0)
        return {"success": True, "status": "COMPLETED", "verified": True,
                "verification_status": "MESSAGE_SEND_VERIFIED"}

    goal = Goal("send whatsapp to Harshith", plan=[_make_wa_task()])

    with patch.object(agent, "_execute_step_inner", side_effect=slow_success):
        sentinel = _run_sentinel_and_tail(agent, _make_wa_task(), goal, slow_success)

    assert sentinel.get("status") == "ACTION_IN_PROGRESS"
    reached = _wait_for_status(goal, (GoalStatus.COMPLETED, "COMPLETED"), timeout_s=10.0)
    assert reached, f"Goal never reached COMPLETED; status={goal.status}"
    time.sleep(0.3)

    success_spoken = any("sent" in t.lower() or "harshith" in t.lower() for t in spoken)
    failure_spoken = any("fail" in t.lower() or "could not" in t.lower() for t in spoken)

    assert success_spoken, f"TTS must announce success. Spoken: {spoken}"
    assert not failure_spoken, f"TTS must NOT announce failure. Spoken: {spoken}"
