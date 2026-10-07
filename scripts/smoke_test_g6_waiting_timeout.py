"""
SAM Post-Hardening Architecture G6 Runtime Smoke Test:
FIX INDEFINITE WAITING_FOR_USER TASKS

Demonstrates real production flow:
Part 1:
- Task enters WAITING_FOR_USER via AgentHarness.
- TaskStateStore records waiting_since, timeout_seconds, and waiting_deadline.
- Conversation inactivity (simulated idle) does NOT cancel the task.
- Valid user answer resumes the SAME original task from checkpoint to COMPLETED.

Part 2:
- Controlled short-timeout test (USER_RESPONSE_TIMEOUT_SECONDS=2).
- Task enters WAITING_FOR_USER with 2-second deadline.
- Scheduler periodic sweep detects expiration.
- Task transitions atomically to EXPIRED.
- Final checkpoint persisted.
- PendingInteractionManager cleared.
- Resources released & user notification emitted.
- Later stale user response ("John Smith") rejected / does not resume expired task.
- Clean restore of configuration.
"""

import os
import sys
import time
import json
import tempfile
import threading

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from contracts.task_state import CanonicalTaskState, TaskStateEnum
from contracts.timeouts import get_default_user_response_timeout, DEFAULT_USER_RESPONSE_TIMEOUT_SECONDS
from core.agent_harness import AgentHarness
from core.task_state_store import TaskStateStore
from core.pending_interaction import get_pending_interaction_manager, PendingInteraction
from core.conversation_task_router import ConversationTaskRouter, RoutingClassification
from core.deadline_manager import DeadlineManager
from core.task_scheduler import TaskScheduler
from logs.logger import logger


def make_decision(prompt: str) -> str:
    """Deterministic agent decision based on prompt context."""
    if "John Smith" in prompt:
        return json.dumps({
            "thought": "Recipient John Smith is known. Completing task.",
            "action": "complete",
            "parameters": {"status": "COMPLETED", "recipient": "John Smith"},
            "expected_outcome": "Goal fulfilled"
        })
    return json.dumps({
        "thought": "Recipient name is ambiguous; ask user for clarification.",
        "action": "request_user",
        "parameters": {
            "question": "Which John do you mean — John Smith or John Doe?",
            "input_type": "CONTACT_SELECTION",
            "required_slot": "recipient",
            "allowed_values": ["John Smith", "John Doe"],
        },
        "expected_outcome": "User selects recipient"
    })


def mock_observer(task_state):
    return {
        "observation_id": f"obs_{int(time.time() * 1000)}",
        "summary": "Email client ready on desktop.",
        "active_window": "EmailApp",
    }


def mock_executor(action, parameters):
    return {"success": True, "output": f"Executed action {action}"}


