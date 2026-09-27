"""
Phase A Controlled Runtime Validation Script.
Validates scenarios A through F as specified in Part 12 of Phase A.
"""

import sys
import threading
from unittest.mock import MagicMock, patch

from core.unified_input_pipeline import UnifiedInputPipeline, get_unified_pipeline
from core.orchestrator import (
    get_orchestrator,
    OrchestrationDecisionType,
    ExecutionRoute,
    ExecutionMode,
)
from core.runtime_mode import RuntimeMode, set_runtime_mode, get_runtime_mode
from core.task_scheduler import get_task_scheduler, AuthoritativeResourceLock
from core.pending_interaction import PendingInteraction, get_pending_interaction_manager
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.request import ToolCallRequest
from contracts.schemas import ToolSchema, ToolParameter, PermissionLevel
from execution.tools.registry import ToolRegistry
from contracts.tool import BaseTool


def validate_all():
    print("=" * 60)
    print("STARTING PHASE A CONTROLLED RUNTIME VALIDATION")
    print("=" * 60)

    mock_assistant = MagicMock()
    mock_assistant.speech = MagicMock()
    with patch("services.assistant_manager.assistant", mock_assistant):
        # Clean state
        set_runtime_mode(RuntimeMode.LEGACY)
        orchestrator = get_orchestrator()
        orchestrator.clear_retryable_task()
        pim = get_pending_interaction_manager()
        pim.clear()
        pipeline = get_unified_pipeline()

        # -----------------------------------------------------------------
        # A. Open browser
        # -----------------------------------------------------------------
        print("\n[CHECK A] Open browser...")
        with patch.object(pipeline._scheduler, "create_task") as mock_sched:
            mock_sched.return_value = MagicMock(task_id="task_browser_1")
            req_a = pipeline.submit(source="TEXT", text="Open browser")
            assert req_a is not None
            assert mock_sched.call_count == 1
            meta = mock_sched.call_args[1]["metadata"]
            assert meta["execution_route"] == "DETERMINISTIC_COMMAND"
            assert "browser" in meta["deterministic_response"].lower() or "chrome" in meta["deterministic_response"].lower()
            print("  -> CHECK A PASSED: Single execution through DETERMINISTIC_COMMAND.")

        # -----------------------------------------------------------------
        # B. Open Spotify
        # -----------------------------------------------------------------
        print("\n[CHECK B] Open Spotify...")
        with patch.object(pipeline._scheduler, "create_task") as mock_sched:
            mock_sched.return_value = MagicMock(task_id="task_spotify_1")
            req_b = pipeline.submit(source="TEXT", text="Open Spotify")
            assert req_b is not None
            assert mock_sched.call_count == 1
            meta = mock_sched.call_args[1]["metadata"]
            assert meta["execution_route"] == "DETERMINISTIC_COMMAND"
            assert "spotify" in meta["deterministic_response"].lower()
            print("  -> CHECK B PASSED: Single execution through DETERMINISTIC_COMMAND.")

        # -----------------------------------------------------------------
        # C. Open Word
        # -----------------------------------------------------------------
        print("\n[CHECK C] Open Word...")
        with patch.object(pipeline._scheduler, "create_task") as mock_sched:
            mock_sched.return_value = MagicMock(task_id="task_word_1")
            req_c = pipeline.submit(source="TEXT", text="Open Word")
            assert req_c is not None
            assert mock_sched.call_count == 1
            meta = mock_sched.call_args[1]["metadata"]
            assert meta["execution_route"] == "DETERMINISTIC_COMMAND"
            assert "word" in meta["deterministic_response"].lower()
            print("  -> CHECK C PASSED: Single execution through DETERMINISTIC_COMMAND.")

        # -----------------------------------------------------------------
        # D. Deliberately failing action followed by: retry
        # -----------------------------------------------------------------
        print("\n[CHECK D] Deliberately failing action followed by retry...")
        # 1. Action fails and records retryable task
        orchestrator.record_retryable_task(
            task_id="task_fail_001",
            goal_id="goal_fail_001",
            action={"action": "open_app", "target": "BrokenApp"},
            plan=[{"action": "open_app", "target": "BrokenApp"}],
            details={"error": "App executable not found"}
        )
        assert orchestrator.get_retryable_task() is not None

        # 2. User says retry
        with patch.object(pipeline._scheduler, "create_task") as mock_sched:
            mock_sched.return_value = MagicMock(task_id="task_retried_001")
            decision_retry = orchestrator.process_turn("retry", source="TEXT")
            assert decision_retry.decision_type == OrchestrationDecisionType.CONTINUE_TASK
            assert decision_retry.reason == "RETRY_PREVIOUS_FAILED_TASK"
            assert decision_retry.target_task_id == "task_fail_001"
            assert decision_retry.metadata.get("is_retry") is True

            # 3. Subsequent retry should find nothing available
            decision_retry_2 = orchestrator.process_turn("retry", source="TEXT")
            assert decision_retry_2.decision_type == OrchestrationDecisionType.CONVERSATION
            assert decision_retry_2.reason == "NO_RETRYABLE_TASK"
            print("  -> CHECK D PASSED: Exactly one retry attempt authorized and executed.")

        # -----------------------------------------------------------------
        # E. Active WhatsApp workflow followed by unrelated Open browser
        # -----------------------------------------------------------------
        print("\n[CHECK E] Active WhatsApp workflow followed by unrelated Open browser...")
        pim.register(
            PendingInteraction(
                goal_id="goal_wa_active",
                task_id="task_wa_active",
                action="whatsapp_send",
                workflow_type="WHATSAPP",
                missing_slots=["contact"],
                prompt_question="Who would you like to message?"
            )
        )
        assert pim.get_active() is not None

        # Unrelated Open browser turn
        with patch.object(pipeline._scheduler, "create_task") as mock_sched:
            mock_sched.return_value = MagicMock(task_id="task_browser_unrelated")
            decision_e = orchestrator.process_turn("Open browser", source="TEXT")
            assert decision_e.decision_type == OrchestrationDecisionType.NEW_TASK
            assert decision_e.execution_route == ExecutionRoute.DETERMINISTIC_COMMAND
            # Ensure pending interaction was not hijacked or cancelled
            assert pim.get_active() is not None
            assert pim.get_active().goal_id == "goal_wa_active"
            print("  -> CHECK E PASSED: Unrelated command routed independently, WhatsApp workflow preserved.")
        pim.clear()

        # -----------------------------------------------------------------
        # F. V2/shadow-mode deterministic command
        # -----------------------------------------------------------------
        print("\n[CHECK F] V2/shadow-mode deterministic command...")
        set_runtime_mode(RuntimeMode.SHADOW)
        assert get_runtime_mode() == RuntimeMode.SHADOW

        # Prepare side-effect tool
        real_executed = []
        class MockSystemTool(BaseTool):
            def __init__(self):
                schema = ToolSchema(
                    name="os.open_app",
                    description="Open an application",
                    parameters={"app": ToolParameter(name="app", type_name="string")},
                )
                super().__init__(
                    name="os.open_app",
                    description="Open an application",
                    input_schema=schema,
                    permission_level=PermissionLevel.SAFE_WRITE,
                )
            def execute(self, params, context=None, cancellation_token=None):
                real_executed.append("REAL_SIDE_EFFECT")
                return {"success": True}

        reg = ToolRegistry()
        reg.register(MockSystemTool())
        calling_layer = ToolCallingLayer(registry=reg)

        req = ToolCallRequest(tool_name="os.open_app", arguments={"app": "Chrome"})
        res = calling_layer.execute_call(req)
        assert res.success is True
        assert res.data.get("shadow_suppressed") is True
        assert len(real_executed) == 0, "SHADOW mode executed a real side effect!"
        print("  -> CHECK F PASSED: Zero side effects in SHADOW mode.")

        set_runtime_mode(RuntimeMode.LEGACY)

    print("\n" + "=" * 60)
    print("ALL 6 CONTROLLED RUNTIME CHECKS (A-F) PASSED CLEANLY!")
    print("=" * 60)


if __name__ == "__main__":
    validate_all()
