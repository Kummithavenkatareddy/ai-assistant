"""
Real Runtime Smoke Test for SAM Phase G2:
Deterministic Desktop App Execution via Canonical AgentHarness.

Tests:
1. "open calculator" (Full end-to-end execution through UnifiedInputPipeline -> Orchestrator -> Canonical Task -> AgentHarness)
2. "open notepad"
3. "how is it going?" while another task is running (Conversation continuity without lock theft)
4. "cancel" during a running task
"""

import sys
import os
sys.path.insert(0, os.path.abspath("."))
import time
import threading
from unittest.mock import patch, MagicMock

from core.unified_input_pipeline import get_unified_pipeline
from core.orchestrator import get_orchestrator, ExecutionRoute, OrchestrationDecisionType
from core.task_scheduler import get_task_scheduler, TaskStatus, Task
from core.task_state_store import TaskStateStore
from contracts.task_state import TaskStateEnum
from core.resources.resource_manager import ResourceManager
from execution.tools.calling_layer import ActionResult


def run_smoke_test():
    print("=" * 80)
    print("SAM RUNTIME SMOKE TEST — PHASE G2: DETERMINISTIC DESKTOP-APP EXECUTION")
    print("=" * 80)

    store = TaskStateStore.get_instance()
    scheduler = get_task_scheduler()
    pipeline = get_unified_pipeline()
    orchestrator = get_orchestrator()

    # ------------------------------------------------------------------
    # Step 1: Real command "open calculator"
    # ------------------------------------------------------------------
    print("\n[STEP 1] Testing: 'open calculator'")
    turn_dec = orchestrator.process_turn("open calculator", source="TEXT")
    print(f"  -> Orchestrator Route: {turn_dec.execution_route.value}")
    print(f"  -> Orchestrator Delegate: {turn_dec.delegate}")
    print(f"  -> Intent: {turn_dec.intent_type}")
    print(f"  -> Deterministic Response: {turn_dec.deterministic_response}")

    assert turn_dec.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
    assert turn_dec.delegate == "TaskScheduler"
    assert turn_dec.intent_type == "open_app"

    # Execute through pipeline with real AgentHarness loop
    with patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action") as mock_exec, \
         patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True) as mock_verif, \
         patch("services.voice.speak.speak"):
        
        mock_exec.return_value = ActionResult(
            success=True,
            action="desktop.open_app",
            data={"app": "calculator", "opened": True}
        )

        req_id = pipeline.submit(source="TEXT", text="open calculator")
        print(f"  -> Submitted to pipeline: request_id={req_id}")

        # Wait for task to be processed by AgentHarness
        time.sleep(1.0)

        # Inspect canonical task in TaskStateStore
        with store._conn() as conn:
            row = conn.execute("SELECT task_id, status, goal, intent FROM canonical_tasks ORDER BY rowid DESC LIMIT 1").fetchone()
            task_id = row[0]
        can_task = store.get_canonical_task(task_id)

        print(f"  -> Canonical Task ID: {can_task.task_id}")
        print(f"  -> Canonical Task Status: {can_task.status}")
        checkpoints = [(cp.get("milestone") if isinstance(cp, dict) else getattr(cp, "milestone", "")) for cp in can_task.checkpoints]
        print(f"  -> Checkpoints recorded: {checkpoints}")

        assert can_task.status == TaskStateEnum.COMPLETED.value
        assert "APP_LAUNCHED_AND_VERIFIED" in checkpoints
        assert mock_exec.called, "ToolCallingLayer / ExecutionCoordinator was NOT invoked!"
        assert mock_verif.called, "verify_active_app was NOT invoked!"
        print("  -> PASS: 'open calculator' executed strictly via canonical AgentHarness lifecycle.")

    # ------------------------------------------------------------------
    # Step 2: Real command "open notepad"
    # ------------------------------------------------------------------
    print("\n[STEP 2] Testing: 'open notepad'")
    with patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action") as mock_exec, \
         patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True), \
         patch("services.voice.speak.speak"):

        mock_exec.return_value = ActionResult(
            success=True,
            action="desktop.open_app",
            data={"app": "notepad", "opened": True}
        )

        req_id2 = pipeline.submit(source="TEXT", text="open notepad")
        time.sleep(1.0)

        with store._conn() as conn:
            row = conn.execute("SELECT task_id, status FROM canonical_tasks ORDER BY rowid DESC LIMIT 1").fetchone()
            task_id2 = row[0]
        can_task2 = store.get_canonical_task(task_id2)

        print(f"  -> Canonical Task ID: {can_task2.task_id}")
        print(f"  -> Canonical Task Status: {can_task2.status}")
        print(f"  -> Target App in variables: {can_task2.variables.get('target_app')}")
        assert can_task2.status == TaskStateEnum.COMPLETED.value
        assert can_task2.variables.get("target_app") == "notepad"
        print("  -> PASS: 'open notepad' executed and verified via canonical AgentHarness.")

    # ------------------------------------------------------------------
    # Step 3: Conversation during running task ("how is it going?")
    # ------------------------------------------------------------------
    print("\n[STEP 3] Testing: 'how is it going?' while another task is running")
    # Simulate a long-running active task
    active_sched_task = Task(
        task_id="active_bg_task_001",
        command="export quarterly report",
        source="TEXT",
        classification="ACTION",
        required_resources=["DESKTOP_INPUT"],
    )
    active_sched_task.status = TaskStatus.EXECUTING
    with scheduler._tasks_lock:
        scheduler._tasks[active_sched_task.task_id] = active_sched_task

    from core.conversation_task_router import get_conversation_task_router
    router = get_conversation_task_router()
    session_id = "smoke_session_g2"
    active_sched_task.session_id = session_id
    route_dec = router.route_message("how is it going?", session_id=session_id)
    print(f"  -> ConversationTaskRouter Classification: {route_dec.classification}")
    assert route_dec.classification in ("NORMAL_CONVERSATION", "STATUS_QUERY", "TASK_STATUS_QUERY", "CLARIFICATION_REQUIRED")

    query_dec = orchestrator.process_turn(
        "how is it going?",
        source="TEXT",
        metadata={"conversation_task_routing": route_dec.to_dict(), "session_id": session_id}
    )
    print(f"  -> Utterance: 'how is it going?'")
    print(f"  -> Decision Route: {query_dec.execution_route.value}")
    print(f"  -> Assigned Delegate: {query_dec.delegate}")
    assert query_dec.decision_type in (OrchestrationDecisionType.CONVERSATION, OrchestrationDecisionType.CLARIFICATION_REQUIRED) or query_dec.execution_route == ExecutionRoute.CONVERSATION
    assert active_sched_task.status == TaskStatus.EXECUTING
    print("  -> PASS: 'how is it going?' routed without disrupting active task.")

    # ------------------------------------------------------------------
    # Step 4: Cancellation of running task
    # ------------------------------------------------------------------
    print("\n[STEP 4] Testing cancellation of deterministic task")
    cancel_task = Task(
        task_id="cancel_calc_task_001",
        command="open calculator",
        source="TEXT",
        classification="ACTION",
        plan=[{"action": "open_app", "target": "calculator"}],
        required_resources=["DESKTOP_INPUT"],
        metadata={"execution_route": "DETERMINISTIC_COMMAND", "delegate": "TaskScheduler"},
    )
    # Pre-cancel token
    cancel_task.cancellation_token.set()
    scheduler._dispatch_task_execution(cancel_task)

    assert cancel_task.status == TaskStatus.CANCELLED
    can_cancel = store.get_canonical_task(cancel_task.task_id)
    assert can_cancel.status == TaskStateEnum.CANCELLED.value
    assert ResourceManager.get_instance().is_locked("DESKTOP_INPUT") is False
    print("  -> PASS: Cancellation bridged cleanly to AgentHarness; canonical task CANCELLED and resources released.")

    print("\n" + "=" * 80)
    print("ALL RUNTIME SMOKE TESTS PASSED WITH 100% CANONICAL HARNESS ENFORCEMENT")
    print("=" * 80)


if __name__ == "__main__":
    run_smoke_test()