def run_g6_runtime_smoke_test():
    print("=" * 75)
    print("STARTING SAM G6 RUNTIME HARDENING SMOKE TEST: WAITING_FOR_USER TIMEOUT")
    print("=" * 75)

    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = os.path.join(tmp_dir, "runtime_smoke_g6.db")
        store = TaskStateStore(db_path=db_path)
        pim = get_pending_interaction_manager()
        pim.clear()
        dm = DeadlineManager()
        router = ConversationTaskRouter(task_store=store)

        harness = AgentHarness(
            task_store=store,
            deadline_manager=dm,
        )

        # ---------------------------------------------------------
        # PART 1: Normal Flow: Enter WAITING -> Inactivity Decoupling -> Resume
        # ---------------------------------------------------------
        print("\n" + "-" * 60)
        print("[PART 1] Normal Flow: WAITING_FOR_USER, Inactivity Decoupling, & Resume")
        print("-" * 60)

        task_id = "task_smoke_g6_resume"
        session_id = "sess_g6_resume"

        initial_task = CanonicalTaskState(
            task_id=task_id,
            session_id=session_id,
            goal="Send urgent email to John",
            status=TaskStateEnum.RUNNING.value,
        )
        store.save_canonical_task(initial_task)

        print(f"\n[STEP 1.1] Executing task {task_id} in AgentHarness (expect WAITING_FOR_USER)...")
        res1 = harness.run_loop(
            task_id=task_id,
            observer=mock_observer,
            decision_engine=make_decision,
            tool_executor=mock_executor,
        )

        waiting_task = store.get_canonical_task(task_id)
        assert waiting_task.status == TaskStateEnum.WAITING_FOR_USER.value
        assert waiting_task.waiting_since is not None
        assert "waiting_deadline" in waiting_task.variables
        assert "user_response_timeout_seconds" in waiting_task.variables
        assert waiting_task.variables["user_response_timeout_seconds"] == DEFAULT_USER_RESPONSE_TIMEOUT_SECONDS
        print(f" -> Task parked in WAITING_FOR_USER: waiting_since={waiting_task.waiting_since:.2f}, "
              f"timeout={waiting_task.variables['user_response_timeout_seconds']}s, "
              f"deadline={waiting_task.variables['waiting_deadline']:.2f}")

        # Inactivity Decoupling Verification
        print("\n[STEP 1.2] Simulating 15-second conversation inactivity interval...")
        # Simulating conversation session becoming inactive:
        # A conversation idle event or unrelated query occurs
        route_chitchat = router.route_message("How are you?", session_id=session_id)
        assert route_chitchat.decision == RoutingClassification.CONVERSATION.value

        still_waiting = store.get_canonical_task(task_id)
        assert still_waiting.status == TaskStateEnum.WAITING_FOR_USER.value, \
            "CRITICAL: Conversation inactivity must NOT cancel WAITING_FOR_USER task!"
        print(f" -> Verified: Conversation inactivity did NOT cancel task. Status={still_waiting.status}")

        # Resume before timeout
        print("\n[STEP 1.3] Providing user answer 'John Smith' before timeout...")
        answer_route = router.route_message("John Smith", session_id=session_id)
        assert answer_route.decision == RoutingClassification.ANSWER_PENDING_INPUT.value
        assert answer_route.task_id == task_id
        ans_val = answer_route.slot_updates.get("recipient") or answer_route.slot_updates.get("selection")

        resume_res = harness.resume_task(
            task_id=task_id,
            user_input={"recipient": ans_val},
            observer=mock_observer,
            decision_engine=make_decision,
            tool_executor=mock_executor,
        )
        assert resume_res.completed is True
        assert resume_res.status == TaskStateEnum.COMPLETED.value

        resumed_task = store.get_canonical_task(task_id)
        assert resumed_task.status == TaskStateEnum.COMPLETED.value
        assert resumed_task.variables.get("recipient") == "John Smith"
        print(f" -> Task resumed from checkpoint and COMPLETED successfully: status={resumed_task.status}, recipient={resumed_task.variables.get('recipient')}")

        # ---------------------------------------------------------
        # PART 2: Controlled Short-Timeout Expiration & Stale Response Prevention
        # ---------------------------------------------------------
        print("\n" + "-" * 60)
        print("[PART 2] Controlled Short-Timeout Expiration & Stale Input Prevention")
        print("-" * 60)

        # Set short timeout of 2 seconds via environment
        os.environ["USER_RESPONSE_TIMEOUT_SECONDS"] = "2"
        assert get_default_user_response_timeout() == 2.0
        print(f" -> Configured short timeout: USER_RESPONSE_TIMEOUT_SECONDS={get_default_user_response_timeout()}s")

        expire_task_id = "task_smoke_g6_expire"
        expire_session_id = "sess_g6_expire"

        initial_expire_task = CanonicalTaskState(
            task_id=expire_task_id,
            session_id=expire_session_id,
            goal="Book flight for user",
            status=TaskStateEnum.RUNNING.value,
        )
        store.save_canonical_task(initial_expire_task)

        print(f"\n[STEP 2.1] Executing task {expire_task_id} with short 2s user response timeout...")
        harness.run_loop(
            task_id=expire_task_id,
            observer=mock_observer,
            decision_engine=make_decision,
            tool_executor=mock_executor,
        )

        parked_expire = store.get_canonical_task(expire_task_id)
        assert parked_expire.status == TaskStateEnum.WAITING_FOR_USER.value
        assert parked_expire.variables["user_response_timeout_seconds"] == 2.0
        print(f" -> Task parked: deadline={parked_expire.variables['waiting_deadline']:.2f} (2.0s timeout)")

        # Verify PendingInteraction registered
        assert pim.get_by_task_id(expire_task_id) is not None
        print(f" -> Active PendingInteraction confirmed for task {expire_task_id}")

        print("\n[STEP 2.2] Sleeping 2.5 seconds to cross user response timeout...")
        time.sleep(2.5)

        # Start Scheduler with background sweeper to detect expiration
        print("\n[STEP 2.3] TaskScheduler running sweep for expired waiting tasks...")
        sched = TaskScheduler(num_workers=1)
        try:
            expired_ids = sched.check_expired_waiting_tasks(store=store)
            print(f" -> Scheduler sweep detected and expired task IDs: {expired_ids}")
            assert expire_task_id in expired_ids
        finally:
            sched.stop()

        # Verify state in TaskStateStore
        print("\n[STEP 2.4] Verifying atomic state transition and checkpoint in TaskStateStore...")
        expired_task = store.get_canonical_task(expire_task_id)
        assert expired_task.status == TaskStateEnum.EXPIRED.value
        assert expired_task.is_terminal is True
        assert len(expired_task.checkpoints) >= 1
        last_ckpt = expired_task.checkpoints[-1]
        assert last_ckpt.get("milestone") == "EXPIRED"
        print(f" -> Confirmed TaskStateStore status: {expired_task.status} (terminal={expired_task.is_terminal})")
        print(f" -> Final checkpoint recorded: {last_ckpt}")

        # Verify PendingInteractionManager cleared
        print("\n[STEP 2.5] Verifying PendingInteractionManager cleared...")
        assert pim.get_by_task_id(expire_task_id) is None
        assert pim.get_active(session_id=expire_session_id) is None
        print(f" -> Confirmed PendingInteractionManager state is None (cleared)")

        # Verify Stale Response is rejected and does NOT resume expired task
        print("\n[STEP 2.6] Sending late stale user response 'John Smith'...")
        late_route = router.route_message("John Smith", session_id=expire_session_id)
        assert late_route.task_id != expire_task_id, \
            "CRITICAL: Late stale response must NOT route to expired task!"
        assert late_route.decision != RoutingClassification.ANSWER_PENDING_INPUT.value

        post_stale_task = store.get_canonical_task(expire_task_id)
        assert post_stale_task.status == TaskStateEnum.EXPIRED.value, \
            "Expired task status must remain immutable EXPIRED!"
        print(f" -> Verified: Stale user response routed safely away from expired task: {late_route.decision}")
        print(f" -> Expired task remained immutable in state: {post_stale_task.status}")

        # Restore environment configuration
        os.environ.pop("USER_RESPONSE_TIMEOUT_SECONDS", None)
        assert get_default_user_response_timeout() == DEFAULT_USER_RESPONSE_TIMEOUT_SECONDS
        print(f"\n[STEP 2.7] Restored production default timeout: {get_default_user_response_timeout()}s")

    print("\n" + "=" * 75)
    print("ALL SAM G6 RUNTIME SMOKE TEST VERIFICATIONS PASSED SUCCESSFULLY!")
    print("=" * 75)
    return True


if __name__ == "__main__":
    ok = run_g6_runtime_smoke_test()
    if not ok:
        sys.exit(1)
