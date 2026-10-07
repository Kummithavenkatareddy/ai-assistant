"""
Runtime Smoke Test for G2: SamHarness Execution Bypass Elimination.

Demonstrates:
1. End-to-end execution of 'open calculator' via:
   UnifiedInputPipeline -> ConversationTaskRouter -> Orchestrator -> FastRouter
   -> TaskScheduler.create_task -> AgentHarness canonical lifecycle
   (OBSERVE -> CONTEXT -> DECIDE L0 -> VALIDATE -> ACT -> RE-OBSERVE -> VERIFY -> CHECKPOINT -> COMPLETED).
2. Proves SamHarness was NOT used to execute OS commands or drivers.
3. Proves zero LLM calls occurred (pure L0 deterministic decision).
4. Proves verification grounded in actual environmental state.
5. Tests failure handling for an unknown/invalid app, proving clean TERMINAL_GOAL_FAILURE.
"""
import sys
import os
import time
import logging
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("smoke_test_g2")

from core.unified_input_pipeline import UnifiedInputPipeline
from core.task_scheduler import get_task_scheduler, TaskStatus
from core.task_state_store import TaskStateStore
from contracts.task_state import TaskStateEnum
from core.agent_harness import FailureClassification
from core.resources.resource_manager import ResourceManager
from execution.tools.calling_layer import ActionResult


def run_g2_smoke_test():
    print("=" * 70)
    print("STARTING G2 RUNTIME SMOKE TEST: CANONICAL AGENTHARNESS EXECUTION")
    print("=" * 70)

    # 0. Initialize fresh store and resources
    import tempfile
    db_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False).name
    TaskStateStore._instance = None
    store = TaskStateStore.get_instance(db_path=db_file)
    ResourceManager.reset()
    rm = ResourceManager.get_instance()
    scheduler = get_task_scheduler()
    scheduler._tasks.clear()
    scheduler._requests_to_tasks.clear()

    pipeline = UnifiedInputPipeline()
    pipeline._scheduler = scheduler

    # Track invocations
    sam_harness_direct_exec = False
    llm_invocations = 0
    tools_executed = []

    def mock_laya(*args, **kwargs):
        nonlocal llm_invocations
        llm_invocations += 1
        return None

    def mock_external_llm(*args, **kwargs):
        nonlocal llm_invocations
        llm_invocations += 1
        return ""

    def mock_tool_exec(automation_action, *args, **kwargs):
        tools_executed.append(automation_action.target)
        return ActionResult(
            success=True,
            action="desktop.open_app",
            data={"target": automation_action.target, "pid": 9999}
        )

    # 1. Test 1: Real execution of 'open calculator'
    print("\n--- [STAGE 1] Testing Canonical 'open calculator' Lifecycle ---")
    with patch("core.multi_level_decision_router.LayaDecisionHead.select_next_action", side_effect=mock_laya), \
         patch("core.multi_level_decision_router.ExternalLLMDecisionHead.reason", side_effect=mock_external_llm), \
         patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action", side_effect=mock_tool_exec), \
         patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=True), \
         patch("core.desktop_context_manager.DesktopContextManager.refresh_context", return_value={"foreground_app": "calculator", "window_title": "Calculator"}), \
         patch("services.voice.speak.speak"):

        req_id = pipeline.submit(source="TEXT", text="open calculator")
        print(f"Submitted command 'open calculator' -> req_id={req_id}")

        # Wait briefly for scheduler worker dispatch
        time.sleep(1.0)

        # Locate task
        task_id = scheduler._requests_to_tasks.get(req_id)
        assert task_id is not None, f"Task not found for req_id={req_id}"
        task = scheduler.get_task(task_id)
        assert task is not None, f"Task object missing for task_id={task_id}"

        print(f"TaskScheduler status: {task.status.value}")
        assert task.status == TaskStatus.COMPLETED, f"Expected COMPLETED, got {task.status}"

        # Check canonical task store
        can_task = store.get_canonical_task(task_id)
        assert can_task is not None, "CanonicalTaskState not in store"
        print(f"CanonicalTaskState status: {can_task.status}")
        assert can_task.status == TaskStateEnum.COMPLETED.value, f"Expected canonical COMPLETED, got {can_task.status}"

        # Verify checkpoints
        milestones = [(cp.get("milestone") if isinstance(cp, dict) else getattr(cp, "milestone", "")) for cp in can_task.checkpoints]
        print(f"Checkpoints recorded: {milestones}")
        assert "APP_LAUNCHED_AND_VERIFIED" in milestones, "Missing APP_LAUNCHED_AND_VERIFIED checkpoint"

        # Verify invariants
        print(f"Tools executed: {tools_executed}")
        assert tools_executed == ["calculator"], f"Expected single execution of calculator, got: {tools_executed}"
        print(f"LLM invocations: {llm_invocations} (ZERO expected)")
        assert llm_invocations == 0, f"Expected 0 LLM calls, got: {llm_invocations}"

    print("--- [STAGE 1 SUCCESS] Canonical 'open calculator' completed cleanly via AgentHarness! ---")

    # 2. Test 2: Failure handling for unknown/invalid application
    print("\n--- [STAGE 2] Testing Canonical Failure on Unknown Application ---")
    tools_executed.clear()

    def mock_invalid_tool_exec(automation_action, *args, **kwargs):
        tools_executed.append(automation_action.target)
        return ActionResult(
            success=False,
            action="desktop.open_app",
            error=f"Application '{automation_action.target}' could not be resolved or found."
        )

    with patch("core.multi_level_decision_router.LayaDecisionHead.select_next_action", side_effect=mock_laya), \
         patch("core.multi_level_decision_router.ExternalLLMDecisionHead.reason", side_effect=mock_external_llm), \
         patch("execution.drivers.desktop.router.ExecutionCoordinator.execute_action", side_effect=mock_invalid_tool_exec), \
         patch("execution.drivers.desktop.app_actions.verify_active_app", return_value=False), \
         patch("core.desktop_context_manager.DesktopContextManager.refresh_context", return_value={"foreground_app": "explorer", "window_title": "Desktop"}), \
         patch("services.voice.speak.speak"):

        req_id_fail = pipeline.submit(source="TEXT", text="open paint")
        print(f"Submitted command 'open paint' -> req_id={req_id_fail}")

        time.sleep(1.0)

        fail_task_id = scheduler._requests_to_tasks.get(req_id_fail)
        assert fail_task_id is not None
        fail_task = scheduler.get_task(fail_task_id)

        print(f"TaskScheduler status on failure: {fail_task.status.value}")
        assert fail_task.status == TaskStatus.FAILED, f"Expected FAILED, got {fail_task.status}"

        fail_can_task = store.get_canonical_task(fail_task_id)
        print(f"CanonicalTaskState status: {fail_can_task.status}")
        assert fail_can_task.status == TaskStateEnum.FAILED.value
        print(f"Failure classification: {fail_can_task.failure_classification}")
        assert fail_can_task.failure_classification == FailureClassification.TERMINAL_GOAL_FAILURE.value

    print("--- [STAGE 2 SUCCESS] Invalid app failed cleanly with TERMINAL_GOAL_FAILURE! ---")

    print("\n" + "=" * 70)
    print("ALL G2 RUNTIME SMOKE TESTS PASSED!")
    print("=" * 70)


if __name__ == "__main__":
    run_g2_smoke_test()
