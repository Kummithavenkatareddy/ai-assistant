"""
SAM Phase 13 Runtime Smoke Test:
WAITING-FOR-USER + Long-Running Task Continuity Hardening.

Executes real production flow across:
AgentHarness -> WAITING_FOR_USER -> Chitchat ("How are you?") -> Status Query ("How is it going?") ->
Valid Answer ("John Smith") -> SAME TASK RESUME -> Cancellation ("Cancel that.")
"""

import sys
import time
import tempfile
import os

# Ensure project root is in sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import json
from logs.logger import logger
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from core.agent_harness import AgentHarness
from core.task_state_store import TaskStateStore
from core.pending_interaction import get_pending_interaction_manager
from core.conversation_task_router import ConversationTaskRouter, RoutingClassification
from core.deadline_manager import DeadlineManager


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
        "summary": "WhatsApp active on desktop. Chat window open.",
        "active_window": "WhatsApp",
    }


def mock_executor(action, parameters):
    return {"success": True, "output": f"Executed action {action}"}


def run_phase13_runtime_smoke_test():
    print("=" * 70)
    print("STARTING SAM PHASE 13 RUNTIME HARDENING SMOKE TEST")
    print("=" * 70)

    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = os.path.join(tmp_dir, "runtime_smoke_p13.db")
        store = TaskStateStore(db_path=db_path)
        pim = get_pending_interaction_manager()
        pim.clear()
        router = ConversationTaskRouter(task_store=store)
        dm = DeadlineManager()

        harness = AgentHarness(
            task_store=store,
            deadline_manager=dm,
        )

        task_id = "task_smoke_wa_999"
        session_id = "sess_runtime_p13"
        print(f"\n[STEP 1] Initializing Task {task_id} in AgentHarness...")

        initial_state = CanonicalTaskState(
            task_id=task_id,
            session_id=session_id,
            goal="Send WhatsApp message to John",
            status=TaskStateEnum.RUNNING.value,
            task_version=1,
        )
        store.save_canonical_task(initial_state)

        # 1. Execute task - should pause at WAITING_FOR_USER
        print("\n[STEP 2] Running AgentHarness step 1 (Expect WAITING_FOR_USER)...")
        res1 = harness.run_loop(
            task_id=task_id,
            observer=mock_observer,
            decision_engine=make_decision,
            tool_executor=mock_executor,
        )

        stored1 = store.get_canonical_task(task_id)
        assert stored1.status == TaskStateEnum.WAITING_FOR_USER.value, f"Expected WAITING_FOR_USER, got {stored1.status}"
        assert stored1.pending_question == "Which John do you mean — John Smith or John Doe?"
        assert stored1.pending_input_schema.get("input_type") == "CONTACT_SELECTION"
        assert stored1.waiting_since is not None
        assert stored1.task_version == 2
        print(f" -> Task parked safely: status={stored1.status}, version={stored1.task_version}, question='{stored1.pending_question}'")

        # Verify PendingInteractionManager has indexed it
        active_pends = pim.get_all_active(session_id=session_id)
        assert len(active_pends) >= 1
        assert pim.get_by_task_id(task_id) is not None
        print(f" -> PendingInteractionManager active count={len(active_pends)}, indexed by task_id={task_id}")

        # 2. User Chitchat while waiting: "How are you?"
        print("\n[STEP 3] User sends unrelated chitchat: 'How are you?'...")
        route_dec1 = router.route_message("How are you?", session_id=session_id)
        assert route_dec1.decision == RoutingClassification.CONVERSATION.value
        assert route_dec1.task_id is None

        # Verify task is STILL WAITING_FOR_USER and unaffected
        stored2 = store.get_canonical_task(task_id)
        assert stored2.status == TaskStateEnum.WAITING_FOR_USER.value
        assert stored2.variables.get("recipient") is None
        assert stored2.task_version == 2
        print(f" -> Routed to CONVERSATION. Waiting task unaffected: status={stored2.status}, version={stored2.task_version}")

        # 3. User Task Status Query while waiting: "How is it going?"
        print("\n[STEP 4] User asks progress inquiry: 'How is it going?'...")
        route_dec2 = router.route_message("How is it going?", session_id=session_id)
        assert route_dec2.decision == RoutingClassification.CONVERSATION.value
        assert route_dec2.entities.get("intent") == "TASK_STATUS_QUERY"
        assert route_dec2.task_id == task_id

        stored3 = store.get_canonical_task(task_id)
        assert stored3.status == TaskStateEnum.WAITING_FOR_USER.value
        assert stored3.variables.get("recipient") is None
        print(f" -> Routed to CONVERSATION (TASK_STATUS_QUERY). Task preserved in WAITING_FOR_USER.")

        # 4. User sends invalid answer: "Blue."
        print("\n[STEP 5] User sends invalid answer: 'Blue.'...")
        route_dec_inv = router.route_message("Blue.", session_id=session_id)
        assert route_dec_inv.decision == RoutingClassification.CLARIFICATION_REQUIRED.value
        assert "didn't catch a valid answer" in route_dec_inv.clarification_prompt
        stored_inv = store.get_canonical_task(task_id)
        assert stored_inv.status == TaskStateEnum.WAITING_FOR_USER.value
        print(f" -> Safely rejected invalid input: clarification prompt='{route_dec_inv.clarification_prompt}'")

        # 5. User sends valid answer: "John Smith"
        print("\n[STEP 6] User supplies valid answer: 'John Smith'...")
        route_dec3 = router.route_message("John Smith", session_id=session_id)
        assert route_dec3.decision == RoutingClassification.ANSWER_PENDING_INPUT.value
        assert route_dec3.task_id == task_id
        assert route_dec3.slot_updates.get("recipient") == "John Smith" or route_dec3.slot_updates.get("selection") == "John Smith"
        print(f" -> Routed to ANSWER_PENDING_INPUT for task_id={route_dec3.task_id}, slot_updates={route_dec3.slot_updates}")

        ans_val = route_dec3.slot_updates.get("recipient") or route_dec3.slot_updates.get("selection")

        # 6. Resume AgentHarness on the SAME task!
        # harness.resume_task transitions state in store, adds checkpoint, resolves pending interaction, and runs loop with fresh context
        print("\n[STEP 7] Resuming AgentHarness on SAME task from updated state...")
        resume_res = harness.resume_task(
            task_id=task_id,
            user_input={"recipient": ans_val},
            observer=mock_observer,
            decision_engine=make_decision,
            tool_executor=mock_executor,
        )
        assert resume_res.completed is True
        assert resume_res.status == TaskStateEnum.COMPLETED.value

        final_stored = store.get_canonical_task(task_id)
        assert final_stored.status == TaskStateEnum.COMPLETED.value
        assert final_stored.task_version >= 3
        assert final_stored.variables.get("recipient") == "John Smith"
        print(f" -> SAME Task successfully completed: status={final_stored.status}, final_version={final_stored.task_version}, recipient='{final_stored.variables.get('recipient')}'")

        # 7. Cancellation Test on a waiting task: "Cancel that."
        print("\n[STEP 8] Testing Explicit Cancellation of a waiting task...")
        cancel_task_id = "task_smoke_cancel_888"
        cancel_state = CanonicalTaskState(
            task_id=cancel_task_id,
            session_id=session_id,
            goal="Delete old backups",
            status=TaskStateEnum.WAITING_FOR_USER.value,
            pending_question="Are you sure you want to delete?",
            task_version=1,
        )
        store.save_canonical_task(cancel_state)

        cancel_route = router.route_message("Cancel that.", session_id=session_id)
        assert cancel_route.decision == RoutingClassification.CANCEL_TASK.value
        assert cancel_route.task_id == cancel_task_id

        # Transition to CANCELLED
        ok, msg, cancelled = store.transition_canonical_task(
            task_id=cancel_task_id,
            to_state=TaskStateEnum.CANCELLED.value,
            from_state=TaskStateEnum.WAITING_FOR_USER.value,
            reason="User issued cancellation",
        )
        assert ok is True
        assert cancelled.status == TaskStateEnum.CANCELLED.value
        print(f" -> Waiting task successfully CANCELLED without harness execution: status={cancelled.status}")

        print("\n" + "=" * 70)
        print("ALL RUNTIME SMOKE TEST VERIFICATIONS PASSED SUCCESSFULLY!")
        print("=" * 70)
        return True


if __name__ == "__main__":
    success = run_phase13_runtime_smoke_test()
    if not success:
        sys.exit(1)
